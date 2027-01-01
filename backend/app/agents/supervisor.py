from traceback import extract_tb
"""Bounded orchestration for social-content specialist agents."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal, TypedDict
from uuid import UUID, uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agents.specialist import AgentContext, AgentOutputRejected, RetryableAgentError, Specialist, SpecialistUnavailable
from app.agents.supervisor_planning import OBJECTIVES, build_plan
from app.agents.writer import DraftNeedsReview
from app.schemas.images import ImageOutput
from app.schemas.supervisor import (
    OUTPUT_TYPES,
    Artifact,
    Attempt,
    PlannedTask,
    ResearchOutput,
    ReviewOutput,
    Stage,
    TaskProgress,
    WorkflowPlan,
    WorkflowRequest,
    WorkflowResult,
    WritingOutput,
)

logger = logging.getLogger(__name__)
before_stage_callback = ContextVar('before_stage_callback', default=None)


def run_checkpoint_async(coroutine):
    # psycopg async connections require a selector event loop on Windows.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(coroutine)


async def setup_checkpoints(url):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        await saver.setup()


class AgentState(TypedDict):
    approval_required: bool
    approval: str | None
    run_id: UUID
    started_at: datetime
    plan: WorkflowPlan
    tasks: dict[Stage, TaskProgress]
    next_stage: Stage | None
    revision_feedback: dict[Stage, str]


class Supervisor:
    def __init__(
        self,
        workers: Mapping[Stage, Specialist] | None = None,
        *,
        planner: Callable[[WorkflowRequest], WorkflowPlan] = build_plan,
        max_attempts: int = 3,
        checkpointer=None,
        checkpoint_url: str | None = None,
        checkpoint_owner: str | None = None,
    ) -> None:
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        self._workers = dict(workers or {})
        self._planner = planner
        self._max_attempts = max_attempts

        graph = StateGraph(AgentState)
        graph.add_node("route", self._route)
        graph.add_node("delegate", self._delegate)
        graph.add_node("approval", self._approval)
        for stage in Stage:
            graph.add_node(stage.value, self._delegate)
            graph.add_edge(stage.value, "route")
        graph.add_edge("approval", "route")
        graph.add_edge(START, "route")
        graph.add_conditional_edges("route", self._next_node, {**{stage.value: stage.value for stage in Stage}, "approval": "approval", "finish": END})
        graph.add_edge("delegate", "route")
        self._builder = graph
        self._checkpoint_url = checkpoint_url
        self._graph = graph.compile(checkpointer=checkpointer)
        self._checkpoint_owner = checkpoint_owner

    def with_saved_outputs(self, outputs: Mapping[Stage, Artifact]) -> "Supervisor":
        workers = {stage: self._workers[stage] for stage in (Stage.IMAGES, Stage.REVIEW)}
        workers.update({stage: (lambda context, output=output: output)
                        for stage, output in outputs.items()})
        return Supervisor(workers, max_attempts=1)

    def has_checkpoint(self, run_id: UUID) -> bool:
        if not self._checkpoint_owner:
            return False
        config = {"configurable": {"thread_id": f"{self._checkpoint_owner}:{run_id}"}}
        if self._checkpoint_url:
            return run_checkpoint_async(self._ahas_checkpoint(config))
        return bool(self._graph.get_state(config).values)

    def plan(self, brief: WorkflowRequest) -> WorkflowPlan:
        plan = self._planner(brief.model_copy(deep=True))
        seen: set[Stage] = set()
        for task in plan.tasks:
            if task.stage in seen or not set(task.depends_on).issubset(seen):
                raise ValueError("Planner must return unique tasks in dependency order")
            seen.add(task.stage)
        if bool(plan.clarification) == bool(plan.tasks):
            raise ValueError("Planner must return either executable tasks or a clarification")
        return plan

    def run(self, brief: WorkflowRequest, *, run_id: UUID | None = None, before_stage=None, resume: bool = False, human_required: bool = False,
            decision: str | None = None, on_progress=None) -> WorkflowResult:
        if self._checkpoint_url:
            return run_checkpoint_async(self.arun(brief, run_id=run_id, before_stage=before_stage,
                resume=resume, human_required=human_required, decision=decision, on_progress=on_progress))
        started_at = datetime.now(UTC)
        run_id = run_id or uuid4()
        plan = self.plan(brief)
        if plan.clarification:
            return WorkflowResult(
                id=run_id, started_at=started_at, plan=plan, tasks=[],
                status="needs_input", termination_reason=plan.clarification,
            )

        config = {"recursion_limit": 2 * len(Stage) * self._max_attempts + 5}
        initial = {"run_id": run_id, "started_at": started_at, "plan": plan,
                   "tasks": {task.stage: TaskProgress(stage=task.stage) for task in plan.tasks},
                   "next_stage": None, "revision_feedback": {},
                   "approval_required": bool(self._checkpoint_owner) and human_required, "approval": None}
        if self._checkpoint_owner:
            config["configurable"] = {"thread_id": f"{self._checkpoint_owner}:{run_id}"}
        token = before_stage_callback.set(before_stage)
        try:
            if resume:
                if not self._checkpoint_owner:
                    raise ValueError("Workflow checkpoints are unavailable.")
                snapshot = self._graph.get_state(config)
                if not snapshot.values or snapshot.values.get("run_id") != run_id:
                    raise ValueError("No owned checkpoint exists for this workflow.")
                if decision and not snapshot.interrupts:
                    if not snapshot.values.get("approval"):
                        raise ValueError("This thread has no pending approval.")
                command = Command(resume=decision) if decision and snapshot.interrupts else None
                state = self._stream_state(command, config) if snapshot.next else snapshot.values
            elif self._checkpoint_owner:
                state = self._stream_state(initial, config)
            else:
                state = self._graph.invoke(initial, config=config)
        finally:
            before_stage_callback.reset(token)
        return self._result(run_id, state)

    async def _ahas_checkpoint(self, config):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(self._checkpoint_url) as saver:
            return await saver.aget_tuple(config) is not None

    async def arun(self, brief, *, run_id=None, before_stage=None, resume=False, human_required=False,
                   decision=None, on_progress=None):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        if not self._checkpoint_url or not self._checkpoint_owner:
            raise ValueError("An owned asynchronous checkpoint store is required.")
        run_id = run_id or uuid4()
        started_at = datetime.now(UTC)
        config = {"recursion_limit": 2 * len(Stage) * self._max_attempts + 5,
                  "configurable": {"thread_id": f"{self._checkpoint_owner}:{run_id}"}}
        token = before_stage_callback.set(before_stage)
        try:
            async with AsyncPostgresSaver.from_conn_string(self._checkpoint_url) as saver:
                graph = self._builder.compile(checkpointer=saver)
                if resume:
                    snapshot = await graph.aget_state(config)
                    if snapshot.values.get("run_id") != run_id:
                        raise ValueError("No owned checkpoint exists for this workflow.")
                    if decision and not snapshot.interrupts and not snapshot.values.get("approval"):
                        raise ValueError("This thread has no pending approval.")
                    if not snapshot.next:
                        return self._result(run_id, snapshot.values)
                    graph_input = Command(resume=decision) if decision and snapshot.interrupts else None
                else:
                    plan = self.plan(brief)
                    if plan.clarification:
                        return WorkflowResult(id=run_id, started_at=started_at, plan=plan, tasks=[],
                                              status="needs_input", termination_reason=plan.clarification)
                    graph_input = {"run_id": run_id, "started_at": started_at, "plan": plan,
                                   "tasks": {task.stage: TaskProgress(stage=task.stage) for task in plan.tasks},
                                   "next_stage": None, "revision_feedback": {},
                                   "approval_required": human_required, "approval": None}
                latest = None
                previous = None
                async for chunk in graph.astream(graph_input, config=config, durability="sync",
                                                  stream_mode="values", version="v2"):
                    latest = chunk["data"]
                    if chunk.get("interrupts"):
                        latest = {**latest, "__interrupt__": chunk["interrupts"]}
                    progress = latest.get("tasks")
                    if on_progress and progress is not None and progress != previous:
                        await asyncio.to_thread(on_progress, list(progress.values()))
                        previous = progress
                if latest is None:
                    raise RuntimeError("The graph produced no state.")
                return self._result(run_id, latest)
        finally:
            before_stage_callback.reset(token)

    @staticmethod
    def _result(run_id, state):
        tasks = list(state["tasks"].values())
        review = state["tasks"].get(Stage.REVIEW)
        report = review.output.report if review and isinstance(review.output, ReviewOutput) else None
        if state.get("__interrupt__"):
            status, reason = "awaiting_approval", "Approve the drafts in Content Studio to continue scheduling."
        elif state.get("approval") == "rejected":
            status, reason = "canceled", "The reviewed batch was rejected."
        elif report and (report.requires_human or review.status == "blocked"):
            status, reason = "needs_human_review", (
                report.escalation_reason or "A requested revision could not complete. Inspect the review report."
            )
        elif any(task.status == "failed" for task in tasks):
            status, reason = "failed", "One or more tasks failed validation or exhausted recovery."
        elif any(task.status != "succeeded" for task in tasks):
            status, reason = "blocked", "One or more tasks require an unavailable specialist or dependency."
        else:
            status, reason = "succeeded", "Every planned task completed and passed its configured quality checks."
        return WorkflowResult(
            id=run_id, started_at=state["started_at"], status=status, plan=state["plan"],
            tasks=tasks, termination_reason=reason,
        )

    def _stream_state(self, graph_input, config):
        latest = None
        for chunk in self._graph.stream(graph_input, config=config, durability="sync",
                                        stream_mode="values", version="v2"):
            latest = chunk["data"]
            if chunk.get("interrupts"):
                latest = {**latest, "__interrupt__": chunk["interrupts"]}
        if latest is None:
            raise RuntimeError("The graph produced no state.")
        return latest

    def _route(self, state: AgentState) -> dict:
        tasks = dict(state["tasks"])
        for task in state["plan"].tasks:
            stage = task.stage
            if tasks[stage].status != "pending":
                continue
            dependencies = [tasks[parent] for parent in task.depends_on]
            waiting_on = [parent.stage.value for parent in dependencies if parent.status != "succeeded"]
            if waiting_on:
                tasks[stage] = tasks[stage].model_copy(update={
                    "status": "blocked", "detail": "Incomplete dependencies: " + ", ".join(waiting_on),
                })
            elif stage not in self._workers:
                tasks[stage] = tasks[stage].model_copy(update={
                    "status": "blocked", "detail": f"The {stage.value} specialist is not registered.",
                })
            else:
                return {"tasks": tasks, "next_stage": stage}
        return {"tasks": tasks, "next_stage": None}

    @staticmethod
    def _next_node(state: AgentState) -> str:
        if state.get("approval") == "rejected":
            return "finish"
        stage = state["next_stage"]
        review = state["tasks"].get(Stage.REVIEW)
        writing = state["tasks"].get(Stage.WRITING)
        if (state.get("approval_required") and not state.get("approval")
                and stage in {None, Stage.SCHEDULING}
                and review and review.status == "succeeded"
                and isinstance(review.output, ReviewOutput) and review.output.approved
                and writing and isinstance(writing.output, WritingOutput) and writing.output.content):
            return "approval"
        return stage.value if stage is not None else "finish"

    @staticmethod
    def _approval(state: AgentState) -> dict:
        decision = interrupt({"kind": "draft_approval", "run_id": str(state["run_id"])})
        if decision not in {"approved", "rejected"}:
            raise ValueError("Invalid approval decision.")
        return {"approval": decision}

    def _delegate(self, state: AgentState) -> dict:
        # Checkpoint serialization can restore a StrEnum as a plain string.
        stage = Stage(state["next_stage"])
        plan = state["plan"]
        task = next(item for item in plan.tasks if item.stage == stage)
        tasks = dict(state["tasks"])
        progress = tasks[stage]
        attempt = len(progress.attempts) + 1
        feedback = dict(state["revision_feedback"])

        def record(outcome: Attempt, task_status: str, output: Artifact | None = None) -> dict:
            tasks[stage] = progress.model_copy(update={
                "attempts": [*progress.attempts, outcome],
                "status": task_status,
                "detail": outcome.detail,
                "output": output,
            })
            return {"tasks": tasks, "revision_feedback": feedback}

        def fail(detail: str, retryable: bool) -> dict:
            retry = retryable and attempt < self._max_attempts
            if retry:
                feedback[stage] = detail
            return record(
                Attempt(number=attempt, status="retry" if retry else "failed", detail=detail),
                "pending" if retry else "failed",
            )

        context = AgentContext(
            run_id=state["run_id"], brief=plan.brief, task=task, attempt=attempt, revision_feedback=feedback.get(stage),
            revision_budgets={
                candidate: self._max_attempts - (len(tasks[candidate].attempts) if candidate in tasks else 0)
                - (1 if candidate == stage else 0)
                for candidate in self._workers
            },
            previous_outputs={
                parent: output for parent in task.depends_on
                if (output := tasks[parent].output) is not None
            },
        )
        callback = before_stage_callback.get()
        if callback:
            callback(stage, list(tasks.values()))
        try:
            raw = self._workers[stage](context.model_copy(deep=True))
            output = OUTPUT_TYPES[stage].model_validate(raw if isinstance(raw, Mapping) else raw.model_dump())
        except SpecialistUnavailable as error:
            logger.warning("Specialist %s dependency unavailable (%s)", stage.value, type(error.__cause__).__name__)
            return record(Attempt(number=attempt, status="failed", detail="A required specialist service is unavailable."), "blocked")
        except RetryableAgentError:
            return fail("The specialist reported a transient failure.", retryable=True)
        except DraftNeedsReview as error:
            if stage == Stage.WRITING and state.get("approval_required"):
                # This output is for inspection only. Failed dependencies block Review and Scheduling.
                return record(Attempt(number=attempt, status="failed", detail=str(error)), "failed", error.preview)
            return fail(str(error), retryable=False)
        except AgentOutputRejected as error:
            return fail(str(error), retryable=False)
        except ValidationError:
            return fail("The result did not match the required output structure.", retryable=True)
        except Exception as error:
            frame = extract_tb(error.__traceback__)[-1]
            module = frame.filename.replace("\\", "/").rsplit("/", 1)[-1]
            logger.warning("Specialist %s failed with %s in %s:%s (%s)",
                           stage.value, type(error).__name__, module, frame.lineno, frame.name)
            return fail("The specialist encountered an unexpected error.", retryable=False)

        if isinstance(output, ImageOutput):
            writer_output = context.previous_outputs.get(Stage.WRITING)
            drafts = writer_output.content.drafts if isinstance(writer_output, WritingOutput) and writer_output.content else []
            expected = {draft.id: sha256(draft.publish_text.encode()).hexdigest() for draft in drafts}
            available = {image.post_id: image.draft_fingerprint for image in output.attached}
            if (not expected or output.status != "complete" or output.unavailable
                    or available != expected or len(output.attached) != len(expected)):
                return record(
                    Attempt(number=attempt, status="failed", detail="Image retrieval could not attach a suitable image to every draft."),
                    "failed", output,
                )
            return record(
                Attempt(number=attempt, status="passed", detail="Attachments are ready for review."),
                "succeeded", output,
            )

        if isinstance(output, ResearchOutput):
            if output.research is not None and output.research.status == "insufficient":
                return record(
                    Attempt(number=attempt, status="failed", detail="Research reached its limit with unresolved gaps."),
                    "failed", output,
                )
            if not output.findings:
                return fail("The research result has no findings.", retryable=True)

        if isinstance(output, WritingOutput) and output.content is not None:
            output_text = " ".join(draft.publish_text for draft in output.content.drafts)
        else:
            output_text = " ".join(
                value if isinstance(value, str) else " ".join(str(item) for item in value)
                for value in output.model_dump(mode="json").values()
                if isinstance(value, (str, list))
            )
        searchable_output = " ".join(output_text.casefold().split())
        missing = [
            term for requirement in task.requirements for term in requirement.required_terms
            if " ".join(term.casefold().split()) not in searchable_output
        ]
        if missing and not (isinstance(output, ReviewOutput) and output.report):
            return fail("Missing required terms: " + ", ".join(dict.fromkeys(missing)), retryable=True)

        if isinstance(output, ReviewOutput) and output.report is not None:
            report = output.report
            writer = context.previous_outputs.get(Stage.WRITING)
            expected = {draft.id for draft in writer.content.drafts} if isinstance(writer, WritingOutput) and writer.content else set()
            if (not expected or len(report.posts) != len(expected) or {post.post_id for post in report.posts} != expected
                    or report.workflow_id != context.run_id or report.attempt != attempt
                    or output.approved != all(post.status == "passed" for post in report.posts)
                    or output.approved != (report.status == "passed")):
                return fail("The review did not cover the current workflow and draft batch.", retryable=True)
            if report.requires_human:
                return record(Attempt(number=attempt, status="failed", detail=output.feedback), "failed", output)
            if not output.approved:
                targets = {Stage(target) for target in report.revision_targets}
                available = set(tasks) | {Stage.RESEARCH}
                if not targets or not targets.issubset(available) or context.revision_budgets.get(Stage.REVIEW, 0) <= 0:
                    detail = "No eligible revision route remains. Inspect the review report."
                    return record(Attempt(number=attempt, status="failed", detail=detail), "blocked", output)
                if Stage.RESEARCH in targets and Stage.RESEARCH not in tasks:
                    added = PlannedTask(stage=Stage.RESEARCH, objective=OBJECTIVES[Stage.RESEARCH])
                    plan = plan.model_copy(update={"tasks": [added, *[
                        item.model_copy(update={"depends_on": [Stage.RESEARCH, *item.depends_on]})
                        if item.stage in {Stage.WRITING, Stage.REVIEW, Stage.SCHEDULING} else item
                        for item in plan.tasks
                    ]]})
                    tasks[Stage.RESEARCH] = TaskProgress(stage=Stage.RESEARCH)
                rerun = set(targets)
                for item in plan.tasks:
                    if rerun.intersection(item.depends_on) and item.stage not in {Stage.REVIEW, Stage.SCHEDULING}:
                        rerun.add(item.stage)
                if any(context.revision_budgets.get(candidate, 0) <= 0 for candidate in rerun):
                    detail = "A required revision exceeded its retry budget."
                    return record(Attempt(number=attempt, status="failed", detail=detail), "blocked", output)
                for candidate in rerun:
                    previous = tasks[candidate]
                    tasks[candidate] = previous.model_copy(update={
                        "status": "pending", "output": None, "detail": "Revision requested by review.",
                    })
                    findings = [issue.feedback for post in report.posts for issue in post.issues
                                if issue.target == candidate.value]
                    feedback[candidate] = " ".join(dict.fromkeys(findings))[:1500] or output.feedback
                result = record(Attempt(number=attempt, status="rework", detail=output.feedback), "pending", output)
                return {**result, "plan": plan}
            return record(Attempt(number=attempt, status="passed", detail=output.feedback), "succeeded", output)

        if isinstance(output, ReviewOutput) and not output.approved:
            writer = tasks.get(Stage.WRITING)
            image_task = tasks.get(Stage.IMAGES)
            can_refresh_images = not image_task or len(image_task.attempts) < self._max_attempts
            if writer and can_refresh_images and len(writer.attempts) < self._max_attempts and attempt < self._max_attempts:
                tasks[Stage.WRITING] = writer.model_copy(update={
                    "status": "pending", "output": None, "detail": "Revision requested by review.",
                })
                if image_task:
                    tasks[Stage.IMAGES] = image_task.model_copy(update={
                        "status": "pending", "output": None, "detail": "Revalidate images against revised drafts.",
                    })
                    feedback[Stage.IMAGES] = output.feedback
                feedback[Stage.WRITING] = output.feedback
                return record(Attempt(number=attempt, status="rework", detail=output.feedback), "pending")
            return record(Attempt(number=attempt, status="failed", detail=output.feedback), "failed", output)

        feedback.pop(stage, None)
        return record(
            Attempt(number=attempt, status="passed", detail="Output passed the configured checks."),
            "succeeded",
            output,
        )
