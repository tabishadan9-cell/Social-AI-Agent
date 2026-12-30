"""Account-scoped workflow runs with durable progress and draft synchronization."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from threading import BoundedSemaphore, Event
from time import sleep
from uuid import UUID, uuid4
import re
import shutil

from sqlalchemy import exists, insert, select, update

from app.services.scheduling import local_time, preferences_for, propose, reconcile
from app.services.automation import occurrence_config, occurrences, update_from_job, validate_rule
from app.rag.workflow_memory import record_proposals
from app.agents.supervisor import Supervisor
from app.database.writer import batches, drafts
from app.schemas.writer import WritingBatch
from app.database.workspace import WorkspaceStore, jobs, media, workspaces
from app.schemas.supervisor import ScheduleSlot, Stage, WorkflowRequest, WorkflowResult, WritingOutput

PLATFORMS = {"linkedin": "LinkedIn", "facebook": "Facebook", "instagram": "Instagram", "x": "X (Twitter)"}
ACTIVE = {"queued", "running", "waiting"}


def requires_human(state, automation=None):
    if automation and automation.mode == "manual":
        return True
    preferences = state.get("preferences") or {}
    return next((rule["enabled"] for rule in preferences.get("rules", [])
                 if rule["action"] == "approvals"), automation is None)

class StopWorkflow(Exception):
    pass


class InterruptedWorkflow(Exception):
    pass


class WorkflowJobs:
    def __init__(self, database: WorkspaceStore, factory, media_root: Path, image_root: Path, *, recover_local=True):
        self.database, self.factory, self.media_root, self.image_root = database, factory, media_root, image_root
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="workflow")
        self.capacity = BoundedSemaphore(6)
        self.stopping = Event()
        if recover_local:
            with self.database.engine.begin() as connection:
                connection.execute(update(jobs).where(jobs.c.status.in_(ACTIVE),
                    ~jobs.c.id.in_(select(occurrences.c.id))).values(status="interrupted", updated_at=datetime.now(UTC)))

    def close(self):
        self.stopping.set()
        self.executor.shutdown(wait=True, cancel_futures=False)

    def list(self, user: UUID):
        with self.database.engine.connect() as connection:
            has_draft = exists(select(batches.c.id).where(
                batches.c.id == jobs.c.id, batches.c.workspace == str(user),
                ~exists(select(drafts.c.id).where(drafts.c.workflow_id == batches.c.id,
                                                   drafts.c.workspace == str(user), drafts.c.status == "deleted")),
            )).label("has_saved_draft")
            rows = connection.execute(select(jobs, has_draft).where(jobs.c.user_id == user)
                                      .order_by(jobs.c.created_at.desc()).limit(10)).mappings()
            return [{**row, "has_saved_draft": bool(row["has_saved_draft"] or row["progress"].get("saved_draft_source"))} for row in rows]

    def lookup(self, user: UUID, run: UUID):
        with self.database.engine.connect() as connection:
            row = connection.execute(select(jobs).where(jobs.c.id == run, jobs.c.user_id == user)).mappings().one_or_none()
            return dict(row) if row else None

    def review_saved_draft(self, user: UUID, source: UUID):
        job = self.lookup(user, source)
        if not job:
            raise ValueError("A saved draft workflow was not found.")
        source_id = job["progress"].get("saved_draft_source")
        if source_id:
            job = self.lookup(user, UUID(source_id))
        if not job or not job["result"]:
            raise ValueError("The original saved draft workflow was not found.")
        original = WorkflowResult.model_validate(job["result"])
        stages = {Stage.RESEARCH, Stage.WRITING, Stage.IMAGES, Stage.REVIEW}
        brief = original.plan.brief.model_copy(update={
            "stages": [stage for stage in Stage if stage in stages],
            "requirements": [item for item in original.plan.brief.requirements if item.stage in stages],
        })
        return self.start(user, brief, True, saved_from=original)

    def start(self, user: UUID, brief: WorkflowRequest, automatic: bool, *, saved_from=None):
        if not self.capacity.acquire(blocking=False):
            raise ValueError("Workflow queue is busy. Try again shortly.")
        identifier = uuid4()
        snapshot = None
        try:
            with self.database.engine.begin() as connection:
                workspace = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
                snapshot = workspace.state
                agent_settings = snapshot.get("agentSettings") or {}
                if not agent_settings.get("supervisor", True):
                    raise ValueError("Enable the Supervisor Agent before launching a workflow.")
                if not agent_settings.get("review", True) and Stage.REVIEW in brief.stages:
                    raise ValueError("Enable the Review Agent before requesting a review.")
                if (snapshot["preferences"] or {}).get("paused"):
                    raise ValueError("Resume automation in Settings before launching a workflow.")
                if connection.scalar(select(jobs.c.id).where(jobs.c.user_id == user, jobs.c.status.in_(ACTIVE)).limit(1)):
                    raise ValueError("This workspace already has an active workflow.")
                saved_outputs = None
                if saved_from is not None:
                    if not agent_settings.get("images", True):
                        raise ValueError("Enable the Image Retrieval Agent before using a saved draft.")
                    payload = connection.scalar(select(batches.c.batch).where(
                        batches.c.id == saved_from.id, batches.c.workspace == str(user),
                    ))
                    research = next((task.output for task in saved_from.tasks
                                     if task.stage == Stage.RESEARCH and task.status == "succeeded"), None)
                    if not payload or research is None:
                        raise ValueError("This run needs a saved draft and completed Research.")
                    batch = WritingBatch.model_validate(payload)
                    if batch.plan.platform != "linkedin" or len(batch.drafts) != 1:
                        raise ValueError("Select a run with one saved LinkedIn draft.")
                    draft = batch.drafts[0]
                    self._check_saved_draft(connection, user, snapshot, draft)
                    saved_outputs = {
                        Stage.RESEARCH: research,
                        Stage.WRITING: WritingOutput(title=draft.title, body=draft.publish_text, content=batch),
                    }
                now = datetime.now(UTC)
                connection.execute(insert(jobs).values(
                    id=identifier, user_id=user, status="queued", control="auto" if automatic else "step",
                    brief=brief.model_dump(mode="json"), progress={
                        "stage": None, "tasks": [],
                        **({"saved_draft_source": str(saved_from.id)} if saved_outputs else {}),
                    },
                    created_at=now, updated_at=now,
                ))
            self.executor.submit(self._run, user, identifier, brief, snapshot, saved_outputs=saved_outputs)
        except BaseException:
            self.capacity.release()
            raise
        return self.lookup(user, identifier)

    @staticmethod
    def _check_saved_draft(connection, user, state, draft):
        if connection.scalar(select(drafts.c.id).where(
            drafts.c.workspace == str(user), drafts.c.id == draft.id, drafts.c.status == "deleted",
        )):
            raise ValueError("This draft was deleted.")
        current = next((post for post in state["posts"] if post["id"] == str(draft.id)), None)
        if current and (
            current["status"] != "Draft" or current.get("approval") == "Approved"
            or current.get("title") != draft.title or current.get("body") != draft.publish_text
        ):
            raise ValueError("The saved draft changed or was approved. Its current version was preserved.")

    def resume(self, user: UUID, run: UUID, automatic: bool):
        job = self.lookup(user, run)
        if job and job["status"] == "interrupted" and job["progress"].get("saved_draft_source"):
            raise ValueError("Start Image Retrieval and Review again from the original saved draft.")
        if self.complete_approval(user, run):
            return self.lookup(user, run)
        if not self.capacity.acquire(blocking=False):
            raise ValueError("Workflow queue is busy. Try again shortly.")
        try:
            with self.database.engine.begin() as connection:
                state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user).with_for_update())
                if (state.get("preferences") or {}).get("paused"):
                    raise ValueError("Resume automation before resuming this workflow.")
                if (state.get("agentSettings") or {}).get("supervisor") is False:
                    raise ValueError("Enable the Supervisor Agent first.")
                if connection.scalar(select(jobs.c.id).where(jobs.c.user_id == user, jobs.c.status.in_(ACTIVE)).limit(1)):
                    raise ValueError("This workspace already has an active workflow.")
                brief = connection.execute(update(jobs).where(jobs.c.id == run, jobs.c.user_id == user,
                    jobs.c.status == "interrupted", jobs.c.control != "cancel").values(
                    status="queued", control="auto" if automatic else "step", updated_at=datetime.now(UTC),
                ).returning(jobs.c.brief)).scalar_one_or_none()
                if brief is None:
                    raise ValueError("An interrupted workflow was not found.")
            self.executor.submit(self._run, user, run, WorkflowRequest.model_validate(brief), state, True)
        except BaseException:
            self.capacity.release()
            raise
        return self.lookup(user, run)

    def control(self, user: UUID, run: UUID, action: str):
        with self.database.engine.begin() as connection:
            if action == "cancel":
                changed = connection.execute(update(jobs).where(jobs.c.id == run, jobs.c.user_id == user,
                    jobs.c.status == "awaiting_approval").values(status="canceled", control="cancel",
                    updated_at=datetime.now(UTC))).rowcount
                if changed:
                    update_from_job(connection, run, "canceled")
                    return changed
            return connection.execute(update(jobs).where(
                jobs.c.id == run, jobs.c.user_id == user, jobs.c.status.in_(ACTIVE), jobs.c.control != "cancel",
            ).values(control=action, updated_at=datetime.now(UTC))).rowcount

    def _update(self, run: UUID, **values):
        with self.database.engine.begin() as connection:
            connection.execute(update(jobs).where(jobs.c.id == run).values(updated_at=datetime.now(UTC), **values))

    def _await_step(self, user: UUID, run: UUID, stage: Stage, tasks):
        from time import monotonic

        deadline = monotonic() + 900
        progress = {"stage": stage.value, "tasks": [task.model_dump(mode="json", exclude={"output"}) for task in tasks]}
        source_id = self.lookup(user, run)["progress"].get("saved_draft_source")
        if source_id:
            progress["saved_draft_source"] = source_id
        waiting = False
        while monotonic() < deadline:
            if self.stopping.is_set():
                raise InterruptedWorkflow
            pause = (self.database.snapshot(user)["preferences"] or {}).get("paused")
            with self.database.engine.begin() as connection:
                control = connection.scalar(select(jobs.c.control).where(jobs.c.id == run).with_for_update())
                if control == "cancel":
                    raise StopWorkflow
                if not pause and control in {"auto", "step"}:
                    connection.execute(update(jobs).where(jobs.c.id == run).values(
                        control="pause" if control == "step" else control, status="running", progress=progress,
                        updated_at=datetime.now(UTC),
                    ))
                    return
            if not waiting:
                self._update(run, status="waiting", progress=progress)
                waiting = True
            sleep(.6)
        raise StopWorkflow

    def stream_task_progress(self, run, tasks):
        with self.database.engine.begin() as connection:
            job = connection.execute(select(jobs.c.progress, jobs.c.control).where(jobs.c.id == run)
                                     .with_for_update()).one_or_none()
            if not job or job.control == "cancel":
                return
            progress = {**job.progress, "tasks": [task.model_dump(mode="json", exclude={"output"}) for task in tasks]}
            connection.execute(update(jobs).where(jobs.c.id == run).values(progress=progress,
                                                                          updated_at=datetime.now(UTC)))

    def _run(self, user: UUID, run: UUID, brief, state: dict, resume=False, *, saved_outputs=None):
        try:
            with ExitStack() as stack:
                supervisor: Supervisor = self.factory(user, state, stack)
                if saved_outputs:
                    supervisor = supervisor.with_saved_outputs(saved_outputs)
                result = supervisor.run(brief, run_id=run, resume=resume, human_required=requires_human(state), before_stage=lambda stage, tasks: self._await_step(user, run, stage, tasks),
                    on_progress=lambda tasks: self.stream_task_progress(run, tasks))
            self._finish(user, result, saved_draft=bool(saved_outputs))
        except InterruptedWorkflow:
            self._update(run, status='interrupted')
        except StopWorkflow:
            self._update(run, status="canceled")
        except Exception as error:
            import logging
            logging.getLogger(__name__).warning("Workflow execution failed: %s", type(error).__name__)
            self._update(run, status="error")
        finally:
            self.capacity.release()

    def _finish(self, user: UUID, result, *, saved_draft=False):
        by_stage = {task.stage: task for task in result.tasks}
        writing = by_stage.get(Stage.WRITING)
        batch = getattr(writing.output, "content", None) if writing else None
        reviewed = by_stage.get(Stage.REVIEW)
        report = getattr(reviewed.output, "report", None) if reviewed else None
        scores = {post.post_id: post.total for post in report.posts} if report else {}
        images = by_stage.get(Stage.IMAGES)
        attached = {image.post_id: image for image in images.output.attached} if images and images.output else {}
        with self.database.engine.begin() as connection:
            workspace = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
            job = connection.execute(select(jobs).where(jobs.c.id == result.id).with_for_update()).mappings().one()
            if job["control"] == "cancel":
                connection.execute(update(jobs).where(jobs.c.id == result.id).values(status="canceled", updated_at=datetime.now(UTC)))
                update_from_job(connection, result.id, "canceled")
                return
            state = workspace.state
            automation = occurrence_config(connection, user, result.id)
            awaiting_approval = False
            preview = bool(batch and writing.status == "failed")
            if preview and (not automation or automation.mode != "manual"):
                batch = None
                preview = False
            if batch:
                updated = []
                library = list(state["assets"])
                human_required = requires_human(state, automation)
                human_required = human_required or saved_draft or any(
                    image.license == "unverified" for image in attached.values()
                )
                for draft in batch.drafts:
                    if saved_draft:
                        self._check_saved_draft(connection, user, state, draft)
                    image = attached.get(draft.id)
                    body = image.publish_text if image else draft.publish_text
                    attachments = []
                    if image:
                        asset = self._existing_attachment(user, state, draft, image) if saved_draft else None
                        if asset is None:
                            asset = self._copy_image(user, image, connection)
                            library.insert(0, {**asset, "platform": PLATFORMS[batch.plan.platform], "size": image.file_size})
                        attachments.append(asset)
                    platform = PLATFORMS[batch.plan.platform]
                    passed = bool(reviewed and reviewed.status == "succeeded" and result.status in {"succeeded", "awaiting_approval"})
                    approved = passed and not human_required and not saved_draft
                    updated.append({
                        "id": str(draft.id), "title": draft.title, "body": body, "status": "Draft", "platform": platform,
                        "date": "", "approval": "Approved" if approved else "Pending", "workflowId": str(result.id),
                        "reviewScore": scores.get(draft.id), "reviewPassed": passed, "selectedPlatforms": [platform],
                        "composer": {"html": "", "media": attachments, "activeMedia": attachments[0]["id"] if attachments else "",
                                     "date": "", "time": ""},
                    })
                ids = {post["id"] for post in updated}
                state = {**state, "unread": True, "assets": library[:200], "posts": [*updated, *[post for post in state["posts"] if post["id"] not in ids]]}
                scheduling = by_stage.get(Stage.SCHEDULING)
                scheduling_result = getattr(scheduling, "output", None)
                awaiting_approval = (result.status == "awaiting_approval" or human_required) and bool(updated) and all(post["reviewPassed"] for post in updated)
                if awaiting_approval and scheduling_result:
                    scheduling_result.detail = "Approve the drafts in Content Studio to continue scheduling."
                if not awaiting_approval and all(post["approval"] == "Approved" for post in updated):
                    state = self._schedule_approved(connection, user, state, ids, scheduling_result, automation, job["created_at"])
                if scheduling and scheduling_result:
                    scheduling.detail = scheduling_result.detail
                connection.execute(update(workspaces).where(workspaces.c.user_id == user).values(
                    state=state, version=workspace.version + 1,
                ))
            if not automation or automation.memory:
                record_proposals(connection, result.id, result.model_dump(mode="json"))
            if preview:
                result.status = "needs_human_review"
                result.termination_reason = writing.detail
            status = "awaiting_approval" if awaiting_approval else result.status
            needs_schedule = automation is not None and status == "succeeded" and not any(
                post.get("workflowId") == str(result.id) and post["status"] == "Scheduled" for post in state["posts"])
            update_from_job(connection, result.id, "failed" if needs_schedule else status,
                            "Draft approved but no publishing slot was committed." if needs_schedule else result.termination_reason)
            connection.execute(update(jobs).where(jobs.c.id == result.id).values(
                status="awaiting_approval" if awaiting_approval else result.status, result=result.model_dump(mode="json"),
                progress={"stage": None, "tasks": [task.model_dump(mode="json", exclude={"output"}) for task in result.tasks],
                          "approval_drafts": sorted(ids) if awaiting_approval else [], "approved_drafts": [],
                          **({"saved_draft_source": job["progress"]["saved_draft_source"]}
                             if saved_draft and job["progress"].get("saved_draft_source") else {})},
                updated_at=datetime.now(UTC),
            ))

    def reject_approval(self, user: UUID, run: UUID):
        with self.database.engine.begin() as connection:
            workspace = connection.execute(select(workspaces.c.state).where(
                workspaces.c.user_id == user).with_for_update()).scalar_one()
            job = connection.execute(select(jobs).where(jobs.c.user_id == user, jobs.c.id == run)
                                     .with_for_update()).mappings().one_or_none()
            if not job or job["status"] != "awaiting_approval":
                return False
            result = WorkflowResult.model_validate(job["result"])
            if result.status == "awaiting_approval":
                with ExitStack() as stack:
                    supervisor = self.factory(user, workspace, stack)
                    result = supervisor.run(result.plan.brief, run_id=run, resume=True, decision="rejected")
            connection.execute(update(jobs).where(jobs.c.id == run).values(
                control="cancel", status="canceled", result=result.model_dump(mode="json"), updated_at=datetime.now(UTC)))
            update_from_job(connection, run, "canceled")
            return True

    def complete_approval(self, user: UUID, run: UUID):
        with self.database.engine.begin() as connection:
            workspace = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
            job = connection.execute(select(jobs).where(jobs.c.user_id == user, jobs.c.id == run).with_for_update()).mappings().one_or_none()
            if not job or job["status"] != "awaiting_approval" or job["control"] == "cancel":
                return False
            state = workspace.state
            if (state.get("preferences") or {}).get("paused"):
                return False
            result = WorkflowResult.model_validate(job["result"])
            writing = next((task.output for task in result.tasks if task.stage == Stage.WRITING), None)
            ids = {str(draft.id) for draft in writing.content.drafts} if writing and writing.content else set()
            ready = {post["id"] for post in state["posts"] if post.get("workflowId") == str(run)
                     and post["id"] in ids and post["status"] == "Draft"
                     and post.get("reviewPassed") and post.get("approval") == "Approved"}
            if not ids or ids != ready:
                return False
            if result.status == "awaiting_approval":
                # The workspace lock serializes graph resumption and blocks edits to the approved batch.
                with ExitStack() as stack:
                    supervisor = self.factory(user, state, stack)
                    result = supervisor.run(result.plan.brief, run_id=run, resume=True, decision="approved")
                if result.status == "awaiting_approval":
                    return False
            automation = occurrence_config(connection, user, run)
            scheduling_task = next((task for task in result.tasks if task.stage == Stage.SCHEDULING), None)
            scheduling_result = scheduling_task.output if scheduling_task else None
            if result.status == "succeeded":
                state = self._schedule_approved(connection, user, state, ids, scheduling_result, automation, job["created_at"])
            if scheduling_task and scheduling_result:
                scheduling_task.detail = scheduling_result.detail
            connection.execute(update(workspaces).where(workspaces.c.user_id == user)
                               .values(state={**state, "unread": True}, version=workspace.version + 1))
            connection.execute(update(jobs).where(jobs.c.id == run).values(
                status=result.status, result=result.model_dump(mode="json"),
                progress={**job["progress"], "stage": None,
                          "tasks": [task.model_dump(mode="json", exclude={"output"}) for task in result.tasks]},
                updated_at=datetime.now(UTC)))
            needs_schedule = automation is not None and not any(
                post["id"] in ids and post["status"] == "Scheduled" for post in state["posts"])
            update_from_job(connection, run, "failed" if needs_schedule else result.status,
                            "Draft approved but no publishing slot was committed." if needs_schedule else None)
            return True

    def _schedule_approved(self, connection, user, state, ids, scheduling_result, automation=None, created_at=None):
        if not scheduling_result or (not scheduling_result.suggested_times and not (automation and automation.publish_time)):
            return state
        try:
            planning = state
            preferred = scheduling_result.suggested_times
            if automation:
                validate_rule(connection, user, automation, enabled=True)
                if automation.publish_time:
                    from zoneinfo import ZoneInfo

                    day = created_at.astimezone(ZoneInfo(automation.timezone)).date()
                    preferred_time = local_time(f"{day}T{automation.publish_time}", automation.timezone)
                    if preferred_time <= datetime.now(UTC) and automation.missed == "skip":
                        raise ValueError("The preferred publishing time passed. The approved content remains a draft.")
                    preferences = preferences_for(state)
                    preferences.update(timezone=automation.timezone, times=[automation.publish_time])
                    planning = {**state, "schedulingPreferences":preferences}
                    preferred = [preferred_time]
            plan = propose(planning, sorted(ids), preferred=preferred)
            slots = {slot["post_id"]: slot for slot in plan}
            scheduled_state = {**state, "posts": [
                {**post, "status": "Scheduled", "date": slots[post["id"]]["local_time"],
                 "timezone": slots[post["id"]]["timezone"]} if post["id"] in slots else post
                for post in state["posts"]
            ]}
            with connection.begin_nested():
                self.database._validate_post_changes(state, scheduled_state)
                reconcile(connection, user, state, scheduled_state, method="automatic")
            scheduling_result.suggested_times = [datetime.fromisoformat(slot["scheduled_at"]) for slot in plan]
            scheduling_result.slots = [ScheduleSlot.model_validate({**slot, "status": "scheduled"}) for slot in plan]
            scheduling_result.detail = "Scheduled in the workspace calendar."
            return scheduled_state
        except ValueError as error:
            scheduling_result.detail = str(error)
            return state

    def _existing_attachment(self, user, state, draft, image):
        post = next((item for item in state["posts"] if item["id"] == str(draft.id)), None)
        assets = ((post or {}).get("composer") or {}).get("media", [])
        if len(assets) != 1 or assets[0].get("kind") != "image":
            return None
        if not re.fullmatch(r"[a-f0-9]{64}\.jpg", image.path):
            return None
        try:
            media_id = str(UUID(assets[0]["id"]))
            stored = self.media_root / str(user) / media_id
            source = self.image_root / image.path
            if stored.stat().st_size == source.stat().st_size == image.file_size and stored.read_bytes() == source.read_bytes():
                return assets[0]
        except (ValueError, OSError, KeyError):
            return None
        return None

    def _copy_image(self, user: UUID, attachment, connection):
        if not re.fullmatch(r"[a-f0-9]{64}\.jpg", attachment.path):
            raise ValueError("Invalid image attachment path")
        root = self.image_root.resolve()
        source = (root / attachment.path).resolve()
        if source.parent != root or not source.is_file() or source.stat().st_size != attachment.file_size:
            raise ValueError("Invalid stored image attachment")
        directory = self.media_root / str(user)
        directory.mkdir(parents=True, exist_ok=True)
        media_id = uuid4()
        shutil.copyfile(source, directory / str(media_id))
        name = "Photo (license unverified).jpg" if attachment.license == "unverified" else "Research image.jpg"
        connection.execute(insert(media).values(
            id=media_id, user_id=user, name=name, mime="image/jpeg", size=attachment.file_size,
        ))
        return {"id": str(media_id), "name": name, "kind": "image"}
