"""Bounded ingestion and account-scoped hybrid retrieval."""
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import isfinite
from os import getenv
from pathlib import Path
import re
import unicodedata
from uuid import uuid4
from zipfile import ZipFile

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint, Uuid
from sqlalchemy import text as sql_text
from sqlalchemy import bindparam, literal_column, delete, func, insert, select, update

from app.agents.specialist import SpecialistUnavailable
from app.core.writer_settings import WriterSettings
from app.database.workspace import metadata, users
from app.rag.writer_embeddings import BgeEmbedder

LIMIT = 5_000_000
MAX_TEXT = 100_000
DIMENSIONS = 384
CATEGORIES = ("profile", "experience", "skills", "projects", "achievements", "writing", "brand", "preferences",
              "feedback", "research", "workflow", "performance")
KINDS = ("document", "website", "memory", "feedback")
SECRET = re.compile(
    r"(?im)-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:password|passphrase|api[_ -]?key|client[_ -]?secret|"
    r"(?:access|refresh)[_ -]?token|authorization)\b\s*[:=]\s*\S+|\bBearer\s+[\w.\-+/=]{12,}|"
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b"
)
documents = Table(
    "app_knowledge_documents", metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("title", String(200), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("category", String(24), nullable=False),
    Column("source", String(1000)),
    Column("text", Text, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("model", String(250), nullable=False),
    Column("dimensions", Integer, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("provenance", String(32), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True)),
    UniqueConstraint("user_id", "category", "kind", "digest"),
)
chunks = Table(
    "app_knowledge_chunks", metadata,
    Column("document_id", ForeignKey(documents.c.id, ondelete="CASCADE"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("text", Text, nullable=False),
    Column("embedding", VECTOR(DIMENSIONS), nullable=False),
)
language = literal_column("'simple'::regconfig")
search_vector = func.to_tsvector(language, chunks.c.text)
Index("ix_knowledge_chunks_fts", func.to_tsvector(literal_column("'simple'::regconfig"), chunks.c.text),
      postgresql_using="gin")
access_log = Table(
    "app_knowledge_access", metadata,
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), index=True, nullable=False),
    Column("accessed_at", DateTime(timezone=True), nullable=False),
    Column("purpose", String(24), nullable=False),
    Column("matches", Integer, nullable=False),
)


def clean(value):
    value = unicodedata.normalize("NFKC", value).replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(char for char in value if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf"})
    value = re.sub(r"[^\S\n]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    if not value or len(value) > MAX_TEXT:
        raise ValueError("Knowledge text must contain between 1 and 100,000 characters.")
    if SECRET.search(value):
        raise ValueError("Remove credentials from this material before saving it.")
    return value


def extract(filename, data):
    if not data or len(data) > LIMIT:
        raise ValueError("Choose a non-empty file of 5 MB or less.")
    suffix = Path(filename).suffix.casefold()
    try:
        if suffix in {".txt", ".md", ".markdown"}:
            if b"\x00" in data:
                raise ValueError("Expected a text file.")
            text = data.decode("utf-8-sig")
        elif suffix == ".pdf" and data.startswith(b"%PDF-"):
            import pymupdf

            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass or len(pdf) > 80:
                    raise ValueError("Upload an unlocked PDF of up to 80 pages.")
                text = "\n\n".join(page.get_text() for page in pdf)
        elif suffix == ".docx":
            from docx import Document

            with ZipFile(BytesIO(data)) as archive:
                members = archive.infolist()
                if len(members) > 400 or sum(item.file_size for item in members) > 20_000_000:
                    raise ValueError("The expanded Word document exceeds processing limits.")
                if "word/document.xml" not in archive.namelist():
                    raise ValueError("Expected a Word document.")
            document = Document(BytesIO(data))
            text = "\n\n".join([paragraph.text for paragraph in document.paragraphs] + [
                " | ".join(cell.text for cell in row.cells) for table in document.tables for row in table.rows])
        else:
            raise ValueError("Choose a PDF, DOCX, TXT, or Markdown document.")
    except ValueError:
        raise
    except Exception:
        raise ValueError("The document could not be read.") from None
    return clean(text)


def split_text(value, size=105, overlap=15):
    words = re.findall(r"\S{1,200}", value)
    return [" ".join(words[start:start+size]) for start in range(0, len(words), size-overlap)
            if start == 0 or start + overlap < len(words)]


@dataclass(frozen=True)
class EmbeddingConfig:
    path: Path
    name: str
    version: str

    @property
    def key(self):
        return f"{self.name}@{self.version}"


def config():
    return EmbeddingConfig(Path(getenv("RAG_EMBEDDING_PATH", str(WriterSettings().embedding_path))),
                           getenv("RAG_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5"),
                           getenv("RAG_EMBEDDING_VERSION", "1.5"))


@lru_cache(maxsize=2)
def embedder(settings):
    return BgeEmbedder(settings.path)


def encode(parts, model, *, query=False):
    result = model.encode(parts, query=query)
    if len(result) != len(parts) or any(len(row) != DIMENSIONS or not all(isfinite(value) for value in row) for row in result):
        raise ValueError("The embedding model must return finite 384-dimensional vectors.")
    return result


def save(engine, user, *, title, value, kind, category, source=None, expires_at=None,
         document_id=None, revision=None, provenance="user_provided", model=None, allow_related=False):
    settings = config()
    title, value = clean(title), clean(value)
    if len(title) > 200 or (source and (len(source) > 1000 or SECRET.search(source))):
        raise ValueError("The title or source exceeds knowledge limits.")
    parts = split_text(value)
    vectors = encode(parts, model if model is not None else embedder(settings))
    now = datetime.now(UTC)
    digest = sha256(" ".join(value.casefold().split()).encode()).hexdigest()
    values = dict(title=title, text=value, kind=kind, category=category, source=source, expires_at=expires_at,
                  digest=digest, model=settings.key, dimensions=DIMENSIONS, updated_at=now, provenance=provenance)
    with engine.begin() as conn:
        if kind in {"memory", "feedback"} and not allow_related and category in {"profile","experience","skills",
                "projects","achievements","writing","brand","preferences","feedback"}:
            conn.execute(sql_text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                         {"key": f"memory:{user}:{category}"})
            candidates = related(conn, user, category, vectors[0], settings.key, exclude=document_id)
            if any(item["text"].casefold() != value.casefold() for item in candidates):
                raise ValueError("Related memories may conflict. Review them before replacing a memory or keeping both.")
        if document_id:
            row = conn.execute(select(documents).where(documents.c.user_id == user,
                documents.c.id == document_id).with_for_update()).mappings().one_or_none()
            if not row:
                raise LookupError("Knowledge entry not found.")
            if row["revision"] != revision:
                raise ValueError("The entry changed. Refresh it before saving.")
            values["revision"] = revision + 1
            conn.execute(update(documents).where(documents.c.id == document_id).values(**values))
            conn.execute(delete(chunks).where(chunks.c.document_id == document_id))
        else:
            document_id = uuid4()
            values["revision"] = 1
            conn.execute(insert(documents).values(id=document_id, user_id=user, created_at=now, **values))
        conn.execute(insert(chunks), [{"document_id": document_id, "position": index, "text": part, "embedding": vector}
                    for index, (part, vector) in enumerate(zip(parts, vectors, strict=True))])
    return {"id": document_id, "revision": values["revision"], "status": "indexed"}


def retrieve(engine, user, query, *, categories=(), kinds=(), source=None, limit=6, purpose="user", model=None):
    query = clean(query)[:1000]
    settings = config()
    try:
        vector = encode([query], model if model is not None else embedder(settings), query=True)[0]
    except SpecialistUnavailable:
        vector = None
    now = datetime.now(UTC)
    base = select(chunks.c.text, chunks.c.position, documents.c.id, documents.c.title, documents.c.source,
                  documents.c.category, documents.c.kind, documents.c.provenance, documents.c.updated_at,
                  documents.c.created_at).join(documents).where(
        documents.c.user_id == user, documents.c.expires_at.is_(None) | (documents.c.expires_at > now))
    if categories:
        base = base.where(documents.c.category.in_(categories))
    if kinds:
        base = base.where(documents.c.kind.in_(kinds))
    if source:
        base = base.where(documents.c.source == source)
    matches = {}
    with engine.begin() as conn:
        keyword_query = func.plainto_tsquery(language, query)
        keyword_rows = conn.execute(base.where(search_vector.op("@@")(keyword_query))
                          .order_by(func.ts_rank_cd(search_vector, keyword_query).desc(), documents.c.updated_at.desc())
                          .limit(35)).mappings().all()
        semantic_rows = []
        if vector is not None:
            distance = chunks.c.embedding.cosine_distance(bindparam("vector", type_=VECTOR(DIMENSIONS)))
            semantic_rows = conn.execute(base.where(documents.c.model == settings.key, distance <= .62)
                            .order_by(distance).limit(35), {"vector": vector}).mappings().all()
        for rows in (keyword_rows, semantic_rows):
            for rank, row in enumerate(rows, 1):
                item = matches.setdefault((row["id"], row["position"]), {**row, "score": 0.0})
                item["score"] += 1 / (60 + rank)
        selected = []
        seen = set()
        remaining = 6500
        for item in sorted(matches.values(), key=lambda row: (row["score"], row["updated_at"]), reverse=True):
            fingerprint = item["text"].casefold()
            if fingerprint in seen or len(item["text"]) > remaining:
                continue
            seen.add(fingerprint)
            selected.append(item)
            remaining -= len(item["text"])
            if len(selected) >= limit:
                break
        conn.execute(insert(access_log).values(user_id=user, purpose=purpose, accessed_at=now, matches=len(selected)))
    return {"matches": selected, "semantic_available": vector is not None,
            "status": "found" if selected else "insufficient_knowledge"}


def related(connection, user, category, vector, model_key, *, exclude=None):
    distance = chunks.c.embedding.cosine_distance(bindparam("memory_vector", type_=VECTOR(DIMENSIONS)))
    query = select(documents.c.id, documents.c.title, documents.c.text, documents.c.updated_at,
                   documents.c.revision, distance.label("distance")).join(chunks).where(
        documents.c.user_id == user, documents.c.category == category,
        documents.c.kind.in_(("memory", "feedback")), documents.c.model == model_key,
        documents.c.expires_at.is_(None) | (documents.c.expires_at > datetime.now(UTC)),
        distance <= .22,
    )
    if exclude:
        query = query.where(documents.c.id != exclude)
    rows = connection.execute(query.order_by(distance, documents.c.updated_at.desc()).limit(12),
                              {"memory_vector": vector}).mappings()
    unique = {}
    for row in rows:
        unique.setdefault(row["id"], {**row, "similarity": round(1 - row["distance"], 4)})
    return list(unique.values())[:5]


def compare_memories(engine, user, category, proposed, *, exclude=None, model=None):
    proposed = clean(proposed)
    settings = config()
    vector = encode([split_text(proposed)[0]], model if model is not None else embedder(settings))[0]
    with engine.connect() as connection:
        matches = related(connection, user, category, vector, settings.key, exclude=exclude)
    return [{**item, "relationship": classify_relation(item["text"], proposed)} for item in matches]


def classify_relation(previous, proposed):
    left, right = (" ".join(value.casefold().split()) for value in (previous, proposed))
    if left == right:
        return "duplicate"
    # Surface explicit preference changes while leaving open-ended cases for confirmation.
    pairs = (("formal", "conversational"), ("concise", "detailed"),
             ("with hashtags", "without hashtags"), ("include links", "avoid links"),
             ("first person", "third person"))
    for first, second in pairs:
        if ((first in left and second in right and second not in left and first not in right)
                or (second in left and first in right and first not in left and second not in right)):
            return "conflict"
    return "possible_conflict"
