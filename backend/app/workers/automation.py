"""Celery execution of durable occurrences with a per-workspace PostgreSQL lease."""
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from random import uniform
from uuid import UUID

from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import OperationalError

from app.core.image_settings import ImageSettings
from app.core.writer_settings import PROJECT
from app.database.research import research_engine
from app.database.workspace import WorkspaceStore, jobs, workspaces
from app.services.application import workspace_supervisor
from app.services.automation import (RuleConfig, add_event, materialize, occurrences, rules, update_from_job,
                                     validate_rule)
from app.services.workflow_jobs import ACTIVE, WorkflowJobs, StopWorkflow, requires_human
from app.workers.scheduling import celery


class PausedAutomation(Exception):
    pass


@celery.task(name="socialagent.automation.scan")
def scan_automation():
    url = os.getenv("APP_DATABASE_URL")
    if not url:
        return
    engine = research_engine(url)
    try:
        for identifier in materialize(engine):
            execute_automation.delay(str(identifier))
    finally:
        engine.dispose()


def claim(engine, identifier):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        initial = conn.execute(select(occurrences).where(occurrences.c.id == identifier)).mappings().one_or_none()
        if not initial:
            return None
        user = initial["user_id"]
        workspace = conn.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
        event = conn.execute(select(occurrences).where(occurrences.c.id == identifier).with_for_update()).mappings().one()
        rule = conn.execute(select(rules).where(rules.c.id == event["rule_id"])).mappings().one()
        if event["status"] not in {"pending", "running"} or event["retry_at"] > now or not rule["enabled"] or rule["archived"]:
            return None
        if (workspace.state.get("preferences") or {}).get("paused"):
            return None
        if conn.scalar(select(jobs.c.id).where(jobs.c.user_id == user, jobs.c.id != identifier,
                jobs.c.status.in_([*ACTIVE, "awaiting_approval"])).limit(1)):
            return None
        config = RuleConfig.model_validate(event["config"])
        if event["attempts"] == 0 and config.missed == "skip" and now - event["due_at"] > timedelta(minutes=15):
            update_from_job(conn, identifier, "canceled", "Missed start window.")
            return None
        try:
            if (workspace.state.get("agentSettings") or {}).get("supervisor") is False:
                raise ValueError("The Supervisor Agent is disabled.")
            if (workspace.state.get("agentSettings") or {}).get("review") is False:
                raise ValueError("Enable the Review Agent before running automation.")
            validate_rule(conn, user, config, enabled=True)
        except ValueError as error:
            update_from_job(conn, identifier, "failed", str(error))
            return None
        status = conn.scalar(select(jobs.c.status).where(jobs.c.id == identifier))
        if status in {"succeeded","failed","blocked","canceled","needs_human_review","awaiting_approval"}:
            update_from_job(conn, identifier, status)
            return None
        if event["attempts"] >= config.retries + 1:
            update_from_job(conn, identifier, "failed", "Recovery attempts exhausted.")
            if status:
                conn.execute(update(jobs).where(jobs.c.id == identifier).values(status="failed", updated_at=now))
            return None
        if status is None:
            conn.execute(insert(jobs).values(id=identifier, user_id=user, status="running", control="auto",
                brief=config.brief().model_dump(mode="json"), progress={"stage":None, "tasks":[]},
                created_at=now, updated_at=now))
        else:
            conn.execute(update(jobs).where(jobs.c.id == identifier).values(status="running", updated_at=now))
        attempts = event["attempts"] + 1
        conn.execute(update(occurrences).where(occurrences.c.id == identifier).values(
            attempts=attempts, status="running", started_at=event["started_at"] or now, retry_at=now + timedelta(minutes=2)))
        add_event(conn, identifier, "running", f"Execution attempt {attempts}.")
        return user, workspace.state, config, attempts, status is not None


def execution_gate(engine, user, run, stage, tasks):


    with engine.begin() as conn:
        event = conn.execute(select(occurrences.c.status, jobs.c.control, workspaces.c.state)
            .join(jobs, jobs.c.id == occurrences.c.id).join(workspaces, workspaces.c.user_id == occurrences.c.user_id)
            .where(occurrences.c.id == run, occurrences.c.user_id == user)).one()
        if event.status == "cancelled" or event.control == "cancel":
            raise StopWorkflow()
        if (event.state.get("preferences") or {}).get("paused"):
            raise PausedAutomation()
        conn.execute(update(jobs).where(jobs.c.id == run).values(updated_at=datetime.now(UTC),
            progress={"stage": stage.value, "tasks": [task.model_dump(mode="json", exclude={"output"}) for task in tasks]}))


def execute_occurrence(engine, identifier, factory, media_root, image_root):
    with engine.connect() as lease:
        user = lease.scalar(select(occurrences.c.user_id).where(occurrences.c.id == identifier))
        if not user:
            return
        if not lease.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": "automation:" + str(user)}):
            return
        try:
            claimed = claim(engine, identifier)
            if claimed is None:
                return
            user, state, config, attempts, restart = claimed
            runner = WorkflowJobs(WorkspaceStore(engine), factory, media_root, image_root, recover_local=False)
            try:
                with ExitStack() as resources:
                    supervisor = factory(user, state, resources)
                    resume = restart and supervisor.has_checkpoint(identifier)
                    result = supervisor.run(config.brief(), run_id=identifier, resume=resume,
                        human_required=requires_human(state, config),
                        before_stage=lambda stage, tasks: execution_gate(engine, user, identifier, stage, tasks),
                        on_progress=lambda tasks: runner.stream_task_progress(identifier, tasks))
                runner._finish(user, result)
            except StopWorkflow:
                runner._update(identifier, status="canceled")
                with engine.begin() as conn:
                    update_from_job(conn, identifier, "canceled")
            except (OperationalError, PausedAutomation) as error:
                with engine.begin() as conn:
                    paused = isinstance(error, PausedAutomation)
                    if not paused and attempts > config.retries:
                        update_from_job(conn, identifier, "failed", "Temporary database error exhausted retries.")
                        conn.execute(update(jobs).where(jobs.c.id == identifier).values(status="failed"))
                    else:
                        if paused:
                            conn.execute(update(occurrences).where(occurrences.c.id == identifier)
                                         .values(attempts=attempts-1))
                        retry_at = datetime.now(UTC) + timedelta(seconds=30*2**(attempts-1)+uniform(0,10))
                        conn.execute(update(occurrences).where(occurrences.c.id == identifier,
                            occurrences.c.status != "cancelled").values(status="pending", retry_at=retry_at))
                        conn.execute(update(jobs).where(jobs.c.id == identifier).values(status="interrupted"))
                        add_event(conn, identifier, "pending", "Paused." if paused else "Retry scheduled.")
            except Exception as error:
                with engine.begin() as conn:
                    update_from_job(conn, identifier, "failed", f"Workflow execution failed ({type(error).__name__}).")
                    conn.execute(update(jobs).where(jobs.c.id == identifier).values(status="failed"))
            finally:
                runner.executor.shutdown(wait=True)
        finally:
            lease.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), {"key": "automation:" + str(user)})


@celery.task(name="socialagent.automation.execute", soft_time_limit=1800, time_limit=1860)
def execute_automation(identifier):
    url = os.environ["APP_DATABASE_URL"]
    engine = research_engine(url)
    try:
        execute_occurrence(engine, UUID(identifier),
            lambda user, state, resources: workspace_supervisor(url, user, state, resources),
            Path(os.getenv("APP_MEDIA_ROOT", str(PROJECT / ".cache" / "uploads"))), ImageSettings().storage_path)
    finally:
        engine.dispose()
