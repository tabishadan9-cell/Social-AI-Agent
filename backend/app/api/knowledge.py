"""Workspace knowledge records and feedback."""
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.agents.specialist import SpecialistUnavailable
from app.api.workspace import require_user, store
from app.database.workspace import WorkspaceStore, jobs
from app.rag.workflow_memory import proposals
from app.rag.knowledge import CATEGORIES, KINDS, LIMIT, compare_memories, documents, extract, retrieve, save

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])


class Entry(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=100_000)
    category: str = Field(max_length=24)
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    allow_related: bool = False
    revision: int | None = Field(default=None, ge=1)


class Website(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(max_length=24)


def validate_category(category):
    if category not in CATEGORIES:
        raise HTTPException(422, "Choose a valid knowledge category.")


def persist(database, user, **values):
    validate_category(values["category"])
    try:
        return save(database.engine, user, **values)
    except SpecialistUnavailable:
        raise HTTPException(503, "The local embedding model is unavailable. Existing knowledge is preserved.") from None
    except IntegrityError:
        raise HTTPException(409, "This content is already in this knowledge category.") from None
    except (ValueError, LookupError) as error:
        raise HTTPException(404 if isinstance(error, LookupError) else 422, str(error)) from error


def fetch_entry(database, user, entry_id):
    with database.engine.connect() as conn:
        row = conn.execute(select(documents).where(documents.c.id == entry_id,
                                   documents.c.user_id == user)).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Knowledge entry not found.")
    return dict(row)


@router.get("")
def entries(kind: str | None = None, limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0),
            user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    if kind and kind not in KINDS:
        raise HTTPException(422, "Unknown knowledge entry type.")
    statement = select(*(column for column in documents.c if column.key not in ("text", "digest"))).where(
        documents.c.user_id == user
    ).order_by(documents.c.updated_at.desc(), documents.c.id).limit(limit).offset(offset)
    if kind:
        statement = statement.where(documents.c.kind == kind)
    with database.engine.connect() as conn:
        return [dict(row) for row in conn.execute(statement).mappings()]


@router.get("/search")
def search(q: str = Query(min_length=1, max_length=1000), category: str | None = None,
           kind: str | None = None, source: str | None = Query(default=None, max_length=1000),
           limit: int = Query(6, ge=1, le=12), user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    if category:
        validate_category(category)
    if kind and kind not in KINDS:
        raise HTTPException(422, "Unknown knowledge entry type.")
    try:
        return retrieve(database.engine, user, q, categories=[category] if category else (),
                        kinds=[kind] if kind else (), source=source, limit=limit)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/upload", status_code=201)
async def upload(request: Request, filename: str = Query(min_length=1, max_length=200),
                 category: str = "experience", user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    validate_category(category)
    buffer = bytearray()
    async for block in request.stream():
        if len(buffer) + len(block) > LIMIT:
            raise HTTPException(413, "Maximum upload size is 5 MB.")
        buffer.extend(block)
    try:
        value = await run_in_threadpool(extract, filename, bytes(buffer))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return await run_in_threadpool(partial(persist, database, user, title=filename, value=value,
                                          kind="document", category=category))


@router.post("/website", status_code=201)
def import_website(body: Website, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    from app.integrations.research_web import CrawlExtractor, Hit, PageUnavailable, public_url

    validate_category(body.category)
    try:
        url = public_url(body.url)
        if url.query or url.fragment:
            raise ValueError("Use a public page URL without query parameters.")
        with httpx.Client(trust_env=False) as client:
            page = CrawlExtractor(client).extract(Hit(str(url), body.title))
        if public_url(page.resolved_url).query:
            raise ValueError("Redirected sources must not contain query parameters.")
    except (PageUnavailable, ValueError, httpx.HTTPError, OSError):
        raise HTTPException(422, "Use an accessible public page that permits crawling.") from None
    return persist(database, user, title=body.title, value=page.text, kind="website",
                   category=body.category, source=page.resolved_url, provenance="unverified_external")


class SuggestionInput(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


@router.post("/suggest")
def suggest_memory(body: SuggestionInput, user: UUID = Depends(require_user)):
    from app.rag.memory_suggestions import suggest

    try:
        return {"suggestions": suggest(body.text), "status": "confirmation_required"}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except Exception:
        raise HTTPException(503, "The local model could not suggest memories. You can add a note directly.") from None

@router.post("/conflicts")
def conflicts(body: Entry, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    validate_category(body.category)
    try:
        return compare_memories(database.engine, user, body.category, body.text)
    except (SpecialistUnavailable, ValueError):
        raise HTTPException(422, "The related-memory check could not be completed.") from None


@router.get("/workflow-proposals")
def workflow_proposals(user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.connect() as connection:
        rows = connection.execute(select(proposals).join(jobs).where(jobs.c.user_id == user,
            proposals.c.status == "pending").order_by(proposals.c.created_at.desc()).limit(50)).mappings()
        return [dict(row) for row in rows]


@router.post("/workflow-proposals/{workflow_id}/{key}/dismiss")
def dismiss_proposal(workflow_id: UUID, key: str, user: UUID = Depends(require_user),
                     database: WorkspaceStore = Depends(store)):
    with database.engine.begin() as connection:
        row = connection.execute(update(proposals).where(proposals.c.workflow_id == workflow_id,
            proposals.c.key == key, proposals.c.status == "pending",
            proposals.c.workflow_id.in_(select(jobs.c.id).where(jobs.c.user_id == user))).values(status="dismissed"))
        if not row.rowcount:
            raise HTTPException(404, "Workflow suggestion not found.")
    return {"status":"dismissed"}

@router.post("/{kind}", status_code=201)
def create(kind: Literal["memory", "feedback"], body: Entry, user: UUID = Depends(require_user),
           database: WorkspaceStore = Depends(store)):
    expiration = datetime.now(UTC) + timedelta(days=body.retention_days) if body.retention_days else None
    return persist(database, user, title=body.title, value=body.text, kind=kind,
                   category="feedback" if kind == "feedback" else body.category, expires_at=expiration, allow_related=body.allow_related)


@router.get("/{entry_id}")
def view(entry_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    return fetch_entry(database, user, entry_id)


@router.put("/{entry_id}")
def revise(entry_id: UUID, body: Entry, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    row = fetch_entry(database, user, entry_id)
    expires_at = row["expires_at"] if body.retention_days is None else datetime.now(UTC) + timedelta(days=body.retention_days)
    return persist(database, user, title=body.title, value=body.text, kind=row["kind"], category=body.category,
                   source=row["source"], provenance=row["provenance"], document_id=entry_id,
                   expires_at=expires_at, revision=body.revision, allow_related=body.allow_related)


@router.post("/{entry_id}/reindex")
def reindex(entry_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    row = fetch_entry(database, user, entry_id)
    return persist(database, user, title=row["title"], value=row["text"], kind=row["kind"], category=row["category"],
                   source=row["source"], provenance=row["provenance"], document_id=entry_id,
                   expires_at=row["expires_at"], revision=row["revision"], allow_related=True)


@router.delete("/{entry_id}", status_code=204)
def remove(entry_id: UUID, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.begin() as conn:
        result = conn.execute(delete(documents).where(documents.c.id == entry_id, documents.c.user_id == user))
        if not result.rowcount:
            raise HTTPException(404, "Knowledge entry not found.")
