from datetime import UTC, datetime, timedelta
import os
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import insert, select, update

from app.database import workspace
from app.database.research import research_engine
from app.integrations.publishing import DeliveryError, X
from app.services import publishing, scheduling


def test_local_publisher_lifetime(monkeypatch):
    from threading import Event, enumerate as threads
    from app.workers import scheduling as worker

    called = Event()

    def dispatch(*, local_only, inline):
        assert local_only and inline
        called.set()

    monkeypatch.setattr(worker, "dispatch_due", dispatch)
    with worker.local_publisher():
        assert called.wait(2)
        publisher = next(thread for thread in threads() if thread.name == "linkedin-publisher")
    assert not publisher.is_alive()


def test_provider_rate_limit_and_ambiguous_create():
    for code, retry, uncertain in [(429, 121, False), (503, None, True)]:
        def respond(request):
            return httpx.Response(code, headers={"Retry-After": "121"})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with pytest.raises(DeliveryError) as result:
                X(client, "fake", "123").create("Test post", None)
        assert result.value.retry_after == retry
        assert result.value.uncertain is uncertain


@pytest.mark.parametrize("case,expected", [
    ("success", "published"), ("timeout", "uncertain"), ("missing_scope", "failed"),
    ("expired", "failed"), ("image", "failed"), ("cancelled", None), ("emergency_stop", None), ("worker_lost", "uncertain"),
    ("unapproved", None), ("linkedin_connection_test", "failed"),
])
def test_due_job_with_mock_provider(case, expected, tmp_path, monkeypatch):
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    monkeypatch.setenv("PUBLISHING_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = research_engine(url)
    due = (datetime.now(UTC) - timedelta(minutes=1)).replace(second=0, microsecond=0)
    try:
        with engine.begin() as connection:
            workspace.metadata.create_all(connection)
            scheduling.metadata.create_all(connection)
        owner, _ = workspace.WorkspaceStore(engine).register(f"{uuid4()}@example.test", "Publisher", "Test", "test-pass-12")
        user = UUID(owner["id"])
        platform = "LinkedIn" if case == "linkedin_connection_test" else "X (Twitter)"
        account = {"id": "test-profile", "platform": platform, "enabled": True,
                   "permissions": {"post": True, "schedule": True}}
        post = {"id": "test-post", "title": "Test", "platform": account["platform"], "body": "Test only.",
                "date": due.isoformat(), "timezone": "UTC", "status": "Scheduled", "approval": "Approved",
                "workflowId": "mock-workflow", "reviewPassed": True}
        if case == "unapproved":
            post["approval"] = "Pending"
        if case == "image":
            post["composer"] = {"media": [{"id": str(uuid4()), "kind": "image"}]}
        state = {**workspace.initial_state(), "posts": [post], "accounts": [account], "automaticPublishing": case != "emergency_stop"}
        with engine.begin() as connection:
            connection.execute(update(workspace.workspaces).where(workspace.workspaces.c.user_id == user).values(state=state))
            status = {"cancelled": "cancelled", "worker_lost": "publishing"}.get(case, "awaiting_publisher")
            connection.execute(insert(scheduling.entries).values(
                user_id=user, post_id=post["id"], account_id=account["id"], due_at=due, platform=account["platform"],
                timezone="UTC", method="automatic", status=status))
            if case == "worker_lost":
                connection.execute(insert(publishing.deliveries).values(
                    user_id=user, post_id=post["id"], account_id=account["id"], platform=account["platform"],
                    attempts=1, updated_at=due - timedelta(hours=1), status="publishing"))
            token = {"account": "123", "access_token": "mock-secret",
                     "scope": "tweet.read tweet.write users.read" if case != "missing_scope" else "tweet.read"}
            if case == "linkedin_connection_test":
                token.update(account="urn:li:person:mock", scope="openid profile w_member_social", personal_oauth=True)
            if case == "expired":
                token["expires_at"] = 1
            publishing.store_connection(connection, user, account["id"], account["platform"], token)
            encrypted = connection.scalar(select(publishing.connections.c.secret).where(publishing.connections.c.user_id == user))
            assert "mock-secret" not in encrypted
        requests = []

        def respond(request):
            requests.append(request.method)
            assert request.url.host == "api.x.com"
            if request.method == "POST":
                if case == "timeout":
                    raise httpx.ReadTimeout("simulated timeout")
                return httpx.Response(201, json={"data": {"id": "323"}})
            return httpx.Response(200, json={"data": {"id": "323"}})

        transport = httpx.MockTransport(respond)
        for _ in range(2):
            publishing.deliver(engine, user, post["id"], account["id"], due, tmp_path, transport=transport)
        with engine.connect() as connection:
            result = connection.execute(select(publishing.deliveries).where(
                publishing.deliveries.c.user_id == user)).mappings().one_or_none()
            if expected is None:
                assert result is None
            else:
                assert result["status"] == expected
            if case == "linkedin_connection_test":
                assert result["error"] == "Personal LinkedIn OAuth is in connection testing mode."
            if case == "success":
                assert result["external_id"] == "323"
                assert result["post_url"] == "https://x.com/i/web/status/323"
                data = connection.scalar(select(workspace.workspaces.c.state).where(workspace.workspaces.c.user_id == user))
                assert data["posts"][0]["status"] == "Published"
        assert requests == {"success": ["POST", "GET"], "timeout": ["POST"]}.get(case, [])
    finally:
        engine.dispose()


@pytest.mark.parametrize("case", ["approved", "no_human", "changed_image", "changed_body", "wrong_profile", "read_only"])
def test_personal_linkedin_worker(case, tmp_path, monkeypatch):
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image
    from app.workers import scheduling as worker

    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    monkeypatch.setenv("APP_DATABASE_URL", url)
    monkeypatch.setenv("APP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setenv("PUBLISHING_ENABLED", "1")
    monkeypatch.setenv("PUBLISHING_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = research_engine(url)
    owner, _ = workspace.WorkspaceStore(engine).register(f"{uuid4()}@example.test", "Publisher", "Test", "test-pass-12")
    user, run, media_id = UUID(owner["id"]), uuid4(), uuid4()
    due = datetime.now(UTC) - timedelta(minutes=1)
    account = {"id": "test-member", "platform": "LinkedIn", "enabled": True,
               "permissions": {"post": True, "schedule": True}}
    body = "Approved post."
    post = {"id": str(uuid4()), "platform": "LinkedIn", "body": body, "date": due.isoformat(),
            "timezone": "UTC", "status": "Scheduled", "approval": "Approved", "reviewPassed": True,
            "workflowId": str(run), "composer": {"media": [{"id": str(media_id), "kind": "image"}]}}
    stream = BytesIO()
    Image.new("RGB", (200, 200), "blue").save(stream, format="JPEG")
    data = stream.getvalue()
    (tmp_path / str(user)).mkdir()
    (tmp_path / str(user) / str(media_id)).write_bytes(data)
    attachment = {"post_id": post["id"], "publish_text": body, "path": sha256(data).hexdigest() + ".jpg"}
    if case == "changed_image":
        attachment["path"] = "0" * 64 + ".jpg"
    if case == "changed_body":
        post["body"] = "Edited after approval."
    tasks = [{"stage": stage, "status": "succeeded", "output": output} for stage, output in (
        ("writing", {"content": {"drafts": [{"id": post["id"], "publish_text": body}]}}),
        ("images", {"attached": [attachment]}), ("review", {"approved": True}))]
    state = {**workspace.initial_state(), "posts": [post], "accounts": [account], "automaticPublishing": True}
    with engine.begin() as connection:
        connection.execute(update(workspace.workspaces).where(workspace.workspaces.c.user_id == user).values(state=state))
        connection.execute(insert(workspace.jobs).values(
            id=run, user_id=user, created_at=due, updated_at=due, status="succeeded", control="auto", brief={},
            progress={"approved_drafts": [] if case == "no_human" else [post["id"]]}, result={"tasks": tasks}))
        connection.execute(insert(workspace.media).values(id=media_id, user_id=user, name="image.jpg",
                                                         mime="image/jpeg", size=len(data)))
        connection.execute(insert(scheduling.entries).values(
            user_id=user, post_id=post["id"], account_id=account["id"], due_at=due, platform="LinkedIn",
            timezone="UTC", method="manual", status="scheduled"))
        publishing.store_connection(connection, user, account["id"], "LinkedIn", {
            "personal_oauth": True, "access_token": "mock", "account": "urn:li:person:mock",
            "scope": "openid profile" if case == "read_only" else "openid profile w_member_social",
            "expires_at": (due + timedelta(days=1)).timestamp()})
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/v2/userinfo":
            return httpx.Response(200, json={"sub": "other" if case == "wrong_profile" else "mock"})
        if request.url.path == "/rest/images":
            return httpx.Response(200, json={"value": {"image": "urn:li:image:mock",
                                                       "uploadUrl": "https://www.linkedin.com/upload"}})
        if request.url.path == "/upload":
            assert request.content == data
            return httpx.Response(201)
        assert request.url.path == "/rest/posts" and request.method == "POST"
        import json
        payload = json.loads(request.content)
        assert payload["commentary"] == body and payload["content"]["media"]["id"] == "urn:li:image:mock"
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:123"})

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(worker, "deliver", lambda *args: publishing.deliver(*args, transport=transport))
    key = (str(user), post["id"], account["id"], due.isoformat())
    if case == "approved":
        # An API-started worker should deliver only the eligible LinkedIn post, once.
        worker.dispatch_due(local_only=True, inline=True)
        worker.dispatch_due(local_only=True, inline=True)
    else:
        worker.prepare_due(*key)
        worker.publish_due(*key)
        worker.publish_due(*key)
    with engine.connect() as connection:
        result = connection.execute(select(publishing.deliveries).where(
            publishing.deliveries.c.user_id == user)).mappings().one()
        assert result["status"] == ("published" if case == "approved" else "failed")
        if case == "approved":
            assert result["post_url"] == "https://www.linkedin.com/feed/update/urn:li:share:123/"
            assert requests == ["/v2/userinfo", "/rest/images", "/upload", "/rest/posts"]
        else:
            assert "/rest/posts" not in requests
    engine.dispose()


@pytest.mark.parametrize("platform,account,expected_id", [
    ("LinkedIn", "urn:li:person:mock", "urn:li:share:123"),
    ("Facebook", "123", "123_456"),
    ("Instagram", "123", "456"),
])
def test_official_adapters_create_and_verify(platform, account, expected_id):
    from app.integrations.publishing import ADAPTERS, ImageAsset

    seen = []
    def respond(request):
        seen.append((request.method, request.url.path))
        if platform == "LinkedIn":
            if request.method == "POST":
                return httpx.Response(201, headers={"x-restli-id": expected_id})
            return httpx.Response(200, json={"id": expected_id, "lifecycleState": "PUBLISHED"})
        if platform == "Facebook":
            if request.method == "POST":
                return httpx.Response(200, json={"id": expected_id})
            return httpx.Response(200, json={"id": expected_id, "is_published": True,
                                            "permalink_url": "https://www.facebook.com/123/posts/456"})
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "container"})
        if request.url.path.endswith("/container"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if request.url.path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": expected_id})
        return httpx.Response(200, json={"id": expected_id, "timestamp": "2027-01-01T10:00:00+0000",
                                         "permalink": "https://www.instagram.com/p/mock/"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = ADAPTERS[platform](client, "mock-secret", account)
        image = ImageAsset(b"mock", "image/jpeg", "https://example.test/image.jpg") if platform == "Instagram" else None
        identifier = adapter.create("Test post", image)
        assert identifier == expected_id
        assert adapter.verify(identifier).startswith("https://")
    assert seen[-1][0] == "GET"


@pytest.mark.parametrize("case", ["ten_images", "changed_order", "changed_bytes", "failed_upload", "too_many"])
def test_manual_linkedin_images(case, tmp_path, monkeypatch):
    from io import BytesIO
    import json
    from PIL import Image

    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    monkeypatch.setenv("PUBLISHING_ENABLED", "1")
    monkeypatch.setenv("PUBLISHING_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = research_engine(url)
    store = workspace.WorkspaceStore(engine)
    owner, _ = store.register(f"{uuid4()}@example.test", "Publisher", "Test", "test-pass-12")
    user = UUID(owner["id"])
    account = {"id": "test-member", "platform": "LinkedIn", "enabled": True,
               "permissions": {"post": True, "schedule": True}}
    post = {"id": str(uuid4()), "platform": "LinkedIn", "title": "Opening line", "body": "The full story.",
            "date": "", "timezone": "UTC", "status": "Draft", "approval": "Pending", "composer": {"media": []}}
    folder = tmp_path / str(user)
    folder.mkdir()
    originals = []
    with engine.begin() as connection:
        publishing.store_connection(connection, user, account["id"], "LinkedIn", {
            "personal_oauth": True, "access_token": "mock", "account": "urn:li:person:mock",
            "scope": "openid profile w_member_social"})
        for index in range(21 if case == "too_many" else 10):
            stream = BytesIO()
            Image.new("RGB", (200, 200), (index, 0, 0)).save(stream, format="PNG")
            data = stream.getvalue()
            originals.append(data)
            media_id = uuid4()
            (folder / str(media_id)).write_bytes(data)
            connection.execute(insert(workspace.media).values(id=media_id, user_id=user, name="image.png",
                                                             mime="image/png", size=len(data)))
            post["composer"]["media"].append({"id": str(media_id), "kind": "image"})
    state = store.patch(user, store.snapshot(user)["version"], {
        "posts": [post], "accounts": [account], "automaticPublishing": True})
    due = datetime.now(UTC) + timedelta(hours=1)
    scheduled = dict(post, date=due.isoformat(), status="Scheduled", approval="Approved")
    with pytest.raises(ValueError, match="Approve this LinkedIn draft"):
        store.patch(user, state["version"], {"posts": [scheduled]})
    if case == "too_many":
        with pytest.raises(ValueError, match="up to 20"):
            store.human_approve(user, post["id"], tmp_path)
        engine.dispose()
        return
    state = store.human_approve(user, post["id"], tmp_path)
    assert state["posts"][0]["approval"] == "Approved"
    if case == "changed_order":
        post["composer"]["media"].reverse()
        edited = store.patch(user, state["version"], {"posts": [dict(post, approval="Approved")]})
        assert edited["posts"][0]["approval"] == "Pending"
        engine.dispose()
        return
    store.patch(user, state["version"], {"posts": [scheduled]})
    if case == "changed_bytes":
        (folder / post["composer"]["media"][0]["id"]).write_bytes(originals[1])
    due = datetime.now(UTC) - timedelta(minutes=1)
    scheduled["date"] = due.isoformat()
    with engine.begin() as connection:
        connection.execute(update(workspace.workspaces).where(workspace.workspaces.c.user_id == user)
                           .values(state={**state, "posts": [scheduled]}))
        connection.execute(update(scheduling.entries).where(scheduling.entries.c.user_id == user)
                           .values(due_at=due, status="awaiting_publisher"))
    uploads, published = [], []

    def respond(request):
        if request.url.path == "/v2/userinfo":
            return httpx.Response(200, json={"sub": "mock"})
        if request.url.path == "/rest/images":
            index = len(uploads)
            return httpx.Response(200, json={"value": {"image": f"urn:li:image:{index}",
                                                       "uploadUrl": f"https://www.linkedin.com/upload/{index}"}})
        if request.url.path.startswith("/upload/"):
            uploads.append(request.content)
            return httpx.Response(400 if case == "failed_upload" and len(uploads) == 3 else 201)
        assert request.url.path == "/rest/posts" and request.method == "POST"
        published.append(json.loads(request.content))
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:123"})

    for _ in range(2):
        publishing.deliver(engine, user, post["id"], account["id"], due, tmp_path,
                           transport=httpx.MockTransport(respond))
    if case == "ten_images":
        assert uploads == originals
        assert len(published) == 1
        assert published[0]["commentary"] == "Opening line\n\nThe full story."
        assert published[0]["content"]["multiImage"]["images"] == [
            {"id": f"urn:li:image:{index}"} for index in range(10)]
    else:
        assert not published
        assert uploads == (originals[:3] if case == "failed_upload" else [])
    engine.dispose()
