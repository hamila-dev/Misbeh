"""The professional profile, and the facts it is built from."""

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints


class Language(StrEnum):
    EN = "en"
    FR = "fr"
    AR = "ar"


class FactKind(StrEnum):
    BACKGROUND = "background"  # studies, jobs, projects, experience
    STRENGTH = "strength"  # skills and interests
    GOAL = "goal"  # what the person is looking for


class Fact(BaseModel):
    """Something the user said, with their own words as proof."""

    model_config = ConfigDict(frozen=True)

    kind: FactKind
    statement: str = Field(min_length=1, max_length=300)
    quote: str = Field(min_length=1, max_length=500)


def _unique(tags: list[str]) -> list[str]:
    return list(dict.fromkeys(tags))


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=40)]
Tags = Annotated[list[Tag], Field(min_length=1, max_length=8), AfterValidator(_unique)]


class ProfileContent(BaseModel):
    """What the user approves. Drafts and edits must both fit this."""

    model_config = ConfigDict(extra="forbid")

    who_i_am: Text
    what_im_looking_for: Text
    intent_tags: Tags
