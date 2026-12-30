"""Durable recurring rules. Workflows and approvals remain in the existing job store."""
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table, UniqueConstraint, Uuid
from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert as upsert

from app.database.workspace import jobs, metadata, users, workspaces
from app.schemas.supervisor import Stage, WorkflowRequest
from app.services.publishing import connections
from app.services.scheduling import local_time, targets

rules = Table(
    "app_automation_rules", metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("config", JSONB, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("archived", Boolean, nullable=False, default=False),
    Column("next_at", DateTime(timezone=True), index=True),
    Column("last_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
occurrences = Table(
    "app_automation_occurrences", metadata,
    Column("id", Uuid, primary_key=True),
    Column("rule_id", ForeignKey(rules.c.id, ondelete="CASCADE"), nullable=False),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("due_at", DateTime(timezone=True), nullable=False),
    Column("config", JSONB, nullable=False),
    Column("status", String(24), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("retry_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("error", String(350)),
    UniqueConstraint("rule_id", "due_at"),
)
events = Table(
    "app_automation_activity", metadata,
    Column("id", Uuid, primary_key=True),
    Column("run_id", ForeignKey(occurrences.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("status", String(24), nullable=False),
    Column("detail", String(350)),
)

PLATFORMS = {"linkedin": "LinkedIn", "facebook": "Facebook", "instagram": "Instagram", "x": "X (Twitter)"}
ClockTime = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Weekday = Annotated[int, Field(ge=0, le=6)]


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=350)
    goal: str = Field(min_length=3, max_length=500)
    platform: Literal["linkedin", "facebook", "instagram", "x"]
    account_id: str = Field(min_length=1, max_length=64)
    content_type: Literal["educational", "professional", "conversational"] = "professional"
    content_format: Literal['post', 'caption'] = 'post'
    count: int = Field(default=1, ge=1, le=3)
    frequency: Literal["daily", "weekly", "monthly", "custom"] = "daily"
    weekdays: list[Weekday] = Field(default_factory=lambda: [0], min_length=1, max_length=7)
    month_day: int = Field(default=1, ge=1, le=31)
    interval_days: int = Field(default=2, ge=1, le=90)
    timezone: str = Field(default="Asia/Karachi", max_length=100)
    start_time: ClockTime = "08:00"
    publish_time: ClockTime | None = None
    mode: Literal["manual", "automatic"] = "manual"
    images: bool = True
    memory: bool = True
    analytics: bool = True
    retries: int = Field(default=2, ge=0, le=4)
    missed: Literal["skip", "catch_up"] = "skip"

    @field_validator("name", "goal", "description")
    @classmethod
    def validate_text(cls, value):
        from app.rag.knowledge import clean

        return clean(value) if value else value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, KeyError):
            raise ValueError("Choose a valid IANA time zone.") from None
        return value

    def brief(self):
        from app.schemas.writer import WritingOptions

        stages = [Stage.RESEARCH, Stage.WRITING, Stage.REVIEW, Stage.SCHEDULING]
        if self.images:
            stages.insert(2, Stage.IMAGES)
        return WorkflowRequest(goal=self.goal, platform=self.platform, stages=stages,
                               writing=WritingOptions(count=self.count, tone=self.content_type, content_type=self.content_format),
                               instructions=[self.description] if self.description else [])


def next_time(config: RuleConfig, after: datetime, anchor: date) -> datetime:
    first = max(anchor, after.astimezone(ZoneInfo(config.timezone)).date())
    for offset in range(370):
        day = first + timedelta(days=offset)
        if config.frequency == "weekly" and day.weekday() not in config.weekdays:
            continue
        if config.frequency == "monthly" and day.day != min(config.month_day, monthrange(day.year, day.month)[1]):
            continue
        if config.frequency == "custom" and (day - anchor).days % config.interval_days:
            continue
        try:
            candidate = local_time(f"{day}T{config.start_time}", config.timezone)
        except ValueError:
            # A skipped or ambiguous clock time is not executed twice.
            continue
        if candidate > after:
            return candidate
    raise ValueError("No valid occurrence within the next year.")


def anchor_for(row, config):
    return row["created_at"].astimezone(ZoneInfo(config.timezone)).date()


def publishing_allowed(state):
    return bool(state.get("automaticPublishing")) and not (state.get("preferences") or {}).get("paused")


def validate_rule(conn, user, config: RuleConfig, *, enabled=False):
    state = conn.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
    try:
        target = targets({"platform": PLATFORMS[config.platform]}, state)[0]
    except (ValueError, KeyError):
        raise ValueError("Enable the platform profile and grant post and scheduling permissions.") from None
    if config.platform == "instagram" and not config.images:
        raise ValueError("Instagram requires an image for this publishing workflow.")
    if target["id"] != config.account_id:
        raise ValueError("Choose the enabled scheduling profile for this platform.")
    if enabled and config.mode == "automatic":
        if not publishing_allowed(state):
            raise ValueError("Explicitly authorize automatic publishing in Settings first.")
        credential = conn.scalar(select(connections.c.account_id).where(connections.c.user_id == user,
            connections.c.account_id == config.account_id, connections.c.platform == PLATFORMS[config.platform]))
        if not credential:
            raise ValueError("Connect the platform account through OAuth first.")
    return state


def add_event(conn, run, status, detail=None):
    conn.execute(insert(events).values(id=uuid4(), run_id=run, at=datetime.now(UTC), status=status, detail=detail))


def register_occurrence(conn, row, now, *, due=None, status="pending", detail=None):
    scheduled = due or now
    identifier = uuid4()
    inserted = conn.scalar(upsert(occurrences).values(
        id=identifier, rule_id=row["id"], user_id=row["user_id"], config=row["config"],
        due_at=scheduled, retry_at=now, status=status, attempts=0, error=detail,
        finished_at=now if status == "cancelled" else None,
    ).on_conflict_do_nothing().returning(occurrences.c.id))
    if inserted:
        add_event(conn, identifier, status, detail)
    return inserted


def materialize(engine, now=None):
    now = now or datetime.now(UTC)
    with engine.begin() as conn:
        due_rules = conn.execute(select(rules).where(rules.c.enabled, ~rules.c.archived, rules.c.next_at <= now)
                      .order_by(rules.c.next_at).limit(100).with_for_update(skip_locked=True)).mappings().all()
        for row in due_rules:
            config = RuleConfig.model_validate(row["config"])
            due = row["next_at"]
            missed = now - due > timedelta(minutes=15)
            register_occurrence(conn, row, now, due=due, status="cancelled" if missed and config.missed == "skip" else "pending",
                                detail="Missed start window." if missed and config.missed == "skip" else None)
            conn.execute(update(rules).where(rules.c.id == row["id"]).values(
                last_at=due, next_at=next_time(config, now, anchor_for(row, config)), updated_at=now))
        pending = conn.scalars(select(occurrences.c.id).join(rules).where(rules.c.enabled, ~rules.c.archived,
            occurrences.c.status.in_(("pending", "running")), occurrences.c.retry_at <= now,
        ).order_by(occurrences.c.retry_at).limit(50)).all()
    return pending


def occurrence_config(conn, user, run):
    payload = conn.scalar(select(occurrences.c.config).where(occurrences.c.user_id == user, occurrences.c.id == run))
    return RuleConfig.model_validate(payload) if payload else None


def update_from_job(conn, run, status, detail=None):
    mapping = {"awaiting_approval":"waiting_for_approval", "succeeded":"completed", "canceled":"cancelled",
               "failed":"failed", "blocked":"failed", "needs_input":"failed", "needs_human_review":"waiting_for_approval"}
    target = mapping.get(status)
    if target and conn.execute(update(occurrences).where(occurrences.c.id == run,
            occurrences.c.status != "cancelled").values(status=target, error=detail if target=="failed" else None,
            finished_at=datetime.now(UTC) if target in {"completed","failed","cancelled"} else None)).rowcount:
        add_event(conn, run, target, detail if status in {"failed", "needs_human_review"} else None)
