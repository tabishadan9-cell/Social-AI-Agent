from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from app.schemas.images import ImageOutput
from app.schemas.review import ReviewReport
from app.schemas.research import ResearchDetails
from app.schemas.writer import WritingBatch, WritingOptions

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12_000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stage(StrEnum):
    RESEARCH = "research"
    WRITING = "writing"
    IMAGES = "images"
    REVIEW = "review"
    SCHEDULING = "scheduling"
    ANALYTICS = "analytics"


class Requirement(Contract):
    stage: Stage
    instruction: ShortText
    required_terms: list[ShortText] = Field(default_factory=list, max_length=10)


class WorkflowRequest(Contract):
    goal: LongText
    writing: WritingOptions | None = None
    source_material: list[LongText] = Field(default_factory=list, max_length=10)
    instructions: list[ShortText] = Field(default_factory=list, max_length=20)
    stages: list[Stage] = Field(default_factory=list, max_length=6)
    requirements: list[Requirement] = Field(default_factory=list, max_length=25)
    platform: Literal["linkedin", "facebook", "instagram", "x"] | None = None


class ResearchOutput(Contract):
    findings: list[ShortText] = Field(max_length=25)
    research: ResearchDetails | None = None


class WritingOutput(Contract):
    title: ShortText
    body: LongText
    content: WritingBatch | None = None


class ReviewOutput(Contract):
    approved: bool
    feedback: ShortText
    report: ReviewReport | None = None


class ScheduleTarget(Contract):
    account_id: ShortText
    platform: ShortText


class ScheduleSlot(Contract):
    post_id: ShortText
    title: ShortText
    scheduled_at: AwareDatetime
    local_time: ShortText
    timezone: ShortText
    accounts: list[ScheduleTarget]
    method: Literal["manual", "automatic"]
    status: Literal["proposed", "scheduled"]


class SchedulingOutput(Contract):
    slots: list[ScheduleSlot] = Field(default_factory=list, max_length=25)
    suggested_times: list[AwareDatetime] = Field(max_length=25)
    detail: LongText | None = None


class AnalyticsOutput(Contract):
    report: dict | None = None
    summary: LongText
    observations: list[ShortText] = Field(min_length=1, max_length=25)


Artifact = ResearchOutput | WritingOutput | ImageOutput | ReviewOutput | SchedulingOutput | AnalyticsOutput

OUTPUT_TYPES = {
    Stage.RESEARCH: ResearchOutput,
    Stage.WRITING: WritingOutput,
    Stage.IMAGES: ImageOutput,
    Stage.REVIEW: ReviewOutput,
    Stage.SCHEDULING: SchedulingOutput,
    Stage.ANALYTICS: AnalyticsOutput,
}


class PlannedTask(Contract):
    stage: Stage
    objective: ShortText
    depends_on: list[Stage] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)


class WorkflowPlan(Contract):
    brief: WorkflowRequest
    tasks: list[PlannedTask]
    clarification: str | None = None


class Attempt(Contract):
    number: int
    status: Literal["passed", "retry", "failed", "rework"]
    detail: str


class TaskProgress(Contract):
    stage: Stage
    status: Literal["pending", "succeeded", "failed", "blocked"] = "pending"
    attempts: list[Attempt] = Field(default_factory=list)
    output: Artifact | None = None
    detail: str | None = None


class WorkflowResult(Contract):
    id: UUID
    started_at: datetime
    status: Literal["succeeded", "failed", "blocked", "needs_input", "needs_human_review", "awaiting_approval", "canceled"]
    plan: WorkflowPlan
    tasks: list[TaskProgress]
    termination_reason: str
