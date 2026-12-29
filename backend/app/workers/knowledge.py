"""Retention cleanup for expired knowledge and retrieval audit metadata."""
from datetime import UTC, datetime, timedelta
import os

from sqlalchemy import delete

from app.database.research import research_engine
from app.rag.knowledge import access_log, documents
from app.workers.scheduling import celery


@celery.task(name="socialagent.knowledge.expire")
def expire_knowledge():
    url = os.getenv("APP_DATABASE_URL")
    if not url:
        return
    engine = research_engine(url)
    now = datetime.now(UTC)
    days = max(1, min(365, int(os.getenv("RAG_ACCESS_LOG_DAYS", "30"))))
    try:
        with engine.begin() as connection:
            connection.execute(delete(documents).where(documents.c.expires_at <= now))
            connection.execute(delete(access_log).where(access_log.c.accessed_at < now - timedelta(days=days)))
    finally:
        engine.dispose()
