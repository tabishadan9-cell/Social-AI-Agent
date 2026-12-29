"""Workspace-scoped RAG and atomic draft upserts in PostgreSQL."""

import argparse
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from pgvector.sqlalchemy import VECTOR
from pydantic import TypeAdapter
from sqlalchemy import (
    Column, MetaData, String, Table, Text, Uuid, UniqueConstraint, bindparam,
    delete, select, text,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.agents.specialist import SpecialistUnavailable
from app.agents.writer import DuplicateDraft, ReferenceNote, semantic_text, similarity
from app.schemas.writer import WritingBatch

DIMENSIONS = 384
DUPLICATE_DISTANCE = 0.10
metadata = MetaData()
notes = Table(
    "writer_notes", metadata,
    Column("workspace", String(100), primary_key=True),
    Column("fingerprint", String(64), primary_key=True),
    Column("kind", String(16), nullable=False),
    Column("text", Text, nullable=False),
    Column("embedding", VECTOR(DIMENSIONS), nullable=False),
)
batches = Table(
    "writer_batches", metadata,
    Column("id", Uuid, primary_key=True),
    Column("workspace", String(100), nullable=False, index=True),
    Column("batch", JSONB, nullable=False),
)
drafts = Table(
    "writer_drafts", metadata,
    Column("id", Uuid, primary_key=True),
    Column("workflow_id", Uuid, nullable=False, index=True),
    Column("workspace", String(100), nullable=False, index=True),
    Column("status", String(16), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("embedding", VECTOR(DIMENSIONS), nullable=False),
    UniqueConstraint("workspace", "id"),
)


class Embedder(Protocol):
    def encode(self, texts: Sequence[str], *, query: bool = False) -> list[list[float]]: ...


class PostgresWriterStore:
    def __init__(self, engine: Engine, embedder: Embedder, workspace: str, preferences: list[str] | None = None):
        self.engine = engine
        self.embedder = embedder
        self.workspace = workspace
        self.preferences = preferences or []

    def retrieve(self, query: str) -> list[ReferenceNote]:
        [vector] = self.embedder.encode([query], query=True)
        references = [ReferenceNote(kind="preference", text=note) for note in self.preferences]
        try:
            with self.engine.connect() as connection:
                for kind, limit in (("preference", 5), ("knowledge", 6)):
                    distance = notes.c.embedding.cosine_distance(vector)
                    statement = select(notes.c.text).where(
                        notes.c.workspace == self.workspace, notes.c.kind == kind,
                    ).order_by(distance).limit(limit)
                    if kind == "knowledge":
                        statement = statement.where(distance <= .50)
                    references.extend(ReferenceNote(kind=kind, text=item) for item in connection.scalars(statement))
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Writer preference storage is unavailable") from error
        return references

    def previous(self, workflow_id) -> WritingBatch | None:
        try:
            with self.engine.connect() as connection:
                batch = connection.scalar(select(batches.c.batch).where(
                    batches.c.id == workflow_id, batches.c.workspace == self.workspace,
                ))
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Writer draft storage is unavailable") from error
        return WritingBatch.model_validate(batch) if batch is not None else None

    def replace_notes(self, entries: list[ReferenceNote]) -> None:
        vectors = self.embedder.encode([entry.text for entry in entries])
        rows = [{
            "workspace": self.workspace, "kind": entry.kind, "text": entry.text,
            "embedding": vector, "fingerprint": sha256(f"{entry.kind}:{entry.text}".encode()).hexdigest(),
        } for entry, vector in zip(entries, vectors, strict=True)]
        if any(entry.kind not in {"preference", "knowledge"} for entry in entries):
            raise ValueError("Writer notes must be preferences or knowledge")
        with self.engine.begin() as connection:
            connection.execute(delete(notes).where(notes.c.workspace == self.workspace))
            if rows:
                connection.execute(insert(notes).on_conflict_do_nothing(), rows)

    def save(self, batch: WritingBatch) -> None:
        vectors = self.embedder.encode([semantic_text(draft) for draft in batch.drafts])
        rows = list(zip(batch.drafts, vectors, strict=True))
        for index, (draft, vector) in enumerate(rows):
            for earlier, earlier_vector in rows[:index]:
                threshold = .97 if draft.topic_number == earlier.topic_number else .90
                if similarity(vector, earlier_vector) >= threshold:
                    raise DuplicateDraft("Two proposed drafts are too similar. Change the framing and wording.")
        try:
            with self.engine.begin() as connection:
                # Serialize similarity checks and replacement per workspace.
                connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                                   {"workspace": self.workspace})
                distance = drafts.c.embedding.cosine_distance(bindparam("candidate", type_=VECTOR(DIMENSIONS)))
                query = select(drafts.c.id).where(
                    drafts.c.workspace == self.workspace, drafts.c.workflow_id != batch.workflow_id,
                    drafts.c.status == "draft",
                    distance <= DUPLICATE_DISTANCE,
                ).limit(1)
                for _, vector in rows:
                    if connection.scalar(query, {"candidate": vector}) is not None:
                        raise DuplicateDraft("A draft closely matches earlier content. Use a different angle.")
                payload = insert(batches).values(
                    id=batch.workflow_id, workspace=self.workspace, batch=batch.model_dump(mode="json"),
                )
                connection.execute(payload.on_conflict_do_update(
                    index_elements=[batches.c.id], set_={"batch": payload.excluded.batch},
                    where=batches.c.workspace == self.workspace,
                ))
                connection.execute(delete(drafts).where(
                    drafts.c.workspace == self.workspace, drafts.c.workflow_id == batch.workflow_id,
                ))
                connection.execute(insert(drafts), [{
                    "id": draft.id, "workspace": self.workspace, "workflow_id": batch.workflow_id,
                    "status": draft.status, "payload": draft.model_dump(mode="json"), "embedding": vector,
                } for draft, vector in rows])
        except SQLAlchemyError as error:
            raise SpecialistUnavailable("Writer draft storage is unavailable") from error


def main() -> None:
    from app.core.writer_settings import WriterSettings
    from app.database.research import research_engine

    parser = argparse.ArgumentParser(description="Initialize writer storage and optionally replace workspace notes.")
    parser.add_argument("--notes", type=Path, help="JSON array of preference and knowledge notes")
    args = parser.parse_args()
    settings = WriterSettings()
    if not settings.database_url:
        raise SystemExit("Set WRITER_DATABASE_URL before initializing writer storage.")
    engine = research_engine(settings.database_url.get_secret_value())
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            metadata.create_all(connection)
        if args.notes:
            from app.rag.writer_embeddings import BgeEmbedder

            entries = TypeAdapter(list[ReferenceNote]).validate_json(args.notes.read_text(encoding="utf-8"))
            PostgresWriterStore(engine, BgeEmbedder(settings.embedding_path), settings.workspace).replace_notes(entries)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
