"""Account, session, and workspace persistence for the web application."""

from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
from hashlib import pbkdf2_hmac, sha256
from hmac import compare_digest
from secrets import token_hex, token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, ForeignKey, Integer, MetaData, String, Table, Uuid, delete, insert, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.services.scheduling import local_time, preferences_for, reconcile

metadata = MetaData()
users = Table(
    "app_users", metadata,
    Column("id", Uuid, primary_key=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("first_name", String(80), nullable=False),
    Column("last_name", String(80), nullable=False),
    Column("password", String(160), nullable=False),
    Column("recovery", String(160), nullable=False),
)
sessions = Table(
    "app_sessions", metadata,
    Column("token_digest", String(64), primary_key=True),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("expires", DateTime(timezone=True), nullable=False),
)
workspaces = Table(
    "app_workspaces", metadata,
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("state", JSONB, nullable=False),
)
history_removals = Table(
    "app_history_removals", metadata,
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), primary_key=True),
    Column("kind", String(12), primary_key=True),
    Column("item_id", String(100), primary_key=True),
    Column("account_id", String(100), primary_key=True),
)
jobs = Table(
    "app_workflow_jobs", metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("status", String(24), nullable=False),
    Column("control", String(16), nullable=False),
    Column("brief", JSONB, nullable=False),
    Column("progress", JSONB, nullable=False),
    Column("result", JSONB),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
media = Table(
    "app_media", metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("name", String(200), nullable=False),
    Column("mime", String(80), nullable=False),
    Column("size", Integer, nullable=False),
)


def initial_state() -> dict:
    return {"posts": [], "accounts": [], "preferences": None, "assets": [], "agentSettings": None,
            "accountNotice": "", "unread": True}


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def password_hash(value: str, salt: str | None = None) -> str:
    salt = salt or token_hex(16)
    hashed = pbkdf2_hmac("sha256", value.encode(), bytes.fromhex(salt), 600_000).hex()
    return f"{salt}:{hashed}"


def password_matches(value: str, stored: str) -> bool:
    return compare_digest(password_hash(value, stored.split(":", 1)[0]), stored)


def public_user(row) -> dict:
    return {"id": str(row.id), "email": row.email, "firstName": row.first_name, "lastName": row.last_name}


class AccountExists(Exception):
    pass


class WorkspaceConflict(Exception):
    pass


class WorkspaceStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def register(self, email: str, first: str, last: str, password: str) -> tuple[dict, str]:
        recovery = token_urlsafe(24)
        values = dict(id=uuid4(), email=email, first_name=first, last_name=last,
                      password=password_hash(password), recovery=digest(recovery))
        try:
            with self.engine.begin() as connection:
                row = connection.execute(insert(users).values(**values).returning(users)).one()
                connection.execute(insert(workspaces).values(user_id=row.id, version=0, state=initial_state()))
        except IntegrityError as error:
            raise AccountExists from error
        return public_user(row), recovery

    def login(self, email: str, password: str) -> dict | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(users).where(users.c.email == email)).one_or_none()
        stored = row.password if row else "0" * 32 + ":" + "0" * 64
        verified = password_matches(password, stored)
        return public_user(row) if row and verified else None

    def start_session(self, user_id: UUID, remember: bool) -> str:
        token = token_urlsafe(40)
        now = datetime.now(UTC)
        with self.engine.begin() as connection:
            connection.execute(delete(sessions).where(sessions.c.expires <= now))
            connection.execute(insert(sessions).values(
                token_digest=digest(token), user_id=user_id,
                expires=now + (timedelta(days=30) if remember else timedelta(hours=12)),
            ))
        return token

    def current(self, token: str | None) -> dict | None:
        if not token or len(token) > 128:
            return None
        with self.engine.connect() as connection:
            row = connection.execute(select(users).join(sessions).where(
                sessions.c.token_digest == digest(token), sessions.c.expires > datetime.now(UTC),
            )).one_or_none()
        return public_user(row) if row else None

    def end_session(self, token: str | None) -> None:
        if token:
            with self.engine.begin() as connection:
                connection.execute(delete(sessions).where(sessions.c.token_digest == digest(token)))

    def reset(self, email: str, code: str, password: str) -> bool:
        new_hash = password_hash(password)
        with self.engine.begin() as connection:
            row = connection.execute(select(users).where(users.c.email == email).with_for_update()).one_or_none()
            if not row or not compare_digest(digest(code), row.recovery):
                return False
            connection.execute(update(users).where(users.c.id == row.id).values(password=new_hash, recovery=""))
            connection.execute(delete(sessions).where(sessions.c.user_id == row.id))
        return True

    def credentials(self, user_id: UUID, password: str, new_password: str | None, active: str) -> str | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(users).where(users.c.id == user_id)).one()
        if not password_matches(password, row.password):
            raise ValueError("Current password is incorrect.")
        recovery = token_urlsafe(24) if new_password is None else None
        values = {"recovery": digest(recovery)} if recovery else {"password": password_hash(new_password)}
        with self.engine.begin() as connection:
            changed = connection.execute(update(users).where(
                users.c.id == user_id, users.c.password == row.password,
            ).values(**values))
            if changed.rowcount != 1:
                raise ValueError("Credentials changed. Retry the request.")
            if not recovery:
                connection.execute(delete(sessions).where(
                    sessions.c.user_id == user_id, sessions.c.token_digest != digest(active),
                ))
        return recovery

    def snapshot(self, user_id: UUID) -> dict:
        with self.engine.connect() as connection:
            row = connection.execute(select(workspaces).where(workspaces.c.user_id == user_id)).one()
        return {"version": row.version, **row.state}

    def patch(self, user_id: UUID, version: int, values: dict) -> dict:
        with self.engine.begin() as connection:
            row = connection.execute(select(workspaces).where(workspaces.c.user_id == user_id).with_for_update()).one()
            if row.version != version:
                raise WorkspaceConflict
            state = {**row.state, **values}
            self._validate_post_changes(row.state, state)
            if "assets" in values or "posts" in values:
                self._validate_new_media(connection, user_id, row.state, state)
            if 'posts' in values:
                approved_ids = {post["id"] for post in state["posts"] if post.get("approval") == "Approved"}
                revoked = [post["id"] for post in row.state["posts"]
                           if post.get("approval") == "Approved" and post["id"] not in approved_ids]
                self._clear_manual_approvals(connection, user_id, revoked)
                self.require_completed_checkpoint(connection, user_id, row.state, state)
                reconcile(connection, user_id, row.state, state)
            connection.execute(update(workspaces).where(workspaces.c.user_id == user_id).values(
                version=version + 1, state=state,
            ))
        return {"version": version + 1, **state}

    def remove_content(self, user_id: UUID, version: int, kind: str, ids: set[str], media_root: Path) -> dict:
        from app.database.writer import drafts

        files = []
        with self.engine.begin() as connection:
            row = connection.execute(select(workspaces).where(
                workspaces.c.user_id == user_id).with_for_update()).one()
            if row.version != version:
                raise WorkspaceConflict
            state = row.state
            affected = []
            if kind == "media":
                files = self._remove_media(connection, user_id, state, ids, affected)
            else:
                affected = [post for post in state["posts"] if post["id"] in ids]
                if len(affected) != len(ids) or any(post["status"] != "Draft" for post in affected):
                    raise ValueError("A selected item is no longer a draft. Check your selection.")
                if kind == "approval" and any(post.get("approval") != "Pending" for post in affected):
                    raise ValueError("A selected request is no longer pending. Check your selection.")
                if kind == "draft":
                    state["posts"] = [post for post in state["posts"] if post["id"] not in ids]
                    generated = [UUID(post["id"]) for post in affected if post.get("workflowId")]
                    if generated:
                        connection.execute(update(drafts).where(
                            drafts.c.workspace == str(user_id), drafts.c.id.in_(generated)
                        ).values(status="deleted"))

            self._withdraw_approvals(connection, user_id, state, affected)
            self._clear_manual_approvals(connection, user_id, [post["id"] for post in affected])
            connection.execute(update(workspaces).where(workspaces.c.user_id == user_id).values(
                version=version + 1, state=state,
            ))
        for identifier in files:
            try:
                (media_root / str(user_id) / str(identifier)).unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("Could not clean up removed workspace media.")
        return {"version": version + 1, **state}

    @staticmethod
    def _clear_manual_approvals(connection, user_id, ids):
        from app.services.publishing import manual_approvals

        if ids:
            connection.execute(delete(manual_approvals).where(
                manual_approvals.c.user_id == user_id, manual_approvals.c.post_id.in_(ids)))

    @staticmethod
    def _validate_new_media(connection, user_id, previous, state):
        def references(snapshot):
            ids = {item.get("id") for item in snapshot["assets"]}
            for post in snapshot["posts"]:
                ids.update(item.get("id") for item in (post.get("composer") or {}).get("media", []))
            return ids

        added = references(state) - references(previous)
        if added:
            owned = connection.scalars(select(media.c.id).where(media.c.user_id == user_id))
            if added - {str(identifier) for identifier in owned}:
                raise ValueError("A media file is unavailable. Remove it and try again.")

    @staticmethod
    def _remove_media(connection, user_id, state, ids, affected):
        if not ids <= {asset.get("id") for asset in state["assets"]}:
            raise ValueError("The selected media is no longer in your library.")
        state["assets"] = [asset for asset in state["assets"] if asset.get("id") not in ids]
        protected = set()
        for post in state["posts"]:
            composer = post.get("composer") or {}
            items = composer.get("media", [])
            attached = {item.get("id") for item in items} & ids
            if not attached:
                continue
            if post["status"] != "Draft":
                protected.update(attached)
                continue
            remaining = [item for item in items if item.get("id") not in ids]
            composer["media"] = remaining
            if composer.get("activeMedia") in ids:
                composer["activeMedia"] = remaining[0]["id"] if remaining else ""
            affected.append(post)
        identifiers = []
        for value in ids - protected:
            try:
                identifiers.append(UUID(value))
            except ValueError:
                continue  # Older library entries may be local artwork without an upload.
        if not identifiers:
            return []
        return connection.scalars(delete(media).where(
            media.c.user_id == user_id, media.c.id.in_(identifiers)
        ).returning(media.c.id)).all()

    @staticmethod
    def _withdraw_approvals(connection, user_id, state, affected):
        from app.services.automation import update_from_job

        runs = {UUID(post["workflowId"]) for post in affected if post.get("workflowId")}
        if runs:
            # A checkpoint covers the entire batch. Cancel it before any remaining draft can release it.
            pending = connection.execute(select(jobs.c.id, jobs.c.result).where(
                jobs.c.user_id == user_id, jobs.c.id.in_(runs),
                jobs.c.status.in_(("awaiting_approval", "needs_human_review")),
            ).with_for_update()).all()
            for run, result in pending:
                if result:
                    result.update(status="canceled", termination_reason="The draft or approval request was removed.")
                connection.execute(update(jobs).where(jobs.c.id == run).values(
                    status="canceled", control="cancel", result=result, updated_at=datetime.now(UTC)))
                update_from_job(connection, run, "canceled")
                affected.extend(post for post in state["posts"]
                                if post.get("workflowId") == str(run) and post["status"] == "Draft"
                                and post not in affected)
        for post in affected:
            post.pop("approval", None)
            if post.get("workflowId"):
                post.pop("reviewScore", None)
                post["reviewPassed"] = False

    def human_approve(self, user_id: UUID, post_id: str, media_root: Path | None = None) -> dict:
        with self.engine.begin() as connection:
            row = connection.execute(select(workspaces).where(workspaces.c.user_id == user_id).with_for_update()).one()
            posts = row.state["posts"]
            draft = next((post for post in posts if post["id"] == post_id), None)
            if draft and not draft.get("workflowId") and media_root is not None:
                from app.services.publishing import approve_manual_linkedin

                approve_manual_linkedin(connection, user_id, row.state, draft, media_root)
                connection.execute(update(workspaces).where(workspaces.c.user_id == user_id).values(
                    version=row.version + 1, state=row.state,
                ))
                return {"version": row.version + 1, **row.state}
            if not draft or not draft.get("workflowId") or not draft.get("reviewPassed") or draft["status"] != "Draft":
                raise ValueError("This draft needs a passing automated review first.")
            job = connection.execute(select(jobs).where(jobs.c.user_id == user_id,
                jobs.c.id == UUID(draft["workflowId"])).with_for_update()).mappings().one_or_none()
            if job and job["status"] == "canceled":
                raise ValueError("This workflow was canceled.")
            if job and job["status"] == "awaiting_approval":
                progress = job["progress"]
                required = set(progress.get("approval_drafts") or ())
                if post_id not in required:
                    raise ValueError("The draft does not belong to this approval checkpoint.")
                approved_ids = set(progress.get("approved_drafts") or ()) | {post_id}
                current = {post["id"]:post for post in posts
                           if post.get("workflowId") == draft["workflowId"] and post["id"] in required}
                if required <= approved_ids and required == set(current) and all(
                    post["status"] == "Draft" and post.get("reviewPassed") for post in current.values()
                ):
                    for post in current.values():
                        post["approval"] = "Approved"
                connection.execute(update(jobs).where(jobs.c.id == job["id"]).values(
                    progress={**progress, "approved_drafts": sorted(approved_ids)}, updated_at=datetime.now(UTC)))
            else:
                draft["approval"] = "Approved"
            connection.execute(update(workspaces).where(workspaces.c.user_id == user_id).values(
                version=row.version + 1, state=row.state,
            ))
            return {"version": row.version + 1, **row.state}

    @staticmethod
    def require_completed_checkpoint(connection, user_id, previous, state):
        old = {post["id"]: post for post in previous["posts"]}
        from app.services.publishing import check_manual_schedule

        scheduled = [post for post in state["posts"]
                     if post["status"] == "Scheduled" and post != old.get(post["id"])]
        for post in scheduled:
            check_manual_schedule(connection, user_id, state, post)
        run_ids = {UUID(post["workflowId"]) for post in scheduled if post.get("workflowId")}
        if run_ids and connection.scalar(select(jobs.c.id).where(jobs.c.user_id == user_id,
            jobs.c.id.in_(run_ids), jobs.c.status.in_(("awaiting_approval", "canceled"))).limit(1)):
            raise ValueError("Complete the workflow approval checkpoint before scheduling this draft.")

    @staticmethod
    def _validate_post_changes(previous: dict, state: dict) -> None:
        existing = {post["id"]: post for post in previous["posts"]}
        accounts = [account for account in state["accounts"] if account["enabled"]]
        for post in state["posts"]:
            old = existing.get(post["id"])
            if post == old:
                continue
            if old and old.get("workflowId") and post.get("workflowId") != old["workflowId"]:
                raise ValueError("Workflow draft provenance cannot be changed.")
            if post["status"] == "Published" and (not old or old["status"] != "Published"):
                raise ValueError("Live publishing is not implemented.")
            if post["status"] == "Scheduled":
                if not post["date"] or post.get("approval") == "Pending" or (
                    old and old.get("workflowId") and (old.get("approval") != "Approved" or post.get("approval") != "Approved")
                ):
                    raise ValueError("Scheduling requires a date and an approved workflow draft.")
                try:
                    zone = post.get("timezone") or preferences_for(state)["timezone"]
                    when = local_time(post["date"], zone)
                except (KeyError, ValueError, OverflowError) as error:
                    raise ValueError("Choose a valid future scheduling time and time zone.") from error
                unchanged = (old and old["status"] == "Scheduled" and old["date"] == post["date"]
                             and old.get("timezone") == post.get("timezone"))
                if when <= datetime.now(UTC) and not unchanged:
                    raise ValueError("Choose a future scheduling time.")
                platforms = post.get("selectedPlatforms") or [post["platform"]]
                if any(not any(account["platform"] == platform and account["permissions"]["schedule"]
                               for account in accounts) for platform in platforms):
                    raise ValueError("A selected platform is missing scheduling permission.")
            if old and old.get("workflowId"):
                before, after = old.get("composer") or {}, post.get("composer") or {}
                transformed = any(old.get(key) != post.get(key) for key in ("title", "body", "platform", "selectedPlatforms"))
                transformed = transformed or any(before.get(key) != after.get(key) for key in ("media", "poll", "cta"))
                if transformed:
                    if post["status"] != "Draft":
                        raise ValueError("Edited workflow content must be saved as a draft for review.")
                    post["approval"] = "Pending"
                    post.pop("reviewScore", None)
                    post["reviewPassed"] = False
                elif old.get("approval") != post.get("approval"):
                    # Users can request another review. They cannot bypass a backend review decision.
                    if post.get("approval") != "Pending":
                        raise ValueError("Run workflow review to approve an agent draft.")
                if not transformed and (old.get("reviewScore") != post.get("reviewScore") or old.get("reviewPassed") != post.get("reviewPassed")):
                    raise ValueError("Only the Review Agent can change a review score.")
            elif post.get("workflowId") or post.get("reviewPassed") or post.get("reviewScore") is not None:
                raise ValueError("Only the workflow service can create agent draft provenance.")
            elif old and old.get("approval") == "Approved" and old["platform"] == "LinkedIn":
                before, after = old.get("composer") or {}, post.get("composer") or {}
                changed = any(old.get(key) != post.get(key) for key in ("title", "body", "platform", "selectedPlatforms"))
                if changed or before.get("media") != after.get("media"):
                    if post["status"] != "Draft":
                        raise ValueError("Review the edited LinkedIn draft before scheduling.")
                    post["approval"] = "Pending"
