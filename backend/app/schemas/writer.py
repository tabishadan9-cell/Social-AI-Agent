from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Platform = Literal["linkedin", "facebook", "instagram", "x"]
Tone = Literal["professional", "educational", "conversational"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]


class WriterContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WritingOptions(WriterContract):
    count: int | None = Field(default=None, ge=1, le=3)
    variations: int | None = Field(default=None, ge=1, le=3)
    language: Text | None = None
    content_type: Literal["post", "caption"] | None = None
    audience: Text | None = None
    tone: Tone | None = None


class WritingPlan(WriterContract):
    platform: Platform
    count: int = Field(ge=1, le=3)
    variations: int = Field(ge=1, le=3)
    language: Text
    content_type: Literal["post", "caption"]
    audience: Text
    tone: Tone


class PostCandidate(WriterContract):
    topic_number: int = Field(ge=1, le=3)
    variation: int = Field(ge=1, le=3)
    research_topic: int | None = Field(ge=1)
    title: Text
    hook: Text
    body: Body
    caption: Body
    hashtags: list[Text] = Field(max_length=12)
    cta: Text | None
    image_prompt: Body
    finding_numbers: list[int] = Field(max_length=12)
    knowledge_numbers: list[int] = Field(max_length=8)


class Draft(PostCandidate):
    id: UUID
    status: Literal["draft"] = "draft"
    publish_text: Body
    source_urls: list[str]


class WritingBatch(WriterContract):
    workflow_id: UUID
    plan: WritingPlan
    drafts: list[Draft] = Field(min_length=1, max_length=9)
