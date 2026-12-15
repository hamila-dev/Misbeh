"""Tables. Schema changes go through Alembic (see migrations/)."""

import uuid
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {  # noqa: RUF012
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[str]: ARRAY(Text),
    }


class ConversationStatus(StrEnum):
    COLLECTING = "collecting"
    DRAFT_READY = "draft_ready"
    COMPLETED = "completed"


class DraftStatus(StrEnum):
    PENDING = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class EventType(StrEnum):
    DRAFT_CREATED = "draft_created"
    DRAFT_EDITED = "draft_edited"
    DRAFT_APPROVED = "draft_approved"
    DRAFT_REJECTED = "draft_rejected"
    DRAFT_SUPERSEDED = "draft_superseded"


def _now() -> datetime:
    return datetime.now(UTC)


def _one_of(column: str, values: type[StrEnum]) -> CheckConstraint:
    allowed = ", ".join(f"'{v.value}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


def _owner(target: str) -> Any:
    return mapped_column(ForeignKey(target, ondelete="CASCADE"))


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Who the sign-in provider says this is (the token's `sub`).
    subject: Mapped[str] = mapped_column(String(255), unique=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    who_i_am: Mapped[str] = mapped_column(Text)
    what_im_looking_for: Mapped[str] = mapped_column(Text)
    intent_tags: Mapped[list[str]]
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        _one_of("status", ConversationStatus),
        Index("ix_conversations_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = _owner("users.id")
    status: Mapped[str] = mapped_column(String(20), default=ConversationStatus.COLLECTING)
    language: Mapped[str] = mapped_column(String(2))
    # Set while a reply is being written. It expires, so a crash cannot lock a conversation.
    busy_until: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position"),
        CheckConstraint("role IN ('user', 'assistant')", name="role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = _owner("conversations.id")
    position: Mapped[int]
    role: Mapped[str] = mapped_column(String(10))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class ProfileDraft(Base):
    __tablename__ = "profile_drafts"
    __table_args__ = (
        _one_of("status", DraftStatus),
        # At most one draft waits for a decision in each conversation.
        Index(
            "uq_profile_drafts_one_pending",
            "conversation_id",
            unique=True,
            postgresql_where=text("status = 'pending_approval'"),
        ),
        Index("ix_profile_drafts_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = _owner("conversations.id")
    # The profile this draft updated, once approved.
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("profiles.id", ondelete="SET NULL")
    )
    content: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(20), default=DraftStatus.PENDING)
    # Goes up with every edit. Approving names the version, so the user approves what they saw.
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    decided_at: Mapped[datetime | None]


class DecisionEvent(Base):
    """What happened to a draft, and when. Rows are only ever added."""

    __tablename__ = "decision_events"
    __table_args__ = (
        _one_of("event_type", EventType),
        Index("ix_decision_events_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = _owner("conversations.id")
    event_type: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(default=_now)


class DailyUsage(Base):
    __tablename__ = "daily_usage"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    messages: Mapped[int]
