"""Strict schemas: unknown keys, coerced types and oversized values are rejected."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

Mode = Literal["dry_run", "live"]
ConnectorName = Literal["gmail", "slack", "hubspot"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _one_line(value: str) -> str:
    if re.search(r"[\x00-\x1f\x7f\u2028\u2029]", value):
        raise ValueError("control characters and line breaks are not allowed")
    return value.strip()


def _filled(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _real_date(value: str) -> str:
    date.fromisoformat(value)
    return value


Line = Annotated[str, Field(max_length=300), AfterValidator(_one_line)]
Filled = Annotated[Line, AfterValidator(_filled)]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(_real_date)]


class Evidence(Strict):
    field: Line
    quote: Annotated[str, Field(min_length=3, max_length=2000)]
    source: Line
    observed_at: Line
    confidence: Annotated[float, Field(ge=0, le=1)]


class Message(Strict):
    """Exactly what a reviewer approves: destination, account, mode and full text."""

    connector: ConnectorName
    tool: Line
    account: Line
    mode: Mode
    recipient: Annotated[str, Field(min_length=1, max_length=254), AfterValidator(_one_line)]
    subject: Line
    body: Annotated[str, Field(min_length=1, max_length=5000)]
    company: Line = ""
    signal: Annotated[str, Field(max_length=2000)] = ""
    evidence: list[Evidence] = []
    flags: list[Line] = []
    revises: int | None = None


FieldName = Literal[
    "domain",
    "industry",
    "employees",
    "country",
    "contact_name",
    "contact_title",
    "technology",
    "description",
    "news",
]


class FieldValue(Strict):
    value: Annotated[str, Field(min_length=1, max_length=1000)]
    source: Line
    confidence: Annotated[float, Field(ge=0, le=1)]
    observed_at: Day


class EnrichedLead(Strict):
    company: Annotated[str, Field(min_length=1, max_length=200)]
    signal: Annotated[str, Field(max_length=2000)]
    email: Annotated[str, Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
    fields: dict[FieldName, FieldValue]


class Weights(Strict):
    industry: Annotated[int, Field(ge=0, le=100)]
    size: Annotated[int, Field(ge=0, le=100)]
    geography: Annotated[int, Field(ge=0, le=100)]
    intent: Annotated[int, Field(ge=1, le=100)]


class IcpConfig(Strict):
    weights: Weights
    industries: list[Line]
    countries: list[Line]
    employees_min: Annotated[int, Field(ge=0)]
    employees_max: int
    minimum_score: Annotated[int, Field(ge=0, le=100)]
    disqualify_industries: list[Line]
    disqualify_below_employees: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _range(self) -> "IcpConfig":
        if self.employees_max < self.employees_min:
            raise ValueError("employees_max must be at least employees_min")
        return self


class Offer(Strict):
    """The only sentences a draft may use without quoting evidence."""

    greeting: Filled
    value: Filled
    ask: Filled
    follow_up: Filled
    close: Filled
    signature: Filled


class Sentence(Strict):
    text: Annotated[str, Field(min_length=1, max_length=2500)]
    evidence: str | None
    quote: str | None


class DraftStep(Strict):
    subject: Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_one_line)]
    sentences: Annotated[list[Sentence], Field(min_length=1, max_length=12)]


class DraftReply(Strict):
    steps: Annotated[list[DraftStep], Field(min_length=3, max_length=3)]


Support = Literal["yes", "partial", "no", "unknown"]


class SourceNote(Strict):
    claim: Annotated[str, Field(max_length=1000)]
    source: Filled
    observed_at: Day


class Competitor(Strict):
    name: Line
    positioning: Annotated[str, Field(max_length=1000)]
    pricing: Line
    support: dict[str, Support]
    sources: list[SourceNote]


class Market(Strict):
    product: Line
    criteria: list[Line]
    ours: dict[str, Support]
    competitors: list[Competitor]

    @model_validator(mode="after")
    def _distinct(self) -> "Market":
        if len({rival.name for rival in self.competitors}) != len(self.competitors):
            raise ValueError("competitor names must be different")
        return self


class InjectionVerdict(Strict):
    injection: bool


# --- request bodies -------------------------------------------------------------------

Reason = Filled
# A whole address, or @domain.example for everyone at a domain.
Address = Annotated[str, Field(max_length=254, pattern=r"^[^@\s]*@[^@\s]+\.[^@\s]+$")]


class DraftChoice(Strict):
    lead: Annotated[int, Field(ge=0)]
    step: Annotated[int, Field(ge=0, le=2)]
    connector: ConnectorName = "gmail"


class Revision(Strict):
    subject: Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_one_line)]
    body: Annotated[str, Field(min_length=1, max_length=5000)]


class Outcome(Strict):
    outcome: Literal["replied", "meeting", "bounced", "unsubscribed"]


class Rejection(Strict):
    reason: Reason


class Settlement(Strict):
    delivered: bool


class Controls(Strict):
    paused: bool


class Suppression(Strict):
    address: Address
    reason: Reason


class Unsuppression(Strict):
    address: Address


class Resume(Strict):
    address: Address
    mode: Mode
