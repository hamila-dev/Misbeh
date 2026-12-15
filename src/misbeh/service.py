"""What happens to a conversation, a draft and a profile.

The rule behind everything here: the assistant proposes, the user approves, and
only approved content reaches the profile.

The model is slow, so it never runs inside a database transaction. A message is
handled in three steps: claim the conversation, think, then save everything at
once. If thinking fails, nothing is saved and the user can simply send again.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .ai.drafter import write_draft
from .ai.extractor import Turn, extract
from .ai.interviewer import ask
from .ai.model import LanguageModel
from .db import (
    Conversation,
    ConversationStatus,
    DailyUsage,
    DecisionEvent,
    DraftStatus,
    EventType,
    Message,
    Profile,
    ProfileDraft,
    User,
)
from .errors import Conflict, LimitReached, NotFound
from .gaps import ASK_WHAT_TO_CHANGE, DRAFT_READY, QUESTIONS, Gap, next_gap
from .profile import Language, ProfileContent

# Longer than two model calls, each with its retries, can take.
BUSY_FOR = timedelta(minutes=5)


def _content(source: Profile | None) -> ProfileContent | None:
    if source is None:
        return None
    return ProfileContent(
        who_i_am=source.who_i_am,
        what_im_looking_for=source.what_im_looking_for,
        intent_tags=source.intent_tags,
    )


class Service:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        model: LanguageModel,
        *,
        messages_per_day: int,
        messages_per_conversation: int,
    ) -> None:
        self._sessions = sessions
        self._model = model
        self._per_day = messages_per_day
        self._per_conversation = messages_per_conversation

    # ---------------------------------------------------------------- users

    async def user_id(self, subject: str) -> uuid.UUID:
        """The user behind a verified token, created on their first request."""
        async with self._sessions.begin() as db:
            found = await db.scalar(select(User.id).where(User.subject == subject))
            if found:
                return found
            await db.execute(insert(User).values(subject=subject).on_conflict_do_nothing())
            return (await db.execute(select(User.id).where(User.subject == subject))).scalar_one()

    async def overview(self, user: uuid.UUID) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        """The user's profile id, and their latest unfinished conversation."""
        async with self._sessions() as db:
            profile = await db.scalar(select(Profile.id).where(Profile.user_id == user))
            conversation = await db.scalar(
                select(Conversation.id)
                .where(
                    Conversation.user_id == user,
                    Conversation.status != ConversationStatus.COMPLETED,
                )
                .order_by(Conversation.created_at.desc())
                .limit(1)
            )
        return profile, conversation

    async def forget(self, user: uuid.UUID) -> None:
        """Delete the user and, through the foreign keys, everything about them."""
        async with self._sessions.begin() as db:
            await db.execute(delete(User).where(User.id == user))

    async def _count_usage(self, db: AsyncSession, user: uuid.UUID) -> None:
        # One statement, so requests at the same moment cannot both take the last one.
        today: date = datetime.now(UTC).date()
        used = await db.scalar(
            insert(DailyUsage)
            .values(user_id=user, day=today, messages=1)
            .on_conflict_do_update(
                index_elements=[DailyUsage.user_id, DailyUsage.day],
                set_={"messages": DailyUsage.messages + 1},
            )
            .returning(DailyUsage.messages)
        )
        if (used or 0) > self._per_day:
            raise LimitReached("You have reached today's limit. Come back tomorrow.")

    # ---------------------------------------------------------------- conversations

    async def start(self, user: uuid.UUID, language: Language) -> uuid.UUID:
        async with self._sessions.begin() as db:
            await self._count_usage(db, user)
            has_profile = await db.scalar(select(Profile.id).where(Profile.user_id == user))
            conversation = Conversation(user_id=user, language=language)
            db.add(conversation)
            await db.flush()
            opening = QUESTIONS[language][Gap.UPDATE if has_profile else Gap.BACKGROUND]
            db.add(self._message(conversation.id, 0, "assistant", opening))
            return conversation.id

    async def _own(
        self, db: AsyncSession, user: uuid.UUID, conversation: uuid.UUID, lock: bool = False
    ) -> Conversation:
        query = select(Conversation).where(
            Conversation.id == conversation, Conversation.user_id == user
        )
        found = await db.scalar(query.with_for_update() if lock else query)
        if found is None:
            raise NotFound("There is no such conversation.")
        return found

    async def conversation(
        self, user: uuid.UUID, conversation: uuid.UUID
    ) -> tuple[Conversation, list[Message], list[DecisionEvent]]:
        async with self._sessions() as db:
            found = await self._own(db, user, conversation)
            messages = await self._messages(db, conversation)
            events = await db.scalars(
                select(DecisionEvent)
                .where(DecisionEvent.conversation_id == conversation)
                .order_by(DecisionEvent.created_at)
            )
            return found, messages, list(events)

    async def _messages(self, db: AsyncSession, conversation: uuid.UUID) -> list[Message]:
        query = select(Message).where(Message.conversation_id == conversation)
        return list(await db.scalars(query.order_by(Message.position)))

    @staticmethod
    def _message(conversation: uuid.UUID, position: int, role: str, content: str) -> Message:
        return Message(conversation_id=conversation, position=position, role=role, content=content)

    async def send(
        self, user: uuid.UUID, conversation: uuid.UUID, content: str
    ) -> tuple[str, ProfileDraft | None]:
        """Handle one message. Returns the reply, and the new draft if there is one."""
        claim = datetime.now(UTC) + BUSY_FOR
        history, profile, refused = await self._claim(user, conversation, claim)
        try:
            turns = [Turn(m.role, m.content) for m in history] + [Turn("user", content)]
            reply, language, proposal, facts = await self._think(turns, profile, refused)
            return await self._save(
                conversation, claim, len(history), content, reply, language, proposal, facts
            )
        except BaseException:
            # Also when the caller hangs up: free the conversation for the next try.
            with anyio.CancelScope(shield=True):
                await self._release(conversation, claim)
            raise

    async def _claim(
        self, user: uuid.UUID, conversation: uuid.UUID, until: datetime
    ) -> tuple[list[Message], ProfileContent | None, ProfileDraft | None]:
        async with self._sessions.begin() as db:
            found = await self._own(db, user, conversation)
            if found.status == ConversationStatus.COMPLETED:
                raise Conflict("This conversation is finished. Start a new one.")
            history = await self._messages(db, conversation)
            if sum(m.role == "user" for m in history) >= self._per_conversation:
                raise LimitReached("This conversation is full. Start a new one.")
            claimed = await db.execute(
                update(Conversation)
                .where(
                    Conversation.id == conversation,
                    or_(
                        Conversation.busy_until.is_(None),
                        Conversation.busy_until < datetime.now(UTC),
                    ),
                )
                .values(busy_until=until)
                .returning(Conversation.id)
            )
            if claimed.first() is None:
                raise Conflict("The assistant is still answering your last message.")
            await self._count_usage(db, user)
            profile = await db.scalar(select(Profile).where(Profile.user_id == user))
            # Read again now that the conversation is ours.
            history = await self._messages(db, conversation)
            last = await db.scalar(
                select(ProfileDraft)
                .where(ProfileDraft.conversation_id == conversation)
                .order_by(ProfileDraft.created_at.desc())
                .limit(1)
            )
            return history, _content(profile), last

    async def _think(
        self,
        turns: Sequence[Turn],
        profile: ProfileContent | None,
        last: ProfileDraft | None,
    ) -> tuple[str, Language, ProfileContent | None, int]:
        found = await extract(self._model, turns)
        language = found.language
        # After a first draft, every message is feedback: always answer with a new one.
        gap = None if last and found.facts else next_gap(found.facts, profile is not None)
        if gap:
            return await ask(self._model, turns, gap, language), language, None, 0
        proposal = await write_draft(
            self._model,
            facts=found.facts,
            language=language,
            current_profile=profile,
            last_draft=ProfileContent.model_validate(last.content) if last else None,
            feedback=[t.content for t in turns if t.role == "user"][-3:] if last else (),
        )
        return DRAFT_READY[language], language, proposal, len(found.facts)

    async def _save(
        self,
        conversation: uuid.UUID,
        claim: datetime,
        position: int,
        content: str,
        reply: str,
        language: Language,
        proposal: ProfileContent | None,
        facts: int,
    ) -> tuple[str, ProfileDraft | None]:
        async with self._sessions.begin() as db:
            found = await db.scalar(
                select(Conversation).where(Conversation.id == conversation).with_for_update()
            )
            if found is None:
                raise NotFound("There is no such conversation.")
            if found.busy_until != claim or found.status == ConversationStatus.COMPLETED:
                raise Conflict("The conversation changed in the meantime. Send it again.")
            db.add(self._message(conversation, position, "user", content))
            db.add(self._message(conversation, position + 1, "assistant", reply))
            found.language = language
            found.busy_until = None
            if proposal is None:
                return reply, None
            old = await self._pending(db, conversation)
            if old:
                old.status, old.decided_at = DraftStatus.SUPERSEDED, datetime.now(UTC)
                self._log(db, old, EventType.DRAFT_SUPERSEDED)
                await db.flush()  # free the "one pending draft" slot first
            draft = ProfileDraft(conversation_id=conversation, content=proposal.model_dump())
            db.add(draft)
            await db.flush()
            self._log(db, draft, EventType.DRAFT_CREATED, model=self._model.name, facts=facts)
            found.status = ConversationStatus.DRAFT_READY
            return reply, draft

    async def _release(self, conversation: uuid.UUID, claim: datetime) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(Conversation)
                .where(Conversation.id == conversation, Conversation.busy_until == claim)
                .values(busy_until=None)
            )

    # ---------------------------------------------------------------- drafts

    @staticmethod
    def _log(db: AsyncSession, draft: ProfileDraft, event: EventType, **details: Any) -> None:
        """Ids, versions and field names. The texts themselves stay in the draft."""
        what = {"draft_id": str(draft.id), "version": draft.version, **details}
        db.add(DecisionEvent(conversation_id=draft.conversation_id, event_type=event, details=what))

    async def _pending(self, db: AsyncSession, conversation: uuid.UUID) -> ProfileDraft | None:
        return await db.scalar(
            select(ProfileDraft).where(
                ProfileDraft.conversation_id == conversation,
                ProfileDraft.status == DraftStatus.PENDING,
            )
        )

    async def latest_draft(self, user: uuid.UUID, conversation: uuid.UUID) -> ProfileDraft:
        async with self._sessions() as db:
            await self._own(db, user, conversation)
            draft = await db.scalar(
                select(ProfileDraft)
                .where(ProfileDraft.conversation_id == conversation)
                .order_by(ProfileDraft.created_at.desc())
                .limit(1)
            )
            if draft is None:
                raise NotFound("There is no draft yet. Keep talking.")
            return draft

    async def _open_draft(
        self, db: AsyncSession, user: uuid.UUID, draft_id: uuid.UUID, version: int
    ) -> tuple[ProfileDraft, Conversation]:
        """The user's own pending draft, locked. The conversation is always locked first."""
        owner = await db.scalar(
            select(ProfileDraft.conversation_id)
            .join(Conversation, Conversation.id == ProfileDraft.conversation_id)
            .where(ProfileDraft.id == draft_id, Conversation.user_id == user)
        )
        if owner is None:
            raise NotFound("There is no such draft.")
        conversation = await self._own(db, user, owner, lock=True)
        draft = await db.get_one(ProfileDraft, draft_id, with_for_update=True)
        if draft.status != DraftStatus.PENDING:
            raise Conflict(f"This draft is already {draft.status}.")
        if draft.version != version:
            raise Conflict("This draft changed since you last saw it. Read it again first.")
        return draft, conversation

    async def edit(
        self, user: uuid.UUID, draft_id: uuid.UUID, version: int, changes: dict[str, Any]
    ) -> ProfileDraft:
        async with self._sessions.begin() as db:
            draft, _ = await self._open_draft(db, user, draft_id, version)
            new = ProfileContent.model_validate(draft.content | changes).model_dump()
            changed = sorted(name for name in new if new[name] != draft.content[name])
            if changed:
                draft.content, draft.version = new, draft.version + 1
                self._log(db, draft, EventType.DRAFT_EDITED, fields=changed)
            return draft

    async def approve(self, user: uuid.UUID, draft_id: uuid.UUID, version: int) -> Profile:
        """The only place in Misbeh that writes a profile."""
        async with self._sessions.begin() as db:
            draft, conversation = await self._open_draft(db, user, draft_id, version)
            now = datetime.now(UTC)
            values = ProfileContent.model_validate(draft.content).model_dump()
            profile = (
                await db.scalars(
                    insert(Profile)
                    .values(user_id=user, updated_at=now, **values)
                    .on_conflict_do_update(
                        index_elements=[Profile.user_id], set_={**values, "updated_at": now}
                    )
                    .returning(Profile)
                )
            ).one()
            draft.status, draft.decided_at, draft.profile_id = DraftStatus.APPROVED, now, profile.id
            conversation.status = ConversationStatus.COMPLETED
            self._log(db, draft, EventType.DRAFT_APPROVED, profile_id=str(profile.id))
            return profile

    async def reject(
        self, user: uuid.UUID, draft_id: uuid.UUID, version: int, reason: str | None
    ) -> ProfileDraft:
        """Nothing is saved to the profile. The conversation goes on."""
        async with self._sessions.begin() as db:
            draft, conversation = await self._open_draft(db, user, draft_id, version)
            if conversation.busy_until and conversation.busy_until > datetime.now(UTC):
                raise Conflict("The assistant is still answering your last message.")
            draft.status, draft.decided_at = DraftStatus.REJECTED, datetime.now(UTC)
            conversation.status = ConversationStatus.COLLECTING
            self._log(db, draft, EventType.DRAFT_REJECTED, reason_given=reason is not None)
            said = select(func.count()).where(Message.conversation_id == conversation.id)
            position = await db.scalar(said) or 0
            if reason:
                db.add(self._message(conversation.id, position, "user", reason))
                position += 1
            question = ASK_WHAT_TO_CHANGE[Language(conversation.language)]
            db.add(self._message(conversation.id, position, "assistant", question))
            return draft

    async def profile(self, user: uuid.UUID, profile_id: uuid.UUID) -> Profile:
        async with self._sessions() as db:
            found = await db.scalar(
                select(Profile).where(Profile.id == profile_id, Profile.user_id == user)
            )
            if found is None:
                raise NotFound("There is no such profile.")
            return found
