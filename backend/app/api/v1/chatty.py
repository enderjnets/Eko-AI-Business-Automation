"""Public waiting list for Chatty (ekoaiautomation.com/chatty)."""

import asyncio
import hashlib
import logging
from html import escape
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.outreach.channels.email import EmailOutreach, _redis_client
from app.config import get_settings
from app.db.base import get_db
from app.models.chatty_waitlist import ChattyWaitlist

logger = logging.getLogger(__name__)
router = APIRouter()

SIGNUPS_PER_HOUR = 5
ANSWERS_PER_HOUR = 20
# Resend's daily quota is shared with client email: a bot must not drain it.
NOTICES_PER_DAY = 20
MESSAGES_PER_HOUR = 5
MESSAGES_PER_DAY = 20
TOPICS = {
    "delete": "Quiere borrar sus datos",
    "data": "Quiere saber qué datos suyos hay guardados",
    "other": "Tiene una pregunta",
}


class WaitlistSignup(BaseModel):
    email: EmailStr
    language: Literal["es", "en"] = "en"
    phone: str = Field(default="", max_length=60)
    newsletter: bool = False
    wants_iphone: bool = False
    website: str = ""  # hidden field; only bots fill it in


class PhoneAnswer(BaseModel):
    """The optional questions shown after signing up."""

    email: EmailStr
    platform: Literal["android", "iphone", "other"] | None = None
    wants_iphone: bool | None = None
    phone: str | None = Field(default=None, max_length=60)


class ContactMessage(BaseModel):
    """The form on Chatty's privacy page."""

    email: EmailStr
    topic: Literal["delete", "data", "other"]
    message: str = Field(default="", max_length=1000)
    language: Literal["es", "en"] = "en"
    website: str = ""  # hidden field; only bots fill it in


def _client_key(request: Request) -> str:
    ip = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    return hashlib.sha256(ip.encode()).hexdigest()[:32]


def _under_limit(key: str, limit: int, seconds: int) -> bool:
    """Count one use of key. Allows it when Redis is down."""
    client = _redis_client()
    if client is None:
        return True
    try:
        used = client.incr(key)
        if used == 1:
            client.expire(key, seconds)
        return used <= limit
    except Exception as e:
        logger.warning(f"Chatty waitlist: limit not checked ({e})")
        return True


async def _notify_owner(
    email: str, language: str, phone: str, newsletter: bool, wants_iphone: bool
) -> None:
    if not await asyncio.to_thread(_under_limit, "chatty:notices", NOTICES_PER_DAY, 86400):
        logger.warning("Chatty waitlist: daily notice limit reached; signup saved without notice")
        return
    settings = get_settings()
    try:
        await EmailOutreach().send(
            to_email=settings.CHATTY_NOTIFY_EMAIL or settings.ENDER_NOTIFICATION_EMAIL,
            subject="Alguien se apuntó a la lista de Chatty",
            body=(
                f"<p><strong>{escape(email)}</strong> quiere saber cuándo está lista Chatty.</p>"
                f"<p>Idioma: {'español' if language == 'es' else 'inglés'}.</p>"
                f"<p>Modelo de teléfono: {escape(phone) or 'no lo dijo'}.</p>"
                f"<p>Newsletter: {'sí' if newsletter else 'no'}.</p>"
                + ("<p>La quiere para iPhone.</p>" if wants_iphone else "")
            ),
            ai_generated=False,
        )
    except Exception:
        logger.exception("Chatty waitlist: signup saved but the notice failed")


@router.post("/waitlist")
async def join_waitlist(
    signup: WaitlistSignup,
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """Save the address once. The answer never reveals whether it was already there."""
    if signup.website:
        return {"status": "ok"}
    if not await asyncio.to_thread(
        _under_limit, f"chatty:signup:{_client_key(request)}", SIGNUPS_PER_HOUR, 3600
    ):
        raise HTTPException(status_code=429, detail="Too many requests")

    email = signup.email.lower()
    result = await db.execute(
        insert(ChattyWaitlist)
        .values(
            email=email,
            language=signup.language,
            phone=signup.phone.strip() or None,
            newsletter_at=func.now() if signup.newsletter else None,
            platform="iphone" if signup.wants_iphone else None,
            wants_iphone=True if signup.wants_iphone else None,
        )
        .on_conflict_do_nothing(index_elements=["email"])
        .returning(ChattyWaitlist.id)
    )
    is_new = result.scalar_one_or_none() is not None
    if signup.newsletter and not is_new:
        # Already on the list and now wants the newsletter. An empty box never unsubscribes.
        await db.execute(
            update(ChattyWaitlist)
            .where(ChattyWaitlist.email == email, ChattyWaitlist.newsletter_at.is_(None))
            .values(newsletter_at=func.now())
        )
    if signup.wants_iphone and not is_new:
        await db.execute(
            update(ChattyWaitlist)
            .where(ChattyWaitlist.email == email)
            .values(platform="iphone", wants_iphone=True)
        )
    await db.commit()
    if is_new:
        background.add_task(
            _notify_owner,
            email,
            signup.language,
            signup.phone.strip(),
            signup.newsletter,
            signup.wants_iphone,
        )
    return {"status": "ok"}


@router.post("/waitlist/phone")
async def answer_phone(
    answer: PhoneAnswer, request: Request, db: AsyncSession = Depends(get_db)
):
    """Save which phone they use. The answer never reveals whether the address is on the list."""
    if not await asyncio.to_thread(
        _under_limit, f"chatty:phone:{_client_key(request)}", ANSWERS_PER_HOUR, 3600
    ):
        raise HTTPException(status_code=429, detail="Too many requests")
    values = answer.model_dump(exclude={"email"}, exclude_none=True)
    if "phone" in values:
        values["phone"] = values["phone"].strip() or None
    if values:
        await db.execute(
            update(ChattyWaitlist)
            .where(ChattyWaitlist.email == answer.email.lower())
            .values(**values)
        )
        await db.commit()
    return {"status": "ok"}


@router.post("/contact")
async def contact(message: ContactMessage, request: Request):
    """Pass a privacy request on to the owner.

    Nothing is stored, so the answer is only "ok" once the email is really out.
    """
    if message.website:
        return {"status": "ok"}
    text = message.message.strip()
    if message.topic == "other" and not text:
        raise HTTPException(status_code=422, detail="Message is empty")
    if not await asyncio.to_thread(
        _under_limit, f"chatty:contact:{_client_key(request)}", MESSAGES_PER_HOUR, 3600
    ):
        raise HTTPException(status_code=429, detail="Too many requests")
    if not await asyncio.to_thread(_under_limit, "chatty:contacts", MESSAGES_PER_DAY, 86400):
        logger.warning("Chatty contact: daily limit reached")
        raise HTTPException(status_code=503, detail="Try again later")
    settings = get_settings()
    topic = TOPICS[message.topic]
    try:
        result = await EmailOutreach().send(
            to_email=settings.CHATTY_NOTIFY_EMAIL or settings.ENDER_NOTIFICATION_EMAIL,
            subject=f"Chatty: {topic[0].lower() + topic[1:]}",
            body=(
                f"<p>{topic}: <strong>{escape(message.email)}</strong></p>"
                f"<p>Idioma: {'español' if message.language == 'es' else 'inglés'}.</p>"
                f"<p>{escape(text) or 'No escribió nada más.'}</p>"
                "<p>Para contestar, escribe a esa dirección. "
                "«Responder» no le llega a esa persona.</p>"
            ),
            ai_generated=False,
        )
    except Exception:
        logger.exception("Chatty contact: message not delivered")
        raise HTTPException(status_code=503, detail="Try again later")
    if result.get("status") != "sent":
        raise HTTPException(status_code=503, detail="Try again later")
    return {"status": "ok"}
