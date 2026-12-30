from datetime import UTC, date, datetime, timedelta
import os
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
import pytest
import httpx
from sqlalchemy import select, update
from app.database.workspace import workspaces
from app.services.analytics import collect_one
from app.services.publishing import deliver
from app.services.scheduling import entries
from app.workers.scheduling import prepare_due
from cryptography.fernet import Fernet
from app.services.publishing import store_connection

from app.agents.scheduling import scheduling_worker
from app.agents.supervisor import Supervisor
from app.main import create_app
from app.schemas.review import PostReview, ReviewPolicy, ReviewReport, ReviewScores
from app.schemas.supervisor import ResearchOutput, ReviewOutput, Stage
from app.services.automation import RuleConfig, materialize, next_time
from app.workers.automation import execute_occurrence
from test_images import writer


def config(**overrides):
    return RuleConfig.model_validate({**{"name":"Engineering posts","goal":"Draft an engineering post",
        "platform":"linkedin","account_id":"profile","images":False,"timezone":"UTC","start_time":"08:00"},**overrides})


def test_recurring_rule_respects_workspace_human_approval():
    from app.services.workflow_jobs import requires_human

    state = {"preferences": {"rules": [{"action": "approvals", "enabled": True}]}}
    assert requires_human(state, config(mode="automatic"))
    assert requires_human(state, config(mode="manual"))
    state["preferences"]["rules"][0]["enabled"] = False
    assert requires_human(state, config(mode="manual"))


def test_next_times_and_daylight_saving():
    start = datetime(2027, 1, 31, 9, tzinfo=UTC)
    assert next_time(config(frequency="monthly", month_day=31), start, start.date()) == datetime(2027, 2, 28, 8, tzinfo=UTC)
    assert next_time(config(frequency="custom", interval_days=3), start, start.date()) == datetime(2027, 2, 3, 8, tzinfo=UTC)
    assert next_time(config(frequency="weekly", weekdays=[0]), start, start.date()) == datetime(2027, 2, 1, 8, tzinfo=UTC)
    daylight = datetime(2027, 3, 14, 0, tzinfo=UTC)
    assert next_time(config(timezone="America/New_York", start_time="02:30"), daylight,
                     date(2027, 3, 14)) == datetime(2027, 3, 15, 6, 30, tzinfo=UTC)


def register(client):
    response=client.post("/api/v1/auth/register",json={"email":f"{uuid4()}@example.test","firstName":"Automation",
        "lastName":"Test","password":"test-only-password"})
    assert response.status_code == 201
    return response.json()["account"]


def test_rejected_writer_preview_cannot_be_approved_or_scheduled(tmp_path):
    from app.agents.writer import DraftNeedsReview

    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database.")

    def rejected(ctx):
        result = writer(ctx)
        result.content.plan = result.content.plan.model_copy(update={"platform": "linkedin"})
        raise DraftNeedsReview(result, ["Verify the claim."])

    def factory(user, state, stack):
        uri = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
        return Supervisor({Stage.RESEARCH: lambda ctx: ResearchOutput(findings=["Evidence"]),
                           Stage.WRITING: rejected}, checkpoint_url=uri, checkpoint_owner=str(user))

    app = create_app(database_url=url, workflow_factory=factory, media_root=tmp_path)
    with TestClient(app) as client:
        register(client)
        profile = {"id":"profile","platform":"LinkedIn","enabled":True,"username":"test","displayName":"Test",
                   "permissions":{"post":True,"schedule":True,"analytics":True}}
        assert client.patch("/api/v1/workspace",json={"version":0,"accounts":[profile]}).status_code == 200
        rule = client.post("/api/v1/automation/rules",json=config().model_dump()).json()["id"]
        assert client.post(f"/api/v1/automation/rules/{rule}/activate").status_code == 200
        run = UUID(client.post(f"/api/v1/automation/rules/{rule}/trigger").json()["id"])
        execute_occurrence(app.state.workspace.engine, run, factory, tmp_path, tmp_path)
        post, = client.get("/api/v1/workspace").json()["posts"]
        assert post["status"] == "Draft" and post["approval"] == "Pending" and not post["reviewPassed"]
        assert client.post(f"/api/v1/workspace/posts/{post['id']}/approve").status_code == 409
        assert client.get("/api/v1/scheduling").json()["entries"] == []
        assert client.get(f"/api/v1/workflows/{run}").json()["status"] == "needs_human_review"
        assert client.post(f"/api/v1/automation/rules/{rule}/pause").status_code == 200


def test_recurring_run_approval_duplicate_and_websocket(tmp_path, monkeypatch):
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database.")
    stages = []

    def research(ctx):
        stages.append("research")
        return ResearchOutput(findings=["Use examples."])

    def write(ctx):
        stages.append("writing")
        output = writer(ctx)
        output.content.plan = output.content.plan.model_copy(update={"platform":"linkedin"})
        return output

    def review(ctx):
        stages.append("review")
        batch = ctx.previous_outputs[Stage.WRITING].content
        scores = ReviewScores(**dict.fromkeys(ReviewScores.model_fields,90))
        return ReviewOutput(approved=True, feedback="Passed", report=ReviewReport(workflow_id=ctx.run_id,
            attempt=ctx.attempt, status="passed", policy=ReviewPolicy(), posts=[
                PostReview(post_id=d.id,status="passed",scores=scores,points={},total=90,issues=[],feedback="Passed")
                for d in batch.drafts
            ]))

    def factory(user, state, stack):
        uri = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
        return Supervisor({Stage.RESEARCH:research, Stage.WRITING:write, Stage.REVIEW:review,
                           Stage.SCHEDULING:scheduling_worker(state)}, checkpoint_url=uri, checkpoint_owner=str(user))

    app = create_app(database_url=url, workflow_factory=factory, media_root=tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/v1/automation").status_code == 401
        account = register(client)
        profile = {"id":"profile","platform":"LinkedIn","enabled":True,"username":"test","displayName":"Test",
                   "permissions":{"post":True,"schedule":True,"analytics":True}}
        assert client.patch("/api/v1/workspace",json={"version":0,"accounts":[profile]}).status_code == 200
        auto = client.post("/api/v1/automation/rules",json=config(mode="automatic").model_dump()).json()["id"]
        assert client.post(f"/api/v1/automation/rules/{auto}/activate").status_code == 409
        identifier = client.post("/api/v1/automation/rules",json=config().model_dump()).json()["id"]
        activation = client.post(f"/api/v1/automation/rules/{identifier}/activate")
        assert activation.status_code == 200
        now = datetime.fromisoformat(activation.json()["next_at"]) + timedelta(seconds=30)
        engine = app.state.workspace.engine
        pending = materialize(engine, now)
        assert len(pending) == 1 and materialize(engine, now) == pending
        # Trigger a present-time occurrence through the API so the worker uses the real clock.
        assert client.post(f"/api/v1/automation/rules/{identifier}/trigger").status_code == 409
        run = pending[0]
        assert client.post(f"/api/v1/automation/runs/{run}/cancel",json={}).status_code == 200
        triggered = client.post(f"/api/v1/automation/rules/{identifier}/trigger")
        assert triggered.status_code == 200, triggered.text
        run = UUID(triggered.json()["id"])
        execute_occurrence(engine, run, factory, tmp_path, tmp_path)
        execute_occurrence(engine, run, factory, tmp_path, tmp_path)
        assert stages == ["research","writing","review"]
        result = client.get(f"/api/v1/automation/runs/{run}").json()
        assert result["run"]["status"] == "waiting_for_approval", result
        removal = "/api/v1/automation/history/removals"
        assert client.post(removal, json={"kind": "run", "run_id": str(run)}).status_code == 409
        assert client.post(removal, json={"kind": "all"}).status_code == 200
        assert client.get(f"/api/v1/automation/runs/{run}").status_code == 200
        assert client.get("/api/v1/scheduling").json()["entries"] == []
        posts = client.get("/api/v1/workspace").json()["posts"]
        assert len(posts) == 1
        assert client.post(f"/api/v1/workspace/posts/{posts[0]['id']}/approve").status_code == 200
        assert client.get(f"/api/v1/automation/runs/{run}").json()["run"]["status"] == "completed"
        assert client.get("/api/v1/scheduling").json()["entries"][0]["status"] == "scheduled"
        with client.websocket_connect("/api/v1/automation/live",headers={"Origin":"http://testserver"}) as socket:
            assert socket.receive_json()["publishing_enabled"] is False
        assert client.put("/api/v1/automation/publishing",json={"enabled":True}).status_code == 200
        monkeypatch.setenv("PUBLISHING_ENCRYPTION_KEY", Fernet.generate_key().decode())
        with engine.begin() as connection:
            store_connection(connection, UUID(account["id"]), "profile", "LinkedIn",
                             {"account":"urn:li:person:fixture","access_token":"test-only","scope":"w_member_social r_member_postAnalytics"})
        assert client.post(f"/api/v1/automation/rules/{auto}/activate").status_code == 200
        auto_run = UUID(client.post(f"/api/v1/automation/rules/{auto}/trigger").json()["id"])
        execute_occurrence(engine, auto_run, factory, tmp_path, tmp_path)
        assert client.get(f"/api/v1/automation/runs/{auto_run}").json()["run"]["status"] == "completed"
        assert client.get(f"/api/v1/workflows/{auto_run}").json()["status"] == "succeeded"
        assert len(client.get("/api/v1/scheduling").json()["entries"]) == 2
        user = UUID(account["id"])
        due = datetime.now(UTC).replace(second=0, microsecond=0)-timedelta(minutes=1)
        with engine.begin() as connection:
            workspace = connection.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
            post = next(post for post in workspace["posts"] if post["workflowId"] == str(auto_run))
            post.update(date=due.isoformat(), timezone="UTC")
            connection.execute(update(workspaces).where(workspaces.c.user_id==user).values(state=workspace))
            connection.execute(update(entries).where(entries.c.user_id==user, entries.c.post_id==post["id"])
                               .values(due_at=due, timezone="UTC"))
        monkeypatch.setenv("APP_DATABASE_URL", url)
        prepare_due.run(str(user), post["id"], "profile", due.isoformat())
        requests = []

        def provider(request):
            requests.append(request.method)
            assert request.url.host == "api.linkedin.com"
            if request.method == "POST":
                return httpx.Response(201, headers={"x-restli-id":"urn:li:share:1234"})
            if request.url.path.endswith("memberCreatorPostAnalytics"):
                return httpx.Response(200, json={"elements":[{"count":50}]})
            return httpx.Response(200, json={"id":"urn:li:share:1234","lifecycleState":"PUBLISHED"})

        transport = httpx.MockTransport(provider)
        deliver(engine, user, post["id"], "profile", due, tmp_path, transport=transport)
        deliver(engine, user, post["id"], "profile", due, tmp_path, transport=transport)
        assert requests.count("POST") == 1
        assert collect_one(engine, user, "profile", post["id"], transport=transport)
        metrics = client.get("/api/v1/analytics/reports/weekly").json()
        measured = next(item for item in metrics["posts"] if item["post_id"] == post["id"])
        assert measured["metrics"]["counts"]["impressions"] == 50
        assert measured["automation_name"] == "Engineering posts"
        assert any(item["workflow_id"] == str(auto_run)
                   for item in client.get("/api/v1/knowledge/workflow-proposals").json())
        removal = "/api/v1/automation/history/removals"
        assert client.post(removal, json={"kind": "run", "run_id": str(run)}).json()["removed"] == 1
        assert client.get(f"/api/v1/automation/runs/{run}").status_code == 404
        assert client.get(f"/api/v1/workflows/{run}").json()["status"] == "succeeded"
        assert client.post(removal, json={"kind": "delivery", "post_id": post["id"],
                                         "account_id": "profile"}).json()["removed"] == 1
        assert not client.get("/api/v1/publishing?history=true").json()["deliveries"]
        assert client.get("/api/v1/publishing").json()["deliveries"][0]["status"] == "published"
        assert client.post(removal, json={"kind": "all"}).status_code == 200
        assert not client.get("/api/v1/automation").json()["runs"]
        assert client.post(removal, json={"kind": "all"}).json()["removed"] == 0
        assert len(client.get("/api/v1/scheduling").json()["entries"]) == 2
        assert client.put("/api/v1/automation/publishing",json={"enabled":False}).status_code == 200
        assert client.post(f"/api/v1/automation/rules/{identifier}/pause").json()["enabled"] is False
        register(client)
        assert not client.get("/api/v1/automation").json()["rules"]
        assert client.get(f"/api/v1/automation/runs/{run}").status_code == 404
