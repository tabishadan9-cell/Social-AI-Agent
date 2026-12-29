"""Reviewable memory proposals derived from durable workflow records."""
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKey, JSON, String, Table, select
from sqlalchemy.dialects.postgresql import insert

from app.database.workspace import jobs, metadata

proposals = Table(
    "app_workflow_memory_proposals", metadata,
    Column("workflow_id", ForeignKey(jobs.c.id, ondelete="CASCADE"), primary_key=True),
    Column("key", String(32), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def extract_candidates(result):
    """Extract bounded outcomes, never draft claims or private workflow prompts."""
    items = []
    for task in result.get("tasks", []):
        stage = task["stage"]
        if stage == "review" and task["status"] == "succeeded":
            report = (task.get("output") or {}).get("report") or {}
            scores = [row["total"] for row in report.get("posts", [])
                      if type(row.get("total")) is int and 0 <= row["total"] <= 100]
            if scores:
                items.append(("review", {"title": "Previous automated review",
                    "text": f"A previous workflow passed automated review for {len(scores)} drafts. "
                            f"Recorded quality scores ranged from {min(scores)} to {max(scores)}.",
                    "category": "workflow", "importance": 3}))
        if stage == "analytics" and task["status"] == "succeeded":
            report = (task.get("output") or {}).get("report") or {}
            windows = [window for window in report.get("publishing_windows", [])
                       if type(window.get("observations")) is int and window["observations"] >= 3]
            if windows:
                items.append(("analytics", {"title": "Analytics publishing evidence",
                    "text": f"A previous analytics run found {len(windows)} publishing windows with at least "
                            "three observations. Consult current analytics before applying historical findings.",
                    "category": "performance", "importance": 4}))
        if task["status"] in {"failed", "blocked"} and stage in {"research","writing","images","review","scheduling","analytics"}:
            items.append((stage, {"title": f"Previous {stage} workflow issue",
                "text": f"The {stage} stage ended as {task['status']} in a previous workflow. "
                        "Check current inputs and service availability before applying results from that run.",
                "category": "workflow", "importance": 2}))
    return items


def record_proposals(connection, workflow_id: UUID, result):
    items = extract_candidates(result)
    if items:
        connection.execute(insert(proposals).values([
            {"workflow_id": workflow_id, "key": key, "payload": item, "status": "pending",
             "created_at": datetime.now(UTC)} for key, item in items
        ]).on_conflict_do_nothing())


def backfill_recent(connection, *, limit=100):
    rows = connection.execute(select(jobs.c.id, jobs.c.result).where(jobs.c.result.is_not(None))
                              .order_by(jobs.c.updated_at.desc()).limit(limit)).all()
    for run_id, result in rows:
        if isinstance(result, dict):
            record_proposals(connection, run_id, result)
