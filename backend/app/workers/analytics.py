"""Periodic provider collection and report generation."""
from datetime import UTC, datetime, timedelta
import os
from uuid import UUID

from sqlalchemy import and_, distinct, select

from app.agents.analytics import generate_report
from app.database.research import research_engine
from app.services.analytics import PERIODS, collect_one, collection, reports
from app.services.publishing import connections, deliveries
from app.workers.scheduling import celery


@celery.task(name="socialagent.analytics.scan")
def scan_analytics():
    if os.getenv("ANALYTICS_COLLECTION_ENABLED") != "1":
        return
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    now = datetime.now(UTC)
    try:
        statement = select(deliveries.c.user_id, deliveries.c.account_id, deliveries.c.post_id).join(
            connections, and_(connections.c.user_id == deliveries.c.user_id,
                              connections.c.account_id == deliveries.c.account_id,
                              connections.c.platform == deliveries.c.platform)
        ).outerjoin(collection, and_(collection.c.user_id == deliveries.c.user_id,
            collection.c.account_id == deliveries.c.account_id, collection.c.post_id == deliveries.c.post_id)
        ).where(deliveries.c.status == "published", deliveries.c.published_at >= now - timedelta(days=90),
                collection.c.next_at.is_(None) | (collection.c.next_at <= now)
        ).order_by(collection.c.next_at.asc().nulls_first(), deliveries.c.published_at).limit(100)
        with engine.connect() as db:
            pending = db.execute(statement).all()
        for user, account_id, post_id in pending:
            collect_analytics.delay(str(user), account_id, post_id)
    finally:
        engine.dispose()


@celery.task(name="socialagent.analytics.collect")
def collect_analytics(user, account_id, post_id):
    if os.getenv("ANALYTICS_COLLECTION_ENABLED") != "1":
        return
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    try:
        collect_one(engine, UUID(user), account_id, post_id, hours=int(os.getenv("ANALYTICS_COLLECTION_HOURS", "24")))
    finally:
        engine.dispose()


@celery.task(name="socialagent.analytics.report")
def summarize_analytics(user, period):
    if period not in PERIODS:
        return
    engine = research_engine(os.environ["APP_DATABASE_URL"])
    try:
        generate_report(engine, UUID(user), period)
    finally:
        engine.dispose()


@celery.task(name="socialagent.analytics.report_all")
def summarize_workspaces():
    if os.getenv("ANALYTICS_COLLECTION_ENABLED") != "1":
        return
    from app.services.analytics import snapshots

    engine = research_engine(os.environ["APP_DATABASE_URL"])
    now = datetime.now(UTC)
    try:
        with engine.connect() as db:
            users = db.scalars(select(distinct(snapshots.c.user_id)).where(
                snapshots.c.collected_at >= now - timedelta(days=30))).all()
            for period, days in PERIODS.items():
                recent = set(db.scalars(select(distinct(reports.c.user_id)).where(
                    reports.c.period == period, reports.c.bucket >= now - timedelta(days=days))).all())
                for user in users:
                    if user not in recent:
                        summarize_analytics.delay(str(user), period)
    finally:
        engine.dispose()
