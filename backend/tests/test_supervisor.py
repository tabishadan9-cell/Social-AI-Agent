from datetime import UTC, datetime
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.agents.specialist import RetryableAgentError
from app.agents.supervisor import Supervisor
from app.main import create_app
from app.schemas.supervisor import (
    Requirement,
    Stage,
    WorkflowRequest,
    WritingOutput,
)


def test_plan_recognizes_diagram_requests():
    plan = Supervisor().plan(WorkflowRequest(goal="Draft a post with a diagram"))
    assert [task.stage for task in plan.tasks] == [Stage.WRITING, Stage.IMAGES, Stage.REVIEW]


def test_plan_infers_social_stages_dependencies_and_review():
    plan = Supervisor().plan(WorkflowRequest(
        goal="Research launch trends, draft a LinkedIn post, and suggest a posting time.",
        platform="linkedin",
    ))
    assert [task.stage for task in plan.tasks] == [
        Stage.RESEARCH, Stage.WRITING, Stage.REVIEW, Stage.SCHEDULING,
    ]
    assert plan.tasks[-1].depends_on == [Stage.RESEARCH, Stage.WRITING, Stage.REVIEW]
    assert plan.brief.platform == "linkedin"


def test_ambiguous_and_live_publication_goals_need_input():
    supervisor = Supervisor()
    for goal in ("Help me grow", "Write and publish a live post"):
        result = supervisor.run(WorkflowRequest(goal=goal))
        assert result.status == "needs_input"
        assert result.tasks == []


def test_research_retry_then_review_requests_a_revision():
    order = []

    def research(context):
        order.append(context.task.stage)
        if context.attempt == 1:
            raise RetryableAgentError()
        return {"findings": ["Audience values concrete examples."]}

    def writer(context):
        order.append(context.task.stage)
        assert context.previous_outputs[Stage.RESEARCH].findings
        assert context.brief.instructions == ["Use a practical tone"]
        if context.attempt == 2:
            assert context.revision_feedback == "End with a question."
        return {"title": "Launch", "body": "A practical example. " + ("Ready?" if context.attempt == 2 else "")}

    def review(context):
        order.append(context.task.stage)
        draft = context.previous_outputs[Stage.WRITING]
        approved = draft.body.endswith("?")
        return {"approved": approved, "feedback": "Ready for scheduling." if approved else "End with a question."}

    def scheduling(context):
        order.append(context.task.stage)
        assert context.previous_outputs[Stage.REVIEW].approved
        return {"suggested_times": [datetime(2030, 1, 2, 12, tzinfo=UTC)]}

    result = Supervisor({
        Stage.RESEARCH: research, Stage.WRITING: writer, Stage.REVIEW: review, Stage.SCHEDULING: scheduling,
    }).run(WorkflowRequest(
        goal="Research and draft a post, then suggest a posting time.",
        instructions=["Use a practical tone"],
        requirements=[
            Requirement(stage=Stage.WRITING, instruction="Include an example", required_terms=["example"]),
            Requirement(stage=Stage.RESEARCH, instruction="Find audience insights"),
            Requirement(stage=Stage.SCHEDULING, instruction="Provide a timezone-aware suggestion"),
        ],
    ))
    assert result.status == "succeeded"
    assert order == [Stage.RESEARCH, Stage.RESEARCH, Stage.WRITING, Stage.REVIEW, Stage.WRITING, Stage.REVIEW, Stage.SCHEDULING]
    assert [attempt.status for attempt in result.tasks[0].attempts] == ["retry", "passed"]
    assert [attempt.status for attempt in result.tasks[2].attempts] == ["rework", "passed"]
    assert isinstance(result.tasks[1].output, WritingOutput)
    assert result.tasks[1].output.body.endswith("Ready?")


def test_quality_failures_are_bounded_and_block_dependents():
    writer = Mock(side_effect=[{"title": "Missing body"}, {"title": "Draft", "body": "Wrong topic"}])
    review = Mock()
    result = Supervisor({Stage.WRITING: writer, Stage.REVIEW: review}, max_attempts=2).run(
        WorkflowRequest(
            goal="Write about testing",
            requirements=[Requirement(stage=Stage.WRITING, instruction="Mention testing", required_terms=["testing"])],
        )
    )
    assert result.status == "failed"
    assert [task.status for task in result.tasks] == ["failed", "blocked"]
    assert result.tasks[0].detail == "Missing required terms: testing"
    assert writer.call_count == 2
    review.assert_not_called()


def test_reviewer_cannot_loop_forever():
    writer = Mock(return_value={"title": "Draft", "body": "Draft body."})
    review = Mock(return_value={"approved": False, "feedback": "Needs revision."})
    result = Supervisor({Stage.WRITING: writer, Stage.REVIEW: review}, max_attempts=2).run(
        WorkflowRequest(goal="Draft a post")
    )
    assert result.status == "failed"
    assert writer.call_count == review.call_count == 2
    assert [attempt.status for attempt in result.tasks[1].attempts] == ["rework", "failed"]


def test_missing_worker_blocks_dependents_but_independent_work_completes():
    analytics = Mock(return_value={"summary": "Activity increased.", "observations": ["Five posts this week."]})
    writer = Mock()
    result = Supervisor({Stage.ANALYTICS: analytics, Stage.WRITING: writer}).run(
        WorkflowRequest(goal="Research, analyze performance, and draft a post")
    )
    assert result.status == "blocked"
    assert [task.status for task in result.tasks] == ["blocked", "succeeded", "blocked", "blocked"]
    writer.assert_not_called()
    analytics.assert_called_once()


def test_unexpected_worker_failure_is_redacted_and_is_not_retried():
    analytics = Mock(side_effect=RuntimeError("private provider detail"))
    result = Supervisor({Stage.ANALYTICS: analytics}).run(WorkflowRequest(goal="Analyze performance"))
    assert result.status == "failed"
    assert "private provider detail" not in result.model_dump_json()
    analytics.assert_called_once()


def test_api_keeps_health_validates_input_and_reports_blocked_runs():
    client = TestClient(create_app())
    base = "/api/v1/supervisor"
    assert client.get("/health").json() == {"status": "ok"}
    assert client.post(f"{base}/run", json={"goal": "  "}).status_code == 422
    plan = client.post(f"{base}/plan", json={"goal": "Draft a post"})
    assert plan.status_code == 200
    assert [task["stage"] for task in plan.json()["tasks"]] == ["writing", "review"]
    response = client.post(f"{base}/run", json={"goal": "Draft a post"})
    assert response.status_code == 200
    assert response.json()["status"] == "blocked"
