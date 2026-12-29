"""Worker contracts for specialist agents registered by the backend."""

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.supervisor import Artifact, PlannedTask, Stage, WorkflowRequest


class AgentContext(BaseModel):
    run_id: UUID
    brief: WorkflowRequest
    task: PlannedTask
    previous_outputs: dict[Stage, Artifact]
    attempt: int
    revision_feedback: str | None = None
    workspace_knowledge: list[dict[str, str]] = Field(default_factory=list)
    revision_budgets: dict[Stage, int] = Field(default_factory=dict)


class Specialist(Protocol):
    def __call__(self, context: AgentContext, /) -> Mapping[str, object] | Artifact: ...


class SpecialistUnavailable(Exception):
    """Report an unavailable dependency or service."""


class RetryableAgentError(Exception):
    """Report a transient failure. Workers should bound their own I/O calls."""


class AgentOutputRejected(Exception):
    """Report exhausted specialist validation without treating it as a crash."""
