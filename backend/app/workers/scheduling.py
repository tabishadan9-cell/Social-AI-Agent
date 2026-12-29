"""Celery entry point for durable due-job dispatch."""
import logging
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

from celery import Celery
from sqlalchemy import and_, insert, select, update

from app.core.writer_settings import PROJECT
from app.services.publishing import deliver, deliveries, connections
from app.database.research import research_engine
from app.database.workspace import workspaces
from app.services.scheduling import activity, approved, entries, local_time, targets

celery = Celery("socialagent-scheduling", include=["app.workers.analytics", "app.workers.knowledge", "app.workers.automation"], broker=os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0"))
celery.conf.update(
    task_routes={"socialagent.automation.execute": {"queue": "automation"}},
    task_ignore_result=True, task_acks_late=True, task_reject_on_worker_lost=True,
    beat_schedule={
        "scan-automation": {"task": "socialagent.automation.scan", "schedule": 30.0},
        "scan-due-posts": {"task": "socialagent.scheduling.scan", "schedule": 30.0},
        "expire-knowledge": {"task": "socialagent.knowledge.expire", "schedule": 86400.0},
        "scan-analytics": {"task": "socialagent.analytics.scan", "schedule": 900.0},
        "analytics-reports": {"task": "socialagent.analytics.report_all", "schedule": 3600.0},
    },
)


LOCAL_PUBLISHER = os.getenv("SOCIALAGENT_LOCAL_PUBLISHER") == "1"
if LOCAL_PUBLISHER:
    # The local preview has its own queue and only needs the due-post scan.
    celery.conf.task_default_queue = "local-publishing"
    celery.conf.beat_schedule = {"scan-due-posts": celery.conf.beat_schedule["scan-due-posts"]}


@celery.task(name="socialagent.scheduling.scan")
def scan_due():
    dispatch_due(local_only=LOCAL_PUBLISHER, inline=False)


def local_linkedin(query):
    return query.join(workspaces, workspaces.c.user_id == entries.c.user_id).where(
        entries.c.platform == "LinkedIn",
        workspaces.c.state["automaticPublishing"].as_boolean().is_(True),
        workspaces.c.state["preferences"]["paused"].as_boolean().is_not(True),
    )


def dispatch_due(*, local_only: bool, inline: bool):
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    try:
        def dispatch(task, query):
            if local_only:
                query = local_linkedin(query)
            with engine.connect() as connection:
                rows = connection.execute(query.order_by(entries.c.due_at).limit(100)).mappings().all()
            for row in rows:
                args = (str(row["user_id"]), row["post_id"], row["account_id"], row["due_at"].isoformat())
                if inline:
                    task.run(*args)
                else:
                    task.delay(*args)

        dispatch(prepare_due, select(entries).where(
            entries.c.status == "scheduled", entries.c.due_at <= datetime.now(UTC)
        ))
        if os.getenv("PUBLISHING_ENABLED") != "1":
            return
        ready = select(entries).outerjoin(connections, and_(
            connections.c.user_id == entries.c.user_id, connections.c.account_id == entries.c.account_id,
            connections.c.platform == entries.c.platform,
        )).outerjoin(deliveries, and_(
            deliveries.c.user_id == entries.c.user_id, deliveries.c.post_id == entries.c.post_id,
            deliveries.c.account_id == entries.c.account_id,
        )).where(
            entries.c.due_at <= datetime.now(UTC),
            ((entries.c.status == "awaiting_publisher") & connections.c.account_id.is_not(None)) |
            ((entries.c.status == "publishing") & (deliveries.c.updated_at < datetime.now(UTC) - timedelta(minutes=20))),
            (deliveries.c.retry_at.is_(None) | (deliveries.c.retry_at <= datetime.now(UTC))),
        )
        dispatch(publish_due, ready)
    finally:
        engine.dispose()


@contextmanager
def local_publisher():
    """Run the same due-post tasks as Celery, tied to the local API lifetime."""
    stop = Event()
    logger = logging.getLogger(__name__)

    def poll():
        while not stop.is_set():
            try:
                dispatch_due(local_only=True, inline=True)
            except Exception as error:
                logger.error("LinkedIn publishing scan failed (%s)", type(error).__name__)
            stop.wait(5)

    worker = Thread(target=poll, name="linkedin-publisher", daemon=True)
    worker.start()
    logger.info("Local LinkedIn publisher started")
    try:
        yield
    finally:
        stop.set()
        worker.join()


@celery.task(name="socialagent.scheduling.prepare")
def prepare_due(user_id, post_id, account_id, scheduled_at):
    from uuid import UUID

    user = UUID(user_id)
    now = datetime.now(UTC)
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user).with_for_update())
            if not state or (state.get("preferences") or {}).get("paused"):
                return
            identity = and_(entries.c.user_id == user, entries.c.post_id == post_id,
                            entries.c.account_id == account_id, entries.c.due_at == datetime.fromisoformat(scheduled_at),
                            entries.c.status == "scheduled", entries.c.due_at <= now)
            entry = connection.execute(select(entries).where(identity).with_for_update()).mappings().one_or_none()
            if entry is None:
                return
            post = next((post for post in state["posts"] if post["id"] == post_id), None)
            valid = False
            if post and post["status"] == "Scheduled" and approved(post):
                try:
                    valid = (local_time(post["date"], post.get("timezone") or entry["timezone"]) == entry["due_at"]
                             and any(account["id"] == account_id for account in targets(post, state)))
                except (ValueError, KeyError):
                    pass
            status = "awaiting_publisher" if valid else "blocked"
            connection.execute(update(entries).where(identity).values(status=status))
            connection.execute(insert(activity).values(user_id=user, created_at=now, event=status,
                details={"post_id": post_id, "account_id": account_id, "due_at": scheduled_at}))
    finally:
        engine.dispose()


@celery.task(name="socialagent.publishing.deliver")
def publish_due(user_id, post_id, account_id, scheduled_at):
    from uuid import UUID

    if os.getenv("PUBLISHING_ENABLED") != "1":
        return
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    try:
        deliver(engine, UUID(user_id), post_id, account_id, datetime.fromisoformat(scheduled_at),
                os.getenv("APP_MEDIA_ROOT", str(PROJECT / ".cache" / "uploads")))
    finally:
        engine.dispose()
