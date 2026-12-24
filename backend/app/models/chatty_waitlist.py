from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChattyWaitlist(Base):
    """People who asked to be told when Chatty is ready.

    Deliberately not a Lead: leads get enrolled in nurture sequences and sent
    the "AI analysis" email. These people were promised one email, about Chatty,
    plus the newsletter only if newsletter_at is set.
    """

    __tablename__ = "chatty_waitlist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    language: Mapped[str] = mapped_column(String(2), nullable=False)
    # Whether the on-device AI fits their phone decides what we can sell them.
    phone: Mapped[str | None] = mapped_column(String(60))
    # android, iphone or other, and whether they want Chatty for iPhone. NULL: they didn't say.
    platform: Mapped[str | None] = mapped_column(String(10))
    wants_iphone: Mapped[bool | None] = mapped_column(Boolean)
    # When they ticked the newsletter box. NULL: they never asked for it.
    newsletter_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
