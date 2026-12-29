"""PostgreSQL review history and a workspace-scoped published content index."""

import argparse
from pathlib import Path
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Uuid, func, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.agents.specialist import SpecialistUnavailable
from app.core.review_settings import ReviewSettings
from app.database.research import research_engine
from app.database.writer import DIMENSIONS, Embedder, PostgresWriterStore
from app.schemas.review import ReviewReport

metadata = MetaData()
reviews = Table(
    "draft_review_attempts", metadata,
    Column("workspace", String(100), primary_key=True),
    Column("workflow_id", Uuid, primary_key=True),
    Column("attempt", Integer, primary_key=True),
    Column("status", String(16), nullable=False),
    Column("report", JSONB, nullable=False),
    Column("reviewed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
published = Table(
    "review_published_index", metadata,
    Column("workspace", String(100), primary_key=True),
    Column("post_id", Uuid, primary_key=True),
    Column("embedding", VECTOR(DIMENSIONS), nullable=False),
)


class PublishedPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    post_id: UUID
    text: str = Field(min_length=1, max_length=12000)


class PostgresReviewStore:
    def __init__(self, engine: Engine, embedder: Embedder, workspace: str, preferences: list[str] | None = None):
        self.engine, self.embedder, self.workspace = engine, embedder, workspace
        self.writer_store = PostgresWriterStore(engine, embedder, workspace, preferences)

    def preferences(self, query: str) -> list[str]:
        return [note.text for note in self.writer_store.retrieve(query) if note.kind == "preference"]

    def is_duplicate(self, post_id: UUID, publish_text: str) -> bool:
        [embedding] = self.embedder.encode([publish_text])
        distance = published.c.embedding.cosine_distance(embedding)
        statement = select(published.c.post_id).where(
            published.c.workspace == self.workspace, published.c.post_id != post_id, distance <= .10,
        ).limit(1)
        try:
            with self.engine.connect() as connection:
                return connection.scalar(statement) is not None
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Published post index is unavailable") from error

    def index(self, posts: list[PublishedPost]) -> None:
        embeddings = self.embedder.encode([post.text for post in posts])
        with self.engine.begin() as connection:
            for post, embedding in zip(posts, embeddings, strict=True):
                row = insert(published).values(workspace=self.workspace, post_id=post.post_id, embedding=embedding)
                connection.execute(row.on_conflict_do_update(
                    index_elements=[published.c.workspace, published.c.post_id],
                    set_={"embedding": row.excluded.embedding},
                ))

    def save(self, report: ReviewReport) -> None:
        row = insert(reviews).values(
            workspace=self.workspace, workflow_id=report.workflow_id, attempt=report.attempt,
            status=report.status, report=report.model_dump(mode="json"),
        )
        try:
            with self.engine.begin() as connection:
                connection.execute(row.on_conflict_do_update(
                    index_elements=[reviews.c.workspace, reviews.c.workflow_id, reviews.c.attempt],
                    set_={"status": row.excluded.status, "report": row.excluded.report},
                ))
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Unable to save the review report") from error


def main() -> None:
    from app.core.writer_settings import WriterSettings
    from app.rag.writer_embeddings import BgeEmbedder

    parser = argparse.ArgumentParser(description="Initialize review tables and optionally index published posts.")
    parser.add_argument("--published", type=Path, help="JSON array of previously published posts")
    args = parser.parse_args()
    settings = ReviewSettings()
    if not settings.database_url:
        raise SystemExit("Set REVIEW_DATABASE_URL before initializing review storage.")
    engine = research_engine(settings.database_url.get_secret_value())
    try:
        metadata.create_all(engine)
        if args.published:
            posts = TypeAdapter(list[PublishedPost]).validate_json(args.published.read_text(encoding="utf-8"))
            PostgresReviewStore(engine, BgeEmbedder(WriterSettings().embedding_path), settings.workspace).index(posts)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
