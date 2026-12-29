"""Local content-addressed assets with transactional PostgreSQL attachment metadata."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import Column, Float, MetaData, String, Table, Uuid, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.agents.specialist import SpecialistUnavailable
from app.core.image_settings import ImageSettings
from app.database.research import research_engine
from app.database.writer import drafts
from app.schemas.images import AttachedImage
from app.tools.image_retrieval import DuplicateImage

metadata = MetaData()
attachments = Table(
    "draft_image_attachments", metadata,
    Column("post_id", Uuid, primary_key=True),
    Column("draft_fingerprint", String(64), primary_key=True),
    Column("workspace", String(100), nullable=False, index=True),
    Column("image_hash", String(16), nullable=False),
    Column("relevance", Float, nullable=False),
    Column("payload", JSONB, nullable=False),
)


class LocalImageStore:
    def __init__(self, engine: Engine, directory: Path, workspace: str):
        self.engine = engine
        self.directory = directory
        self.workspace = workspace

    def attach(self, attachment: AttachedImage, data: bytes) -> None:
        digest = sha256(data).hexdigest()
        if attachment.path != digest + ".jpg":
            raise ValueError("Invalid content-addressed image name")
        try:
            with self.engine.begin() as connection:
                connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                                   {"workspace": self.workspace})
                draft = connection.scalar(select(drafts.c.payload).where(
                    drafts.c.id == attachment.post_id, drafts.c.workspace == self.workspace,
                    drafts.c.status == "draft",
                ))
                if not draft or sha256(draft["publish_text"].encode()).hexdigest() != attachment.draft_fingerprint:
                    raise SpecialistUnavailable("Writer draft changed or was not found")
                collision = connection.execute(text(
                    "SELECT 1 FROM draft_image_attachments WHERE workspace = :workspace AND post_id <> :post_id "
                    "AND bit_count(cast(('x' || image_hash) AS bit(64)) # cast(('x' || :image_hash) AS bit(64))) <= 6 "
                    "LIMIT 1"
                ), {"workspace": self.workspace, "post_id": attachment.post_id, "image_hash": attachment.image_hash}).first()
                if collision:
                    raise DuplicateImage("An earlier draft already uses this image or a close match.")
                self._save_bytes(attachment.path, data)
                entry = insert(attachments).values(
                    post_id=attachment.post_id, draft_fingerprint=attachment.draft_fingerprint,
                    workspace=self.workspace, image_hash=attachment.image_hash,
                    relevance=attachment.relevance, payload=attachment.model_dump(mode="json"),
                )
                connection.execute(entry.on_conflict_do_update(
                    index_elements=[attachments.c.post_id, attachments.c.draft_fingerprint],
                    set_={"image_hash": entry.excluded.image_hash, "relevance": entry.excluded.relevance,
                          "payload": entry.excluded.payload},
                    where=attachments.c.workspace == self.workspace,
                ))
        except (OSError, SQLAlchemyError) as error:
            raise SpecialistUnavailable("Image attachment storage is unavailable") from error

    def _save_bytes(self, name: str, data: bytes) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / name
        if path.is_file() and sha256(path.read_bytes()).digest() == sha256(data).digest():
            return
        temp = None
        try:
            with NamedTemporaryFile(dir=self.directory, delete=False) as handle:
                temp = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


def main() -> None:
    settings = ImageSettings()
    if not settings.database_url:
        raise SystemExit("Set IMAGE_DATABASE_URL before initializing image attachments.")
    engine = research_engine(settings.database_url.get_secret_value())
    try:
        metadata.create_all(engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
