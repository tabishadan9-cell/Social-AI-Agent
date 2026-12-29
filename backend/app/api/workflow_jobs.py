import asyncio
import json
from contextlib import ExitStack
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from typing import Literal

from sqlalchemy import select

from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from app.api.workspace import COOKIE, require_user
from app.database.workspace import workspaces
from app.services.publishing import deliveries
from app.schemas.supervisor import WorkflowRequest

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brief: WorkflowRequest
    automatic: bool = True


@router.get("")
def recent(request: Request, user: UUID = Depends(require_user)):
    return request.app.state.workflows.list(user)


@router.post("", status_code=202)
def start(body: Start, request: Request, user: UUID = Depends(require_user)):
    try:
        return request.app.state.workflows.start(user, body.brief, body.automatic)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/{run_id}")
def progress(run_id: UUID, request: Request, user: UUID = Depends(require_user)):
    run = request.app.state.workflows.lookup(user, run_id)
    if not run:
        raise HTTPException(404, "Workflow not found.")
    database = request.app.state.workspace
    with database.engine.connect() as connection:
        state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
        post_ids = [post["id"] for post in state["posts"] if post.get("workflowId") == str(run_id)]
        events = connection.execute(select(deliveries).where(
            deliveries.c.user_id == user, deliveries.c.post_id.in_(post_ids)
        )).mappings().all() if post_ids else []
    return {**run, "publishing": [dict(event) for event in events]}


@router.post("/{run_id}/control/{action}")
def control(run_id: UUID, action: Literal["auto", "step", "pause", "cancel"], request: Request,
            user: UUID = Depends(require_user)):
    if not request.app.state.workflows.control(user, run_id, action):
        raise HTTPException(409, "Workflow is no longer active or is unavailable.")
    return {"ok": True}


@router.post("/{run_id}/review-saved-draft", status_code=202)
def review_saved_draft(run_id: UUID, request: Request, user: UUID = Depends(require_user)):
    try:
        return request.app.state.workflows.review_saved_draft(user, run_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/{run_id}/resume", status_code=202)
def resume(run_id: UUID, request: Request, automatic: bool = True, user: UUID = Depends(require_user)):
    try:
        return request.app.state.workflows.resume(user, run_id, automatic)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/{run_id}/reject")
def reject(run_id: UUID, request: Request, user: UUID = Depends(require_user)):
    if not request.app.state.workflows.reject_approval(user, run_id):
        raise HTTPException(409, "No pending approval was found.")
    return {"status": "canceled"}


@router.get("/{run_id}/events")
async def workflow_events(run_id: UUID, request: Request, user: UUID = Depends(require_user)):
    workflows = request.app.state.workflows
    if not await run_in_threadpool(workflows.lookup, user, run_id):
        raise HTTPException(404, "Workflow not found.")
    db = request.app.state.workspace
    session = request.cookies.get(COOKIE)

    async def stream():
        last = None
        while not await request.is_disconnected():
            account = await run_in_threadpool(db.current, session)
            if not account or account["id"] != str(user):
                return
            run = await run_in_threadpool(workflows.lookup, user, run_id)
            if not run:
                return
            progress = run["progress"]
            data = {"id": str(run_id), "status": run["status"], "stage": progress.get("stage"),
                    "tasks": [{"stage": task["stage"], "status": task["status"],
                               "attempts": len(task.get("attempts", []))}
                              for task in progress.get("tasks", [])]}
            encoded = json.dumps(data)
            if encoded != last:
                yield f"event: progress\ndata: {encoded}\n\n"
                last = encoded
            if run["status"] not in {"queued", "running", "waiting"}:
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
