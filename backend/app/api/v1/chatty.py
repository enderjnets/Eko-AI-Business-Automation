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
# Resend's daily quota is shared with client email: a bot must not drain it.
NOTICES_PER_DAY = 20


class WaitlistSignup(BaseModel):
    email: EmailStr
    language: Literal["es", "en"] = "en"
    phone: str = Field(default="", max_length=60)
    newsletter: bool = False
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


async def _notify_owner(email: str, language: str, phone: str, newsletter: bool) -> None:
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
    await db.commit()
    if is_new:
        background.add_task(
            _notify_owner, email, signup.language, signup.phone.strip(), signup.newsletter
        )
    return {"status": "ok"}
