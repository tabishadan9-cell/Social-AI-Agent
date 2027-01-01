"""Authenticated API for application state and uploaded media."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import insert, select

from app.database.workspace import AccountExists, WorkspaceConflict, WorkspaceStore, media

router = APIRouter(prefix="/api/v1")
COOKIE = "socialagent_session"
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Platform = Literal["LinkedIn", "Facebook", "Instagram", "X (Twitter)"]


class ApiBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(ApiBody):
    email: str = Field(max_length=254)
    password: Password
    remember: bool = False


class Signup(Login):
    firstName: Name
    lastName: Name


class Reset(ApiBody):
    email: str = Field(max_length=254)
    recoveryCode: str = Field(min_length=1, max_length=128)
    password: Password


class PasswordChange(ApiBody):
    current: Password
    password: Password | None = None


class MediaItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=64)
    name: str = ""
    kind: Literal["image", "video"] = "image"
    size: int | None = Field(default=None, ge=0)
    artwork: int | None = None


class Composer(BaseModel):
    model_config = ConfigDict(extra="allow")
    media: list[MediaItem] = Field(default_factory=list)
    activeMedia: str = ""
    html: str = ""
    date: str = ""
    time: str = ""


class Post(ApiBody):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(max_length=12000)
    platform: Platform
    date: str = Field(max_length=40)
    status: Literal["Draft", "Scheduled", "Published"]
    timezone: str | None = Field(default=None, max_length=80)
    approval: Literal["Pending", "Approved"] | None = None
    selectedPlatforms: list[Platform] | None = Field(default=None, max_length=4)
    composer: Composer | None = None
    workflowId: UUID | None = None
    reviewPassed: bool | None = None
    reviewScore: int | None = Field(default=None, ge=0, le=100)


class Permissions(ApiBody):
    post: bool
    schedule: bool
    analytics: bool


class Account(ApiBody):
    id: str = Field(min_length=1, max_length=64)
    platform: Platform
    username: Name
    displayName: Name
    enabled: bool
    followers: int = Field(default=0, ge=0)
    growth: float = 0
    permissions: Permissions


class Profile(ApiBody):
    name: str = Field(max_length=80)
    email: str = Field(max_length=254)
    avatar: str = Field(max_length=380000)


class Voice(ApiBody):
    guidance: str = Field(max_length=600)
    tone: Literal["Professional", "Conversational", "Technical", "Educational"]
    tags: list[Annotated[str, Field(max_length=24)]] = Field(max_length=8)


class ModelPrefs(ApiBody):
    name: Literal["Qwen3 1.7B", "Concise preview"]
    temperature: float = Field(ge=0, le=1)

    @field_validator("name", mode="before")
    @classmethod
    def upgrade_legacy_model(cls, value):
        return "Qwen3 1.7B" if value == "Qwen3 8B" else value


class Notices(ApiBody):
    badge: bool
    scheduled: bool
    approvals: bool
    accounts: bool


class Rule(ApiBody):
    id: str = Field(max_length=64)
    label: str = Field(max_length=100)
    action: Literal["autonomous", "approvals", "reminders", "reviews", "accounts"]
    enabled: bool


class Preferences(ApiBody):
    profile: Profile
    writing: Voice
    model: ModelPrefs
    notices: Notices
    paused: bool
    rules: list[Rule] = Field(max_length=5)


class StudioRemoval(ApiBody):
    version: int = Field(ge=0)
    kind: Literal["draft", "approval", "media"]
    ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=500)


class WorkspacePatch(ApiBody):
    version: int = Field(ge=0)
    posts: list[Post] | None = Field(default=None, max_length=500)
    accounts: list[Account] | None = Field(default=None, max_length=100)
    preferences: Preferences | None = None
    assets: list[MediaItem] | None = Field(default=None, max_length=200)
    agentSettings: dict[str,bool] | None = None
    accountNotice: str | None = Field(default=None, max_length=300)
    unread: bool | None = None

    @field_validator("posts", "accounts", "assets")
    @classmethod
    def unique_ids(cls, items):
        if items and len({item.id for item in items}) != len(items):
            raise ValueError("Each item must have a unique ID.")
        return items


def store(request: Request) -> WorkspaceStore:
    instance = getattr(request.app.state, "workspace", None)
    if instance is None:
        raise HTTPException(503, "The application database is not configured.")
    return instance


def same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != f"{request.url.scheme}://{request.headers.get('host')}":
        raise HTTPException(403, "Request origin does not match the application.")


def require_user(request: Request, database: WorkspaceStore = Depends(store)) -> UUID:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        same_origin(request)
    account = database.current(request.cookies.get(COOKIE))
    if not account:
        raise HTTPException(401, "Sign in to access your workspace.")
    return UUID(account["id"])


def email_key(value: str) -> str:
    value = value.strip().casefold()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise HTTPException(422, "Enter a valid email address.")
    return value


def set_session(request: Request, response: Response, db: WorkspaceStore, account: dict, remember: bool) -> None:
    db.end_session(request.cookies.get(COOKIE))
    response.set_cookie(COOKIE, db.start_session(UUID(account["id"]), remember),
                        httponly=True, secure=request.url.scheme == "https", samesite="strict",
                        max_age=30 * 86400 if remember else None)


@router.post("/auth/register", status_code=201)
def register(body: Signup, request: Request, response: Response, db: WorkspaceStore = Depends(store)):
    same_origin(request)
    try:
        account, recovery = db.register(email_key(body.email), body.firstName, body.lastName, body.password)
    except AccountExists:
        raise HTTPException(409, "An account already exists for this email.") from None
    set_session(request, response, db, account, body.remember)
    return {"account": account, "recoveryCode": recovery}


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, db: WorkspaceStore = Depends(store)):
    same_origin(request)
    account = db.login(email_key(body.email), body.password)
    if not account:
        raise HTTPException(401, "Email or password is incorrect.")
    set_session(request, response, db, account, body.remember)
    return account


@router.get("/auth/session")
def session(request: Request, db: WorkspaceStore = Depends(store)):
    return {"account": db.current(request.cookies.get(COOKIE))}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: WorkspaceStore = Depends(store)):
    same_origin(request)
    db.end_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.post("/auth/reset")
def reset(body: Reset, request: Request, db: WorkspaceStore = Depends(store)):
    same_origin(request)
    if not db.reset(email_key(body.email), body.recoveryCode.strip(), body.password):
        raise HTTPException(400, "Email or recovery code is incorrect.")
    return {"ok": True}


@router.post("/auth/credentials")
def credentials(body: PasswordChange, request: Request, user_id: UUID = Depends(require_user),
                db: WorkspaceStore = Depends(store)):
    try:
        code = db.credentials(user_id, body.current, body.password, request.cookies[COOKIE])
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"recoveryCode": code}


@router.get("/workspace")
def workspace(user_id: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    return db.snapshot(user_id)


@router.patch("/workspace")
def save_workspace(body: WorkspacePatch, user_id: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    fields = body.model_dump(mode="json", exclude_none=True, exclude_unset=True)
    version = fields.pop("version")
    if len(json.dumps(fields)) > 2_500_000:
        raise HTTPException(413, "Workspace update is too large.")
    try:
        return db.patch(user_id, version, fields)
    except WorkspaceConflict:
        raise HTTPException(409, "Workspace changed. Reload it before retrying.") from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/workspace/removals")
def remove_content(body: StudioRemoval, request: Request, user_id: UUID = Depends(require_user),
                   db: WorkspaceStore = Depends(store)):
    try:
        return db.remove_content(user_id, body.version, body.kind, set(body.ids), request.app.state.media_root)
    except WorkspaceConflict:
        raise HTTPException(409, "The workspace changed. Review the current items before removing them.") from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/workspace/posts/{post_id}/approve")
def approve(post_id: UUID, request: Request, user_id: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    try:
        state = db.human_approve(user_id, str(post_id), request.app.state.media_root)
        post = next(item for item in state["posts"] if item["id"] == str(post_id))
        if post.get("workflowId") and request.app.state.workflows.complete_approval(user_id, UUID(post["workflowId"])):
            return db.snapshot(user_id)
        return state
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/analytics")
def analytics(user_id: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    state = db.snapshot(user_id)
    return {
        "posts": [{key: post.get(key) for key in (
            "id", "title", "platform", "selectedPlatforms", "date", "status", "approval", "reviewScore",
        )} for post in state["posts"]],
        "accountCount": sum(account["enabled"] for account in state["accounts"]),
    }


ALLOWED_MEDIA = {"image/jpeg", "image/png", "image/webp", "image/gif", "video/mp4", "video/webm"}


def validate_media(path: Path, mime: str) -> None:
    try:
        with path.open("rb") as stream:
            header = stream.read(32)
        if mime.startswith("image/"):
            with Image.open(path, formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
                if Image.MIME.get(image.format) != mime or image.width * image.height > 24_000_000:
                    raise ValueError("Invalid image format or dimensions.")
                image.verify()
        elif mime == "video/mp4" and header[4:8] != b"ftyp" or mime == "video/webm" and not header.startswith(b"\x1a\x45\xdf\xa3"):
            raise ValueError("Invalid video format.")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(422, "Uploaded file could not be validated.") from error


@router.post("/media", status_code=201)
async def upload(request: Request, user_id: UUID = Depends(require_user), db: WorkspaceStore = Depends(store)):
    from starlette.concurrency import run_in_threadpool

    mime = request.headers.get("content-type", "").split(";")[0].lower()
    if mime not in ALLOWED_MEDIA:
        raise HTTPException(415, "Use JPEG, PNG, WebP, GIF, MP4 or WebM.")
    name = request.query_params.get("name", "Upload")[:200]
    media_id = uuid4()
    directory = request.app.state.media_root / str(user_id)
    directory.mkdir(parents=True, exist_ok=True)
    size = 0
    path = directory / str(media_id)
    try:
        with path.open("xb") as file:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 100 * 1024**2:
                    raise HTTPException(413, "Files must be 100 MB or smaller.")
                file.write(chunk)
        await run_in_threadpool(validate_media, path, mime)

        def record():
            with db.engine.begin() as connection:
                connection.execute(insert(media).values(id=media_id, user_id=user_id, name=name, mime=mime, size=size))

        await run_in_threadpool(record)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"id": str(media_id), "name": name, "kind": mime.split("/")[0], "size": size}


@router.get("/media/{media_id}")
def get_media(media_id: UUID, request: Request, user_id: UUID = Depends(require_user),
              db: WorkspaceStore = Depends(store)):
    with db.engine.connect() as connection:
        row = connection.execute(select(media).where(media.c.id == media_id, media.c.user_id == user_id)).one_or_none()
    path = request.app.state.media_root / str(user_id) / str(media_id)
    if not row or not path.is_file():
        raise HTTPException(404, "Media not found.")
    return FileResponse(path, media_type=row.mime, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private"})
