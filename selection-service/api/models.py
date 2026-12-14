"""Business input schemas. Unknown fields are rejected."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

Role = Literal["coordinator","speaker","reviewer"]

class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Code = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^*]+$"
    ),
]
Text = Annotated[str, StringConstraints(max_length=12000)]
Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class Edition(Body):
    edition_id: Code


class Days(Body):
    confirmation_days: int = Field(ge=1, le=36500)


class RoundIn(Edition, Days):
    title: str = Field(default="", max_length=180)
    deadline: str
    criteria: list[Short] = Field(min_length=1, max_length=40)
    min_reviews: int = Field(ge=1, le=100)


class ProposalIn(Body):
    title: str = Field(default="", max_length=300)
    abstract: Text = ""
    public_description: Text = ""
    committee_notes: Text = ""
    audience: Text = ""
    benefit: Text = ""
    format: str = Field(default="", max_length=120)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    language: str = Field(default="", max_length=120)
    authors: list[Short] = Field(default_factory=list, max_length=50)


class Edit(ProposalIn):
    base_version: int = Field(ge=1)
    expected_status: Literal["draft","in_review","submitted","revision_requested"]


class Submit(Body):
    version: int = Field(ge=1)


class Assign(Body):
    reviewer_id: Short


class Review(Body):
    scores: dict[str, StrictInt]
    justification: Text
    version: int | None = Field(default=None, ge=1)


class Message(Body):
    body: Text
    visibility: Literal["internal", "speaker"] = "speaker"
    version: int | None = Field(default=None, ge=1)


class Decision(Body):
    outcome: Literal["accepted", "rejected", "revision_requested"]
    speaker_feedback: Text = ""
    version: int | None = Field(default=None, ge=1)


class Conflict(Body):
    reason: Text


class Revision(Body):
    approved: bool
    version: int | None = Field(default=None, ge=1)
