from hmac import compare_digest
from os import getenv
from secrets import token_urlsafe
from time import time
import json
import re
from pathlib import Path
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from authlib.integrations.httpx_client import OAuth2Client
from sqlalchemy import delete, select
import httpx
from app.integrations.publishing import ADAPTERS

from app.api.workspace import require_user, store
from app.database.workspace import WorkspaceStore, history_removals, media, workspaces
from app.services.publishing import cipher, connections, deliveries, finish, load_token, store_connection
from app.services.scheduling import entries

router = APIRouter(prefix="/api/v1/publishing", tags=["publishing"])


@router.get("")
def results(history: bool = False, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    query = select(deliveries).where(deliveries.c.user_id == user)
    if history:
        query = query.where(~select(history_removals.c.item_id).where(
            history_removals.c.user_id == user, history_removals.c.kind == "delivery",
            history_removals.c.item_id == deliveries.c.post_id,
            history_removals.c.account_id == deliveries.c.account_id,
        ).exists())
    with database.engine.connect() as connection:
        rows = connection.execute(query.order_by(deliveries.c.updated_at.desc()).limit(250)).mappings()
        linked = connection.scalars(select(connections.c.account_id).where(connections.c.user_id == user)).all()
        return {"deliveries": [dict(row) for row in rows], "connected_profiles": linked}


@router.delete("/connections/{account_id}", status_code=204)
def disconnect(account_id: str, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.begin() as connection:
        connection.execute(select(workspaces.c.user_id).where(workspaces.c.user_id == user).with_for_update())
        connection.execute(delete(connections).where(connections.c.user_id == user,
                                                     connections.c.account_id == account_id))


@router.get("/media/{ticket}")
def publishing_media(ticket: str, request: Request, database: WorkspaceStore = Depends(store)):
    try:
        if len(ticket) > 1000:
            raise ValueError
        payload = json.loads(cipher().decrypt(ticket.encode(), ttl=900))
        if payload["purpose"] != "instagram_image":
            raise ValueError
        user = UUID(payload["user"])
        identifier = UUID(payload["id"])
    except (KeyError, InvalidToken, ValueError):
        raise HTTPException(404, "Image unavailable.") from None
    with database.engine.connect() as connection:
        found = connection.scalar(select(media.c.id).where(media.c.id == identifier, media.c.user_id == user))
    path = Path(request.app.state.media_root) / str(user) / str(identifier)
    if not found or not path.is_file():
        raise HTTPException(404, "Image unavailable.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


X_SCOPE = "tweet.read tweet.write users.read media.write offline.access"
X_STATE_COOKIE = "socialagent_x_oauth"


def x_client(verifier_redirect):
    client_id = getenv("PUBLISH_X_CLIENT_ID")
    if not client_id:
        raise HTTPException(503, "X OAuth is awaiting application configuration.")
    return OAuth2Client(client_id, getenv("PUBLISH_X_CLIENT_SECRET"), scope=X_SCOPE,
                        redirect_uri=verifier_redirect, code_challenge_method="S256", timeout=15)


def callback_url(request):
    return str(request.url_for("x_oauth_callback"))


@router.post("/x/{account_id}/authorize")
def authorize_x(account_id: str, request: Request, response: Response,
                user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    with database.engine.connect() as connection:
        workspace = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
    if not any(profile["id"] == account_id and profile["platform"] == "X (Twitter)" for profile in workspace["accounts"]):
        raise HTTPException(404, "X workspace profile not found.")
    csrf = token_urlsafe(32)
    verifier = token_urlsafe(64)
    try:
        with x_client(callback_url(request)) as client:
            url, _ = client.create_authorization_url("https://x.com/i/oauth2/authorize", state=csrf, code_verifier=verifier)
        ticket = cipher().encrypt(json.dumps({"purpose": "x_oauth", "user": str(user), "account": account_id,
                                             "state": csrf, "verifier": verifier}).encode()).decode()
    except (KeyError, ValueError):
        raise HTTPException(503, "Publishing encryption is awaiting server configuration.") from None
    response.set_cookie(X_STATE_COOKIE, ticket, max_age=600, httponly=True,
                        secure=request.url.scheme == "https", samesite="lax")
    return {"url": url}


@router.get("/x/callback", name="x_oauth_callback")
def x_callback(request: Request, database: WorkspaceStore = Depends(store)):
    from app.api.workspace import COOKIE

    result = RedirectResponse("/dashboard/accounts?connection=failed", status_code=303)
    result.delete_cookie(X_STATE_COOKIE)
    try:
        ticket = json.loads(cipher().decrypt(request.cookies.get(X_STATE_COOKIE, "").encode(), ttl=600))
        session = database.current(request.cookies.get(COOKIE))
        # The workspace cookie is SameSite=Strict. Validate it through a same-origin completion step.
        if ticket["purpose"] != "x_oauth" or ticket["state"] != request.query_params.get("state"):
            return result
        if session and session["id"] != ticket["user"]:
            return result
        code = request.query_params["code"]
        if not session:
            payload = cipher().encrypt(json.dumps({**ticket, "purpose": "x_complete", "code": code}).encode()).decode()
            result = RedirectResponse("/dashboard/accounts?connection=complete", status_code=303)
            result.set_cookie(X_STATE_COOKIE, payload, max_age=120, httponly=True,
                              secure=request.url.scheme == "https", samesite="strict")
            return result
        connect_x(database, ticket, code, callback_url(request))
        result.headers["location"] = "/dashboard/accounts?connection=success"
    except Exception:
        return result
    return result


def connect_x(database, ticket, code, redirect):
    with x_client(redirect) as client:
        token = client.fetch_token("https://api.x.com/2/oauth2/token", code=code, code_verifier=ticket["verifier"])
        response = client.get("https://api.x.com/2/users/me")
        response.raise_for_status()
        token["account"] = response.json()["data"]["id"]
    user = UUID(ticket["user"])
    with database.engine.begin() as connection:
        workspace = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user).with_for_update())
        if not any(profile["id"] == ticket["account"] and profile["platform"] == "X (Twitter)"
                   for profile in workspace["accounts"]):
            raise ValueError("Workspace profile no longer exists.")
        store_connection(connection, user, ticket["account"], "X (Twitter)", token)


@router.post("/x/complete")
def complete_x(request: Request, response: Response,
               user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    response.delete_cookie(X_STATE_COOKIE)
    try:
        ticket = json.loads(cipher().decrypt(request.cookies.get(X_STATE_COOKIE, "").encode(), ttl=120))
        if ticket["purpose"] != "x_complete" or ticket["user"] != str(user):
            raise ValueError
        connect_x(database, ticket, ticket["code"], callback_url(request))
    except Exception:
        raise HTTPException(400, "X did not authorize this connection. Start the connection again.") from None
    return {"ok": True}



LINKEDIN_COOKIE = "socialagent_linkedin_oauth"
LINKEDIN_SCOPE = "openid profile"


def linkedin_client(scope=LINKEDIN_SCOPE):
    client_id = getenv("PUBLISH_LINKEDIN_CLIENT_ID")
    secret = getenv("PUBLISH_LINKEDIN_CLIENT_SECRET")
    redirect = getenv("PUBLISH_LINKEDIN_REDIRECT_URI")
    if not (client_id and secret and redirect):
        raise HTTPException(503, "LinkedIn OAuth is awaiting server configuration.")
    return OAuth2Client(client_id, secret, scope=scope, redirect_uri=redirect,
                        token_endpoint_auth_method="client_secret_post", timeout=15)


def linkedin_profile(database, user, account_id, *, connection=None):
    query = select(workspaces.c.state).where(workspaces.c.user_id == user)
    if connection is None:
        with database.engine.connect() as reader:
            workspace = reader.scalar(query)
    else:
        workspace = connection.scalar(query.with_for_update())
    if not workspace or not any(item["id"] == account_id and item["platform"] == "LinkedIn"
                                for item in workspace["accounts"]):
        raise HTTPException(404, "LinkedIn workspace profile not found.")


def linkedin_ticket(response, request, ticket, seconds, samesite):
    response.set_cookie(LINKEDIN_COOKIE, cipher().encrypt(json.dumps(ticket).encode()).decode(),
                        max_age=seconds, httponly=True, secure=request.url.scheme == "https",
                        samesite=samesite)
    response.headers["Cache-Control"] = "no-store"


@router.post("/linkedin/{account_id}/authorize")
def authorize_linkedin(account_id: str, request: Request, response: Response, publishing: bool = False,
                       user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    linkedin_profile(database, user, account_id)
    state = token_urlsafe(32)
    scope = f"{LINKEDIN_SCOPE} w_member_social" if publishing else LINKEDIN_SCOPE
    with linkedin_client(scope) as client:
        url, _ = client.create_authorization_url("https://www.linkedin.com/oauth/v2/authorization", state=state)
    try:
        linkedin_ticket(response, request, {"purpose": "authorize", "user": str(user),
                                          "account": account_id, "state": state, "scope": scope}, 600, "lax")
    except (KeyError, ValueError):
        raise HTTPException(503, "Publishing encryption is awaiting server configuration.") from None
    return {"url": url}


@router.get("/linkedin/callback")
def linkedin_callback(request: Request):
    response = RedirectResponse("/dashboard/accounts?linkedin=failed", status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    try:
        ticket = json.loads(cipher().decrypt(request.cookies.get(LINKEDIN_COOKIE, "").encode(), ttl=600))
        code = request.query_params["code"]
        if ("error" not in request.query_params and ticket["purpose"] == "authorize"
                and compare_digest(ticket["state"], request.query_params.get("state", "")) and 0 < len(code) <= 2048):
            linkedin_ticket(response, request, {**ticket, "purpose": "complete", "code": code}, 120, "strict")
            response.headers["location"] = "/dashboard/accounts?linkedin=complete"
            return response
    except (KeyError, InvalidToken, ValueError, TypeError):
        pass
    response.delete_cookie(LINKEDIN_COOKIE)
    return response


@router.post("/linkedin/complete")
def complete_linkedin(request: Request, response: Response,
                      user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    response.delete_cookie(LINKEDIN_COOKIE)
    response.headers["Cache-Control"] = "no-store"
    try:
        ticket = json.loads(cipher().decrypt(request.cookies.get(LINKEDIN_COOKIE, "").encode(), ttl=120))
        if ticket["purpose"] != "complete" or ticket["user"] != str(user):
            raise ValueError
        linkedin_profile(database, user, ticket["account"])
        with linkedin_client() as oauth, httpx.Client(timeout=15, follow_redirects=False) as client:
            exchange = client.post("https://www.linkedin.com/oauth/v2/accessToken", data={
                "grant_type": "authorization_code", "code": ticket["code"],
                "redirect_uri": oauth.redirect_uri, "client_id": oauth.client_id,
                "client_secret": oauth.client_secret,
            })
            exchange.raise_for_status()
            grant = exchange.json()
            requested_scopes = set(ticket.get("scope", LINKEDIN_SCOPE).split())
            granted_scopes = set(grant.get("scope", " ".join(requested_scopes)).replace(",", " ").split())
            if not requested_scopes <= granted_scopes:
                raise ValueError
            result = client.get("https://api.linkedin.com/v2/userinfo",
                                headers={"Authorization": f"Bearer {grant['access_token']}"})
            result.raise_for_status()
            profile = result.json()
        member = profile["sub"]
        if not isinstance(member, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", member):
            raise ValueError
        token = {"access_token": grant["access_token"], "expires_at": time() + int(grant["expires_in"]),
                 "scope": " ".join(sorted(requested_scopes)), "account": f"urn:li:person:{member}",
                 "personal_oauth": True}
        with database.engine.begin() as connection:
            linkedin_profile(database, user, ticket["account"], connection=connection)
            existing = connection.scalar(select(connections.c.secret).where(
                connections.c.user_id == user, connections.c.account_id == ticket["account"]
            ).with_for_update())
            if existing and json.loads(cipher().decrypt(existing.encode()))["account"] != token["account"]:
                raise ValueError
            store_connection(connection, user, ticket["account"], "LinkedIn", token)
    except (KeyError, InvalidToken, ValueError, TypeError, httpx.HTTPError):
        response.status_code = 400
        return {"detail": "LinkedIn could not verify this connection. Start the connection again."}
    return {"ok": True, "name": profile.get("name"), "publishing_scope": "w_member_social" in requested_scopes}


@router.post("/results/{post_id}/{account_id}/verify")
def verify_result(post_id: str, account_id: str, user: UUID = Depends(require_user),
                  database: WorkspaceStore = Depends(store)):
    identity = (deliveries.c.user_id == user, deliveries.c.post_id == post_id, deliveries.c.account_id == account_id)
    try:
        with database.engine.begin() as conn:
            row = conn.execute(select(deliveries).where(*identity)).mappings().one_or_none()
            credential = conn.execute(select(connections).where(connections.c.user_id == user,
                connections.c.account_id == account_id)).mappings().one_or_none()
            if not row or row["status"] != "uncertain" or not row["external_id"] or not credential:
                raise HTTPException(409, "An uncertain delivery with a provider ID and connection is required.")
            if credential["platform"] != row["platform"]:
                raise HTTPException(409, "Reconnect the original provider account.")
            token = load_token(conn, credential)
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            adapter = ADAPTERS[row["platform"]](client, token["access_token"], token["account"])
            url = adapter.verify(row["external_id"])
        with database.engine.begin() as conn:
            conn.execute(select(workspaces.c.user_id).where(workspaces.c.user_id == user).with_for_update())
            current = conn.execute(select(deliveries).where(*identity)).mappings().one_or_none()
            if current and current["status"] == "uncertain" and current["external_id"] == row["external_id"]:
                entry = conn.execute(select(entries).where(entries.c.user_id == user, entries.c.post_id == post_id,
                    entries.c.account_id == account_id)).mappings().one()
                finish(conn, entry, "published", identifier=row["external_id"], url=url)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(409, "The provider has not confirmed publication. Verify the post on the platform.") from None
    return {"status": "published"}
