from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Status = Literal["passed", "needs_revision", "rejected"]
Target = Literal["writing", "images", "research"]
Point = Annotated[int, Field(ge=0, le=100, strict=True)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Category = Literal["factual_accuracy", "content_quality", "image_quality", "grammar_readability",
                   "platform_optimization", "audience_style", "originality"]
IssueCode = Literal[
    "requirements", "quality", "unsupported_claim", "factual_inaccuracy", "fabricated_information",
    "grammar", "platform", "style", "duplicate", "plagiarism_risk", "image_quality", "copyright",
    "license_unverified", "safety", "privacy", "dependency",
]
CRITICAL_CODES = {"factual_inaccuracy", "fabricated_information", "copyright", "license_unverified", "safety", "privacy"}


class ReviewContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewScores(ReviewContract):
    factual_accuracy: Point
    content_quality: Point
    image_quality: Point
    grammar_readability: Point
    platform_optimization: Point
    audience_style: Point
    originality: Point


class ReviewPolicy(ReviewContract):
    weights: ReviewScores = Field(default_factory=lambda: ReviewScores(
        factual_accuracy=25, content_quality=20, image_quality=15, grammar_readability=10,
        platform_optimization=10, audience_style=10, originality=10,
    ))
    pass_threshold: Point = 51
    revision_threshold: Point = 50

    @model_validator(mode="after")
    def valid_policy(self):
        if (sum(self.weights.model_dump().values()) != 100 or self.weights.image_quality == 100
                or not 0 < self.revision_threshold < self.pass_threshold <= 100):
            raise ValueError("Use weights totaling 100 with ordered positive thresholds")
        return self


class ReviewIssue(ReviewContract):
    category: Category
    code: IssueCode
    target: Target
    feedback: Note


class ClaimAssessment(ReviewContract):
    claim: Note
    evidence_numbers: list[int] = Field(max_length=12)
    verdict: Literal["supported", "unsupported", "contradicted", "fabricated"]


class ModelAssessment(ReviewContract):
    scores: ReviewScores
    claims: list[ClaimAssessment] = Field(max_length=25)
    issues: list[ReviewIssue] = Field(max_length=28)
    feedback: Note


class PostReview(ReviewContract):
    post_id: UUID
    status: Status
    scores: ReviewScores
    points: dict[Category, float | None]
    total: Point
    issues: list[ReviewIssue]
    feedback: Note


    @model_validator(mode="after")
    def critical_issues_reject(self):
        if any(issue.code in CRITICAL_CODES for issue in self.issues) and self.status != "rejected":
            raise ValueError("A critical issue requires rejection")
        return self


class ReviewReport(ReviewContract):
    workflow_id: UUID
    attempt: int = Field(ge=1)
    status: Status
    posts: list[PostReview] = Field(min_length=1, max_length=9)
    revision_targets: list[Target] = Field(default_factory=list)
    requires_human: bool = False
    escalation_reason: Note | None = None
    policy: ReviewPolicy


    @model_validator(mode="after")
    def consistent_decision(self):
        expected = min((post.status for post in self.posts), key=("rejected", "needs_revision", "passed").index)
        if self.status != expected or self.status == "rejected" and not self.requires_human:
            raise ValueError("Aggregate review decision must reflect the least favorable post")
        if self.requires_human != bool(self.escalation_reason):
            raise ValueError("Escalated reviews must include a reason")
        return self
