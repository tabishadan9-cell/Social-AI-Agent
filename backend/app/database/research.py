"""PostgreSQL persistence for completed and partial research reports."""

from sqlalchemy import Column, DateTime, MetaData, String, Table, Uuid, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from app.agents.specialist import SpecialistUnavailable
from app.core.research_settings import ResearchSettings
from app.schemas.research import ResearchDetails

metadata = MetaData()
reports = Table(
    "research_reports", metadata,
    Column("workflow_id", Uuid, primary_key=True),
    Column("status", String(16), nullable=False),
    Column("report", JSONB, nullable=False),
    Column("saved_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def research_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("Research storage requires a PostgreSQL URL")
    return create_engine(
        url.set(drivername="postgresql+psycopg"), pool_pre_ping=True, pool_timeout=5,
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=5000 -c lock_timeout=3000"},
    )


class PostgresResearchStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def save(self, report: ResearchDetails) -> None:
        statement = insert(reports).values(
            workflow_id=report.id, status=report.status, report=report.model_dump(mode="json"),
        )
        try:
            with self.engine.begin() as connection:
                connection.execute(statement.on_conflict_do_update(
                    index_elements=[reports.c.workflow_id],
                    set_={"status": statement.excluded.status, "report": statement.excluded.report,
                          "saved_at": func.now()},
                ))
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Research database write failed") from error


def initialize_schema() -> None:
    settings = ResearchSettings()
    if not settings.database_url:
        raise SystemExit("Set RESEARCH_DATABASE_URL before initializing research storage.")
    engine = research_engine(settings.database_url.get_secret_value())
    try:
        metadata.create_all(engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    initialize_schema()
