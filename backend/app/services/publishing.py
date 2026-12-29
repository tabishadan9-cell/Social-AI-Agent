"""Durable publishing claims, credential storage, and reconciliation."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from authlib.integrations.httpx_client import OAuth2Client
from cryptography.fernet import Fernet
import httpx
from PIL import Image
from sqlalchemy import Column, DateTime, Integer, JSON, String, Table, Uuid, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from app.database.workspace import jobs, media, workspaces
from app.integrations.publishing import ADAPTERS, DeliveryError, ImageAsset
from app.services.scheduling import activity, approved, entries, local_time, metadata, targets

manual_approvals = Table(
    "app_manual_linkedin_approvals", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("post_id", String(64), primary_key=True),
    Column("account_id", String(100), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("approved_at", DateTime(timezone=True), nullable=False),
)

connections = Table(
    "app_publish_connections", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("account_id", String(100), primary_key=True),
    Column("platform", String(40), nullable=False),
    Column("secret", String, nullable=False),
)
deliveries = Table(
    "app_publish_deliveries", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("post_id", String(100), primary_key=True),
    Column("account_id", String(100), primary_key=True),
    Column("platform", String(40), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("retry_at", DateTime(timezone=True)),
    Column("external_id", String(240)),
    Column("post_url", String(1000)),
    Column("published_at", DateTime(timezone=True)),
    Column("status", String(24), nullable=False),
    Column("error", String(500)),
)
MAX_ATTEMPTS = 4
REFRESH = {"LinkedIn": ("LINKEDIN", "https://www.linkedin.com/oauth/v2/accessToken"),
           "X (Twitter)": ("X", "https://api.x.com/2/oauth2/token")}


def cipher():
    return Fernet(os.environ["PUBLISHING_ENCRYPTION_KEY"].encode())


def store_connection(connection, user, account, platform, token):
    encrypted = cipher().encrypt(json.dumps(token).encode()).decode()
    statement = upsert(connections).values(user_id=user, account_id=account, platform=platform, secret=encrypted)
    connection.execute(statement.on_conflict_do_update(
        index_elements=[connections.c.user_id, connections.c.account_id],
        set_={"secret": encrypted, "platform": platform},
    ))


def load_token(connection, credential):
    token = json.loads(cipher().decrypt(credential["secret"].encode()))
    expires_at = token.get("expires_at")
    if expires_at is None or float(expires_at) > datetime.now(UTC).timestamp() + 60:
        return token
    refresh = REFRESH.get(credential["platform"])
    if not refresh or not token.get("refresh_token"):
        raise DeliveryError("The OAuth token expired. Reconnect the account.")
    name, endpoint = refresh
    client_id = os.getenv(f"PUBLISH_{name}_CLIENT_ID")
    if not client_id:
        raise DeliveryError("OAuth refresh configuration is missing. Reconnect the account.")
    try:
        with OAuth2Client(client_id, os.getenv(f"PUBLISH_{name}_CLIENT_SECRET"), timeout=15) as client:
            refreshed = client.refresh_token(endpoint, refresh_token=token["refresh_token"])
    except httpx.RequestError:
        raise DeliveryError("OAuth refresh service is unavailable.", retry_after=60) from None
    except Exception:
        raise DeliveryError("OAuth refresh was rejected. Reconnect the account.") from None
    token.update(refreshed)
    store_connection(connection, credential["user_id"], credential["account_id"], credential["platform"], token)
    return token


def claim(engine, user, post_id, account_id, due_at):
    now = datetime.now(UTC)
    entry_key = (entries.c.user_id == user, entries.c.post_id == post_id, entries.c.account_id == account_id)
    identity = (deliveries.c.user_id == user, deliveries.c.post_id == post_id, deliveries.c.account_id == account_id)
    with engine.begin() as connection:
        state = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user).with_for_update())
        entry = connection.execute(select(entries).where(*entry_key).with_for_update()).mappings().one_or_none()
        if not state or not entry or entry["due_at"] != due_at or due_at > now:
            return None
        previous = connection.execute(select(deliveries).where(*identity)).mappings().one_or_none()
        if entry["status"] == "publishing":
            if previous and previous["updated_at"] < now - timedelta(minutes=20):
                finish(connection, entry, "uncertain", "Worker stopped after claiming the job. Verify on the provider.")
            return None
        if entry["status"] != "awaiting_publisher" or state.get("automaticPublishing") is not True or (state.get("preferences") or {}).get("paused"):
            return None
        if previous and previous["status"] != "retry":
            return None
        if previous and previous["retry_at"] and previous["retry_at"] > now:
            return None
        post = next((post for post in state["posts"] if post["id"] == post_id), None)
        if not post or post["status"] != "Scheduled" or not approved(post):
            return None
        try:
            if local_time(post["date"], post.get("timezone") or entry["timezone"]) != due_at:
                return None
            if not any(account["id"] == account_id and account["platform"] == entry["platform"]
                       for account in targets(post, state)):
                return None
        except (ValueError, KeyError):
            return None
        credential = connection.execute(select(connections).where(
            connections.c.user_id == user, connections.c.account_id == account_id,
            connections.c.platform == entry["platform"],
        )).mappings().one_or_none()
        if credential is None:
            return None
        attempts = previous["attempts"] + 1 if previous and previous["status"] == "retry" else 1
        values = {"platform": entry["platform"], "attempts": attempts, "status": "publishing",
                  "updated_at": now, "retry_at": None, "error": None}
        statement = upsert(deliveries).values(user_id=user, post_id=post_id, account_id=account_id, **values)
        connection.execute(statement.on_conflict_do_update(
            index_elements=[deliveries.c.user_id, deliveries.c.post_id, deliveries.c.account_id], set_=values))
        connection.execute(update(entries).where(*entry_key).values(status="publishing"))
        log(connection, entry, "publishing", {"attempt": attempts})
        return dict(entry), post, dict(credential), attempts


def log(connection, entry, event, details):
    connection.execute(insert(activity).values(user_id=entry["user_id"], created_at=datetime.now(UTC),
        event=event, details={"post_id": entry["post_id"], "account_id": entry["account_id"], **details}))


def safe_public_url(value):
    if not isinstance(value, str) or len(value) > 1000:
        return None
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
        return value
    return None


def finish(connection, entry, status, error=None, *, identifier=None, url=None, retry_at=None):
    user, post_id, account_id = entry["user_id"], entry["post_id"], entry["account_id"]
    now = datetime.now(UTC)
    workspace = connection.execute(select(workspaces).where(workspaces.c.user_id == user).with_for_update()).one()
    identity = (deliveries.c.user_id == user, deliveries.c.post_id == post_id, deliveries.c.account_id == account_id)
    where = (entries.c.user_id == user, entries.c.post_id == post_id, entries.c.account_id == account_id)
    values = {"status": status, "updated_at": now, "error": error, "retry_at": retry_at}
    if identifier:
        values["external_id"] = identifier
    if status == "published":
        values.update(published_at=now, post_url=safe_public_url(url))
    connection.execute(update(deliveries).where(*identity).values(**values))
    connection.execute(update(entries).where(*where).values(status="awaiting_publisher" if status == "retry" else status))
    log(connection, entry, status, {"error": error, "external_post_id": identifier})
    if status == "retry":
        return
    state = workspace.state
    post = next((item for item in state["posts"] if item["id"] == post_id), None)
    if post is not None:
        statuses = connection.scalars(select(entries.c.status).where(
            entries.c.user_id == user, entries.c.post_id == post_id, entries.c.status != "cancelled")).all()
        if statuses and all(value == "published" for value in statuses):
            post["status"] = "Published"
        state["unread"] = True
        connection.execute(update(workspaces).where(workspaces.c.user_id == user)
                           .values(state=state, version=workspace.version + 1))


def image_for(connection, user, post, media_root):
    attachments = (post.get("composer") or {}).get("media", [])
    if not attachments:
        return None
    limit = 20 if post["platform"] == "LinkedIn" else 1
    if len(attachments) > limit or any(item.get("kind") != "image" for item in attachments):
        raise DeliveryError(f"Publishing supports up to {limit} images on this platform.")
    if any(not isinstance(item.get("id"), str) for item in attachments):
        raise DeliveryError("Each attached image needs a saved media ID.")
    if len({item["id"] for item in attachments}) != len(attachments):
        raise DeliveryError("Each attached image must be distinct.")
    images = tuple(load_image(connection, user, item, media_root) for item in attachments)
    return images[0] if len(images) == 1 else images


def load_image(connection, user, attachment, media_root):
    try:
        identifier = UUID(attachment["id"])
        record = connection.execute(select(media).where(media.c.id == identifier, media.c.user_id == user)).mappings().one()
        path = Path(media_root) / str(user) / str(identifier)
        if record["size"] > 5_000_000 or path.stat().st_size != record["size"]:
            raise ValueError
        data = path.read_bytes()
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG"} or min(image.size) < 100 or image.width * image.height > 25_000_000:
                raise ValueError
            image.verify()
            mime = "image/" + image.format.lower()
        origin = (os.getenv("PUBLISHING_MEDIA_ORIGIN") or "").rstrip("/")
        public_url = None
        if mime == "image/jpeg" and safe_public_url(origin):
            ticket = cipher().encrypt(json.dumps({"purpose": "instagram_image", "user": str(user),
                                                 "id": str(identifier)}).encode()).decode()
            public_url = origin + "/api/v1/publishing/media/" + ticket
        return ImageAsset(data, mime, public_url)
    except Exception:
        raise DeliveryError("Attached image is unavailable, invalid, or exceeds publishing limits.") from None


def manual_caption(post):
    title, body = post["title"].strip(), post["body"].strip()
    if body == title or body.startswith(title + "\n"):
        return body
    return "\n\n".join(part for part in (title, body) if part)


def manual_fingerprint(post, image, profile):
    images = image if isinstance(image, tuple) else (image,) if image else ()
    details = [profile, post["title"], post["body"], post["platform"], post.get("selectedPlatforms"),
               [(item["id"], sha256(asset.data).hexdigest()) for item, asset in
                zip((post.get("composer") or {}).get("media", []), images, strict=True)]]
    return sha256(json.dumps(details, ensure_ascii=False).encode()).hexdigest()


def approve_manual_linkedin(connection, user, state, post, media_root):
    """Record explicit human approval of a manually composed post, separate from agent reviews."""
    from app.agents.review_checks import CREDENTIAL

    if post.get("workflowId") or post["status"] != "Draft" or post.get("approval") != "Pending":
        raise ValueError("Request approval for this draft first.")
    if post["platform"] != "LinkedIn" or (post.get("selectedPlatforms") or ["LinkedIn"]) != ["LinkedIn"]:
        raise ValueError("Use a LinkedIn-only draft for this approval.")
    caption = manual_caption(post)
    if not caption or len(caption) > ADAPTERS["LinkedIn"].limit or CREDENTIAL.search(caption):
        raise ValueError("Check the LinkedIn caption for length and private credentials.")
    account = targets(post, state)[0]
    secret = connection.scalar(select(connections.c.secret).where(
        connections.c.user_id == user, connections.c.account_id == account["id"],
        connections.c.platform == "LinkedIn",
    ))
    if not secret:
        raise ValueError("Connect the LinkedIn profile before approving the draft.")
    try:
        profile = json.loads(cipher().decrypt(secret.encode()))["account"]
        image = image_for(connection, user, post, media_root)
    except DeliveryError as exc:
        raise ValueError(str(exc)) from exc
    record = upsert(manual_approvals).values(
        user_id=user, post_id=post["id"], account_id=account["id"],
        fingerprint=manual_fingerprint(post, image, profile), approved_at=datetime.now(UTC),
    )
    connection.execute(record.on_conflict_do_update(
        index_elements=[manual_approvals.c.user_id, manual_approvals.c.post_id],
        set_={key: record.excluded[key] for key in ("fingerprint", "account_id", "approved_at")},
    ))
    post["approval"] = "Approved"


def check_manual_schedule(connection, user, state, post):
    if post.get("workflowId") or "LinkedIn" not in (post.get("selectedPlatforms") or [post["platform"]]):
        return
    account = next(item for item in targets(post, state) if item["platform"] == "LinkedIn")
    connected = connection.scalar(select(connections.c.account_id).where(
        connections.c.user_id == user, connections.c.account_id == account["id"],
        connections.c.platform == "LinkedIn",
    ))
    if not connected:
        return
    approved_account = connection.scalar(select(manual_approvals.c.account_id).where(
        manual_approvals.c.user_id == user, manual_approvals.c.post_id == post["id"],
    ))
    if not approved(post) or approved_account != connected:
        raise ValueError("Approve this LinkedIn draft in Content Studio before scheduling.")


def revalidate(engine, entry, original_post, expected_secret=None):
    with engine.connect() as connection:
        workspace = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == entry["user_id"]))
        credential = connection.scalar(select(connections.c.secret).where(connections.c.user_id == entry["user_id"],
            connections.c.account_id == entry["account_id"], connections.c.platform == entry["platform"]))
    if not workspace or workspace.get("automaticPublishing") is not True or (workspace.get("preferences") or {}).get("paused") or not credential:
        raise DeliveryError("Publishing was disabled, paused, or the account was disconnected.", retry_after=60)
    if expected_secret is not None and credential != expected_secret:
        raise DeliveryError("The account connection changed before submission.")
    post = next((post for post in workspace["posts"] if post["id"] == entry["post_id"]), None)
    if post != original_post or not approved(post):
        raise DeliveryError("The post changed after it was claimed.")
    try:
        permitted = any(account["id"] == entry["account_id"] for account in targets(post, workspace))
    except ValueError:
        permitted = False
    if not permitted:
        raise DeliveryError("Publishing permission was removed before submission.")

def require_personal_approval(connection, user, post, image, account_id, profile):
    """Verify the human approval against the exact content and LinkedIn profile."""
    if not post.get("workflowId"):
        approved_version = connection.scalar(select(manual_approvals.c.fingerprint).where(
            manual_approvals.c.user_id == user, manual_approvals.c.post_id == post["id"],
            manual_approvals.c.account_id == account_id,
        ))
        if approved_version != manual_fingerprint(post, image, profile):
            raise DeliveryError("The exact LinkedIn draft and its images require human approval.")
        return
    if not post.get("reviewPassed") or isinstance(image, tuple):
        raise DeliveryError("Personal LinkedIn publishing requires a reviewed and human-approved draft.")
    job = connection.execute(select(jobs).where(
        jobs.c.id == UUID(post["workflowId"]), jobs.c.user_id == user,
    )).mappings().one_or_none()
    if not job or job["status"] != "succeeded" or post["id"] not in job["progress"].get("approved_drafts", []):
        raise DeliveryError("Personal LinkedIn publishing requires a completed human approval checkpoint.")
    outputs = {task["stage"]: task.get("output") or {} for task in job["result"]["tasks"]
               if task["status"] == "succeeded"}
    drafts = (outputs.get("writing", {}).get("content") or {}).get("drafts", [])
    draft = next((item for item in drafts if item["id"] == post["id"]), None)
    attachments = outputs.get("images", {}).get("attached", [])
    attachment = next((item for item in attachments if item["post_id"] == post["id"]), None)
    if not draft or not outputs.get("review", {}).get("approved"):
        raise DeliveryError("The saved review does not match the scheduled post.")
    if post["body"] != (attachment or draft)["publish_text"] or bool(image) != bool(attachment):
        raise DeliveryError("The scheduled content differs from the approved version.")
    if image and attachment["path"] != sha256(image.data).hexdigest() + ".jpg":
        raise DeliveryError("The attached image differs from the approved version.")


def deliver(engine, user, post_id, account_id, due_at, media_root, *, transport=None):
    claimed = claim(engine, user, post_id, account_id, due_at)
    if claimed is None:
        return
    entry, post, credential, attempts = claimed
    identifier = None
    try:
        with engine.begin() as connection:
            current_credential = connection.execute(select(connections).where(
                connections.c.user_id == user, connections.c.account_id == account_id,
                connections.c.platform == entry["platform"]
            ).with_for_update()).mappings().one_or_none()
            if not current_credential or current_credential["secret"] != credential["secret"]:
                raise DeliveryError("The account connection changed before submission.")
            token = load_token(connection, current_credential)
            personal = entry["platform"] == "LinkedIn" and token.get("personal_oauth") is True
            if personal and os.getenv("PUBLISHING_ENABLED") != "1":
                raise DeliveryError("Personal LinkedIn OAuth is in connection testing mode.")
            image = image_for(connection, user, post, media_root)
            if personal or (entry["platform"] == "LinkedIn" and not post.get("workflowId")):
                require_personal_approval(connection, user, post, image, account_id, token["account"])
        adapter_type = ADAPTERS[entry["platform"]]
        scopes = set(str(token.get("scope", "")).split())
        required = adapter_type.scopes
        if entry["platform"] == "LinkedIn" and token["account"].startswith("urn:li:organization:"):
            required = frozenset({"w_organization_social"})
        if not required <= scopes or (image and entry["platform"] == "X (Twitter)" and "media.write" not in scopes):
            raise DeliveryError("The connection lacks required publishing permissions.")
        caption = (manual_caption(post) if entry["platform"] == "LinkedIn" and not post.get("workflowId")
                   else post["body"].strip())
        if not caption or len(caption) > adapter_type.limit or (token.get("account") is None):
            raise DeliveryError("Post text or account identity does not satisfy platform limits.")
        if entry["platform"] == "LinkedIn":
            valid_identity = re.fullmatch(r"urn:li:(?:person|organization):[A-Za-z0-9_-]+", token["account"])
        else:
            valid_identity = re.fullmatch(r"[0-9]+", token["account"])
        if not valid_identity:
            raise DeliveryError("The connected provider account identifier is invalid.")
        with httpx.Client(timeout=20, transport=transport, follow_redirects=False) as client:
            adapter = adapter_type(client, token["access_token"], token["account"])
            if personal:
                profile = adapter.request("GET", "https://api.linkedin.com/v2/userinfo").json()
                if token["account"] != "urn:li:person:" + str(profile.get("sub", "")):
                    raise DeliveryError("LinkedIn returned a different personal profile.")
            adapter.before_create = lambda: revalidate(engine, entry, post, current_credential["secret"] if personal else None)
            identifier = adapter.create(caption, image)
            with engine.begin() as connection:
                connection.execute(update(deliveries).where(deliveries.c.user_id == user,
                    deliveries.c.post_id == post_id, deliveries.c.account_id == account_id).values(external_id=identifier))
            if personal and "r_member_social" not in scopes:
                # The validated 201 receipt is authoritative for write-only member grants.
                url = "https://www.linkedin.com/feed/update/" + identifier + "/"
            else:
                url = adapter.verify(identifier)
        with engine.begin() as connection:
            finish(connection, entry, "published", identifier=identifier, url=url)
    except DeliveryError as error:
        status = "uncertain" if identifier or error.uncertain else "failed"
        retry_at = None
        if status == "failed" and error.retry_after is not None and attempts < MAX_ATTEMPTS:
            status = "retry"
            retry_at = datetime.now(UTC) + timedelta(seconds=max(error.retry_after, 15 * 2 ** (attempts - 1)))
        with engine.begin() as connection:
            finish(connection, entry, status, str(error), identifier=identifier, retry_at=retry_at)
    except Exception:
        with engine.begin() as connection:
            finish(connection, entry, "uncertain", "Unexpected publishing error. Reconcile before retrying.", identifier=identifier)
