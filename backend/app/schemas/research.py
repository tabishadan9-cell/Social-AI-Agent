from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_serializer, field_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ResearchContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(ResearchContract):
    id: str
    original_url: str = Field(max_length=2048)
    resolved_url: HttpUrl
    title: Text
    publisher_domain: str
    retrieved_at: AwareDatetime
    published_on: date | None = None
    credibility: Literal["primary", "secondary"]
    credibility_reason: Text

    @field_serializer("resolved_url")
    def serialize_resolved_url(self, value: HttpUrl) -> str:
        return str(value)

    @field_validator("original_url")
    @classmethod
    def preserve_original_url(cls, value: str) -> str:
        HttpUrl(value)
        return value


class Evidence(ResearchContract):
    source_id: str
    quote: Text


class Finding(ResearchContract):
    claim: Text
    evidence: list[Evidence] = Field(min_length=1, max_length=4)
    requirement_ids: list[str] = Field(max_length=30)


class Topic(ResearchContract):
    title: Text
    angle: Text
    finding_numbers: list[int] = Field(min_length=1, max_length=12)


class ResearchDetails(ResearchContract):
    id: UUID
    status: Literal["sufficient", "insufficient"]
    summary: str
    sources: list[Source]
    key_findings: list[Finding]
    topics: list[Topic]
    queries: list[str]
    rounds: int
    gaps: list[str]
