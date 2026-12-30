"""Authenticated recurring automation controls and live status."""
import asyncio
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, insert, literal, select, update
from sqlalchemy.dialects.postgresql import insert as upsert
from starlette.concurrency import run_in_threadpool

from app.api.workspace import COOKIE, require_user, store
from app.database.workspace import WorkspaceStore, history_removals, jobs, workspaces
from app.services.publishing import deliveries
from app.services.automation import (RuleConfig, add_event, anchor_for, events, next_time, occurrences,
                                     register_occurrence, rules, validate_rule)

router = APIRouter(prefix="/api/v1/automation", tags=["automation"])


def visible_run():
    return ~select(history_removals.c.item_id).where(
        history_removals.c.user_id == occurrences.c.user_id,
        history_removals.c.kind == "run",
        history_removals.c.item_id == cast(occurrences.c.id, String),
    ).exists()


class HistoryRemoval(BaseModel):
    kind: Literal["all", "run", "delivery"]
    run_id: UUID | None = None
    post_id: str | None = Field(default=None, min_length=1, max_length=100)
    account_id: str | None = Field(default=None, min_length=1, max_length=100)


@router.post("/history/removals")
def remove_history(body: HistoryRemoval, user: UUID = Depends(require_user),
                   database: WorkspaceStore = Depends(store)):
    """Remove finished entries from History while retaining approval and delivery records."""
    if body.kind == "run" and not body.run_id:
        raise HTTPException(422, "Select a run.")
    if body.kind == "delivery" and not (body.post_id and body.account_id):
        raise HTTPException(422, "Select a publishing entry.")
    selections = []
    if body.kind in {"all", "run"}:
        runs = select(occurrences.c.user_id, literal("run"), cast(occurrences.c.id, String), literal("")).where(
            occurrences.c.user_id == user, occurrences.c.status.in_(("completed", "cancelled", "failed")),
        )
        if body.kind == "run":
            runs = runs.where(occurrences.c.id == body.run_id)
        selections.append(runs)
    if body.kind in {"all", "delivery"}:
        results = select(deliveries.c.user_id, literal("delivery"), deliveries.c.post_id, deliveries.c.account_id).where(
            deliveries.c.user_id == user, deliveries.c.status.in_(("published", "failed")),
        )
        if body.kind == "delivery":
            results = results.where(deliveries.c.post_id == body.post_id, deliveries.c.account_id == body.account_id)
        selections.append(results)
    with database.engine.begin() as conn:
        conn.execute(select(workspaces.c.user_id).where(workspaces.c.user_id == user).with_for_update())
        count = 0
        for selection in selections:
            statement = upsert(history_removals).from_select(
                ["user_id", "kind", "item_id", "account_id"], selection,
            ).on_conflict_do_nothing().returning(history_removals.c.item_id)
            count += len(conn.scalars(statement).all())
        if not count and body.kind != "all":
            raise HTTPException(409, "This entry is unavailable or still in progress.")
    return {"removed": count}


def snapshot(database, user):
    with database.engine.connect() as conn:
        configs = [dict(row) for row in conn.execute(select(rules).where(rules.c.user_id == user, ~rules.c.archived)
                    .order_by(rules.c.created_at.desc())).mappings()]
        executions = [dict(row) for row in conn.execute(select(
            occurrences.c.id, occurrences.c.rule_id, occurrences.c.due_at, occurrences.c.status,
            occurrences.c.started_at, occurrences.c.finished_at, occurrences.c.attempts, occurrences.c.error,
            jobs.c.progress, jobs.c.status.label("workflow_status"),
        ).outerjoin(jobs, jobs.c.id == occurrences.c.id).where(occurrences.c.user_id == user, visible_run())
          .order_by(occurrences.c.due_at.desc()).limit(40)).mappings()]
        state = conn.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
    return {"rules": configs, "runs": executions, "publishing_enabled": bool(state.get("automaticPublishing")),
            "defaults": state.get("automationDefaults") or {"mode":"manual","timezone":"Asia/Karachi","retries":2}, "profiles": [{"id": profile["id"], "platform": profile["platform"], "name": profile["displayName"]}
                         for profile in state["accounts"] if profile["enabled"]]}


def owned_rule(conn, user, rule_id, *, lock=False):
    query = select(rules).where(rules.c.user_id == user, rules.c.id == rule_id, ~rules.c.archived)
    row = conn.execute(query.with_for_update() if lock else query).mappings().one_or_none()
    if not row:
        raise HTTPException(404, "Automation rule not found.")
    return row


def require_valid(conn, user, config, *, enabled=False):
    try:
        validate_rule(conn, user, config, enabled=enabled)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("")
def overview(user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    return snapshot(database, user)


@router.post("/rules", status_code=201)
def create(config: RuleConfig, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    now = datetime.now(UTC)
    identifier = uuid4()
    with database.engine.begin() as conn:
        require_valid(conn, user, config)
        conn.execute(insert(rules).values(id=identifier, user_id=user, config=config.model_dump(mode="json"),
            enabled=False, archived=False, created_at=now, updated_at=now))
    return {"id":identifier, "enabled":False}


@router.get("/rules/{rule_id}")
def read_rule(rule_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.connect() as conn:
        return dict(owned_rule(conn, user, rule_id))


@router.put("/rules/{rule_id}")
def revise(rule_id: UUID, config: RuleConfig, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    now = datetime.now(UTC)
    with database.engine.begin() as conn:
        row = owned_rule(conn, user, rule_id, lock=True)
        require_valid(conn, user, config, enabled=row["enabled"])
        next_at = next_time(config, now, anchor_for(row, config)) if row["enabled"] else None
        conn.execute(update(rules).where(rules.c.id == rule_id).values(config=config.model_dump(mode="json"),
                    next_at=next_at, updated_at=now))
    return {"id":rule_id, "next_at":next_at}


@router.delete("/rules/{rule_id}")
def archive(rule_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.begin() as conn:
        owned_rule(conn, user, rule_id, lock=True)
        conn.execute(update(rules).where(rules.c.id == rule_id).values(archived=True, enabled=False,
                     updated_at=datetime.now(UTC), next_at=None))
        discarded = conn.scalars(update(occurrences).where(occurrences.c.rule_id == rule_id,
            occurrences.c.status=="pending").values(status="cancelled", finished_at=datetime.now(UTC))
            .returning(occurrences.c.id)).all()
        for occurrence in discarded:
            add_event(conn, occurrence, "cancelled", "Rule archived.")
    return {"archived":True}


@router.post("/rules/{rule_id}/{action}")
def control_rule(rule_id: UUID, action: Literal["activate","pause","resume","trigger"], user: UUID = Depends(require_user),
                 database: WorkspaceStore = Depends(store)):
    now = datetime.now(UTC)
    with database.engine.begin() as conn:
        row = owned_rule(conn, user, rule_id, lock=True)
        config = RuleConfig.model_validate(row["config"])
        if action != "pause":
            require_valid(conn, user, config, enabled=True)
        if action == "trigger":
            if not row["enabled"]:
                raise HTTPException(409, "Activate this rule before running it.")
            pending = conn.scalar(select(occurrences.c.id).where(occurrences.c.rule_id == rule_id,
                occurrences.c.status.in_(("pending","running","waiting_for_approval"))).limit(1))
            if pending:
                raise HTTPException(409, "This rule already has an outstanding run.")
            return {"id":register_occurrence(conn, row, now), "status":"pending"}
        enabled = action != "pause"
        upcoming = next_time(config, now, anchor_for(row, config)) if enabled else None
        conn.execute(update(rules).where(rules.c.id == rule_id)
                     .values(enabled=enabled, next_at=upcoming, updated_at=now))
    return {"enabled":enabled, "next_at":upcoming}


@router.get("/runs/{run_id}")
def details(run_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.connect() as conn:
        row = conn.execute(select(occurrences).where(occurrences.c.id == run_id,
                            occurrences.c.user_id == user, visible_run())).mappings().one_or_none()
        if row is None:
            raise HTTPException(404, "Automation run not found.")
        logs = [dict(item) for item in conn.execute(select(events).where(events.c.run_id == run_id)
                .order_by(events.c.at.desc()).limit(100)).mappings()]
        workflow = conn.execute(select(jobs.c.progress, jobs.c.result).where(jobs.c.id == run_id)).mappings().one_or_none()
    return {"run":dict(row), "events":logs, "workflow":dict(workflow) if workflow else None}


class RunAction(BaseModel):
    feedback: str = Field(default="", max_length=350)


@router.post("/runs/{run_id}/{action}")
def control_run(run_id: UUID, action: Literal["cancel","reject","retry","revise"], body: RunAction, request: Request,
                user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    if action == "reject":
        with database.engine.connect() as conn:
            owned = conn.scalar(select(occurrences.c.id).where(
                occurrences.c.id == run_id, occurrences.c.user_id == user,
                occurrences.c.status == "waiting_for_approval"))
        if owned and request.app.state.workflows.reject_approval(user, run_id):
            return {"status":"cancelled"}
    now = datetime.now(UTC)
    with database.engine.begin() as conn:
        conn.execute(select(workspaces.c.user_id).where(workspaces.c.user_id == user).with_for_update())
        row = conn.execute(select(occurrences).where(occurrences.c.id == run_id,
                              occurrences.c.user_id == user)).mappings().one_or_none()
        if not row:
            raise HTTPException(404, "Automation run not found.")
        rule = owned_rule(conn, user, row["rule_id"], lock=True)
        if action == "retry":
            config = RuleConfig.model_validate(row["config"])
            outcome = conn.scalar(select(jobs.c.result).where(jobs.c.id == run_id))
            if (row["status"] != "failed" or row["attempts"] > config.retries or not rule["enabled"]
                    or outcome is not None):
                raise HTTPException(409, "This run is no longer eligible for retry.")
            conn.execute(update(occurrences).where(occurrences.c.id == run_id)
                         .values(status="pending", retry_at=now, finished_at=None, error=None))
            conn.execute(update(jobs).where(jobs.c.id == run_id).values(status="interrupted", control="auto"))
            add_event(conn, run_id, "pending", "Retry requested.")
            return {"status":"pending"}
        if row["status"] not in {"pending","running","waiting_for_approval"}:
            raise HTTPException(409, "This run has already ended.")
        if action == "revise" and (row["status"] != "waiting_for_approval" or not body.feedback.strip() or not rule["enabled"]):
            raise HTTPException(409, "An active rule, reviewed draft, and revision instructions are required.")
        conn.execute(update(jobs).where(jobs.c.id == run_id).values(control="cancel", status="canceled", updated_at=now))
        conn.execute(update(occurrences).where(occurrences.c.id == run_id).values(status="cancelled", finished_at=now))
        add_event(conn, run_id, "cancelled", "Draft rejected." if action == "reject" else "Run stopped.")
        if action == "revise":
            from app.rag.knowledge import clean

            try:
                feedback = clean(body.feedback.strip())
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            config = dict(row["config"])
            config["description"] = feedback
            config["mode"] = "manual"
            return {"status":"pending", "id":register_occurrence(conn, {**rule, "config":config}, now)}
    return {"status":"cancelled"}


class PublishingControl(BaseModel):
    enabled: bool


@router.put("/publishing")
def publishing(body: PublishingControl, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.begin() as conn:
        row = conn.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
        conn.execute(update(workspaces).where(workspaces.c.user_id == user)
                     .values(state={**row.state, "automaticPublishing":body.enabled}, version=row.version+1))
    return {"publishing_enabled":body.enabled}


class AutomationDefaults(BaseModel):
    mode: Literal["manual","automatic"] = "manual"
    timezone: str = Field(max_length=100, default="Asia/Karachi")
    retries: int = Field(ge=0, le=4, default=2)


@router.put("/defaults")
def save_defaults(body: AutomationDefaults, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    try:
        ZoneInfo(body.timezone)
    except (ValueError, KeyError):
        raise HTTPException(422, "Choose a valid IANA time zone.") from None
    with database.engine.begin() as conn:
        row = conn.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
        conn.execute(update(workspaces).where(workspaces.c.user_id == user).values(
            state={**row.state, "automationDefaults":body.model_dump()}, version=row.version+1))
    return body


@router.websocket("/live")
async def live(socket: WebSocket):
    database = getattr(socket.app.state, "workspace", None)
    scheme = "https" if socket.url.scheme == "wss" else "http"
    origin = socket.headers.get("origin")
    if not database or origin != f"{scheme}://{socket.headers.get('host')}":
        await socket.close(code=1008)
        return
    token = socket.cookies.get(COOKIE)
    account = await run_in_threadpool(database.current, token)
    if not account:
        await socket.close(code=1008)
        return
    await socket.accept()
    previous = None
    try:
        while True:
            if not await run_in_threadpool(database.current, token):
                await socket.close(code=1008)
                return
            current = await run_in_threadpool(snapshot, database, UUID(account["id"]))
            if current != previous:
                await socket.send_json(jsonable_encoder(current))
                previous = current
            try:
                message = await asyncio.wait_for(socket.receive(), timeout=3)
                if message["type"] == "websocket.disconnect":
                    break
                await asyncio.sleep(1)
            except TimeoutError:
                continue
    except WebSocketDisconnect:
        return
