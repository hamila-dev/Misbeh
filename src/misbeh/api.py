"""The HTTP routes. They translate between JSON and the service, nothing more."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .db import Conversation, ConversationStatus, DecisionEvent, DraftStatus, EventType, Message
from .errors import NotSignedIn
from .profile import Language, ProfileContent, Tags, Text
from .service import Service

# ---------------------------------------------------------------- who and what

bearer = HTTPBearer(auto_error=False)


def get_service(request: Request) -> Service:
    return request.app.state.service


ServiceDep = Annotated[Service, Depends(get_service)]


async def current_user(
    request: Request,
    service: ServiceDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> uuid.UUID:
    if credentials is None:
        raise NotSignedIn("Sign in first.")
    subject = await request.app.state.verifier.subject(credentials.credentials)
    return await service.user_id(subject)


CurrentUser = Annotated[uuid.UUID, Depends(current_user)]

# ---------------------------------------------------------------- JSON in


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewConversation(_In):
    language: Language = Language.EN


class NewMessage(_In):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Decision(_In):
    version: int = Field(ge=1, description="The draft version the user is looking at.")


class Rejection(Decision):
    reason: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
        | None
    ) = None


class Edit(Decision):
    who_i_am: Text | None = None
    what_im_looking_for: Text | None = None
    intent_tags: Tags | None = None

    @model_validator(mode="after")
    def _has_a_change(self) -> "Edit":
        if not self.changes():
            raise ValueError("give at least one field to change")
        return self

    def changes(self) -> dict[str, Any]:
        return self.model_dump(exclude={"version"}, exclude_none=True)


# ---------------------------------------------------------------- JSON out


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class MessageOut(_Out):
    role: str
    content: str
    created_at: datetime


class EventOut(_Out):
    event_type: EventType
    details: dict[str, Any]
    created_at: datetime


class ConversationOut(_Out):
    id: uuid.UUID
    status: ConversationStatus
    language: Language
    created_at: datetime
    messages: list[MessageOut]
    decisions: list[EventOut]

    @classmethod
    def of(
        cls, found: tuple[Conversation, list[Message], list[DecisionEvent]]
    ) -> "ConversationOut":
        conversation, messages, events = found
        return cls(
            id=conversation.id,
            status=ConversationStatus(conversation.status),
            language=Language(conversation.language),
            created_at=conversation.created_at,
            messages=[MessageOut.model_validate(m) for m in messages],
            decisions=[EventOut.model_validate(e) for e in events],
        )


class DraftOut(_Out):
    id: uuid.UUID
    conversation_id: uuid.UUID
    status: DraftStatus
    version: int
    content: ProfileContent
    created_at: datetime


class Reply(BaseModel):
    reply: str
    draft: DraftOut | None = Field(description="Present when a new draft is ready for approval.")


class ProfileOut(_Out):
    id: uuid.UUID
    who_i_am: str
    what_im_looking_for: str
    intent_tags: list[str]
    updated_at: datetime


class Me(BaseModel):
    profile_id: uuid.UUID | None
    open_conversation_id: uuid.UUID | None


class Problem(BaseModel):
    code: str
    detail: str


router = APIRouter(
    responses={code: {"model": Problem} for code in (401, 404, 409, 429, 503)},
)

# ---------------------------------------------------------------- routes


@router.get("/me", tags=["me"])
async def get_me(user: CurrentUser, service: ServiceDep) -> Me:
    """Where the user left off."""
    profile, conversation = await service.overview(user)
    return Me(profile_id=profile, open_conversation_id=conversation)


@router.delete("/me", tags=["me"], status_code=status.HTTP_204_NO_CONTENT)
async def delete_me(user: CurrentUser, service: ServiceDep) -> None:
    """Erase the user, their conversations, drafts and profile. This cannot be undone."""
    await service.forget(user)


@router.post("/conversations", tags=["conversations"], status_code=status.HTTP_201_CREATED)
async def create_conversation(
    user: CurrentUser, service: ServiceDep, body: NewConversation | None = None
) -> ConversationOut:
    """Start a conversation. It opens with the assistant's first question."""
    language = body.language if body else Language.EN
    conversation = await service.start(user, language)
    return ConversationOut.of(await service.conversation(user, conversation))


@router.get("/conversations/{conversation_id}", tags=["conversations"])
async def get_conversation(
    conversation_id: uuid.UUID, user: CurrentUser, service: ServiceDep
) -> ConversationOut:
    """The messages, and every decision taken about its drafts."""
    return ConversationOut.of(await service.conversation(user, conversation_id))


@router.post("/conversations/{conversation_id}/messages", tags=["conversations"])
async def send_message(
    conversation_id: uuid.UUID, body: NewMessage, user: CurrentUser, service: ServiceDep
) -> Reply:
    """Send a message. The reply is the next question, or a draft to approve."""
    reply, draft = await service.send(user, conversation_id, body.content)
    return Reply(reply=reply, draft=DraftOut.model_validate(draft) if draft else None)


@router.get("/conversations/{conversation_id}/draft", tags=["drafts"])
async def get_draft(conversation_id: uuid.UUID, user: CurrentUser, service: ServiceDep) -> DraftOut:
    """The latest draft of a conversation."""
    return DraftOut.model_validate(await service.latest_draft(user, conversation_id))


@router.patch("/drafts/{draft_id}", tags=["drafts"])
async def edit_draft(
    draft_id: uuid.UUID, body: Edit, user: CurrentUser, service: ServiceDep
) -> DraftOut:
    """Change a pending draft. Its version goes up."""
    return DraftOut.model_validate(await service.edit(user, draft_id, body.version, body.changes()))


@router.post("/drafts/{draft_id}/approve", tags=["drafts"])
async def approve_draft(
    draft_id: uuid.UUID, body: Decision, user: CurrentUser, service: ServiceDep
) -> ProfileOut:
    """Save the draft as the user's profile. Nothing else ever writes to a profile."""
    return ProfileOut.model_validate(await service.approve(user, draft_id, body.version))


@router.post("/drafts/{draft_id}/reject", tags=["drafts"])
async def reject_draft(
    draft_id: uuid.UUID, body: Rejection, user: CurrentUser, service: ServiceDep
) -> DraftOut:
    """Refuse the draft. The profile stays as it was and the conversation goes on."""
    return DraftOut.model_validate(await service.reject(user, draft_id, body.version, body.reason))


@router.get("/profiles/{profile_id}", tags=["profiles"])
async def get_profile(profile_id: uuid.UUID, user: CurrentUser, service: ServiceDep) -> ProfileOut:
    """The user's approved profile. Other people's profiles do not exist here."""
    return ProfileOut.model_validate(await service.profile(user, profile_id))
