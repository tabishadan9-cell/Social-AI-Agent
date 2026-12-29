from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import select, update

from app.api.workspace import require_user, store
from app.database.workspace import WorkspaceStore, workspaces
from app.services.scheduling import entries, preferences_for, propose, reconcile

router = APIRouter(prefix="/api/v1/scheduling", tags=["scheduling"])


class EngagementWindow(BaseModel):
    platform: Literal["LinkedIn", "Facebook", "Instagram", "X (Twitter)"]
    weekday: int = Field(ge=0, le=6)
    time: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    observations: int = Field(ge=1, le=1_000_000)
    mean_engagement: float = Field(ge=0, le=1_000_000_000)


class Preferences(BaseModel):
    engagement: list[EngagementWindow] | None = Field(default=None, max_length=200)
    timezone: str = Field(max_length=100)
    days: list[Annotated[int, Field(ge=0, le=6)]] = Field(min_length=1, max_length=7)
    times: list[Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]] = Field(min_length=1, max_length=12)
    dailyLimit: int = Field(ge=1, le=24)
    weeklyLimit: int = Field(ge=1, le=168)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("Enter an IANA time zone.") from error
        return value


class Batch(BaseModel):
    cadence: Literal['daily', 'weekly', 'monthly'] | None = None
    post_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=64)]] = Field(min_length=1, max_length=100)


@router.get("")
def read(user: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    with db.engine.connect() as connection:
        state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
        schedules = connection.execute(select(entries).where(entries.c.user_id == user)).mappings().all()
        return {"preferences": preferences_for(state), "entries": [dict(row) for row in schedules]}


@router.put("/preferences")
def preferences(body: Preferences, user: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    with db.engine.begin() as connection:
        row = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
        updated = {**(row.state.get("schedulingPreferences") or {}), **body.model_dump(exclude_none=True)}
        state = {**row.state, "schedulingPreferences": updated}
        connection.execute(update(workspaces).where(workspaces.c.user_id == user).values(state=state, version=row.version + 1))
    return preferences_for(state)


@router.post("/plan")
@router.post("/apply")
def schedule(body: Batch, request: Request,
             user: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    apply = request.url.path.endswith("/apply")
    try:
        with db.engine.begin() as connection:
            row = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
            plan = propose(row.state, body.post_ids, body.cadence)
            if apply:
                slots = {item["post_id"]: item for item in plan}
                posts = [{**post, "status": "Scheduled", "date": slots[post["id"]]["local_time"],
                          "timezone": slots[post["id"]]["timezone"]} if post["id"] in slots else post
                         for post in row.state["posts"]]
                state = {**row.state, "posts": posts}
                db._validate_post_changes(row.state, state)
                db.require_completed_checkpoint(connection, user, row.state, state)
                reconcile(connection, user, row.state, state, method="automatic")
                connection.execute(update(workspaces).where(workspaces.c.user_id == user).values(
                    state=state, version=row.version + 1))
                for item in plan:
                    item["status"] = "scheduled"
            return plan
    except (ValueError, KeyError) as error:
        raise HTTPException(409, str(error)) from error
