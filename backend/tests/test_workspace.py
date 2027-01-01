from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
import os
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from PIL import Image
import pytest

from app.agents.scheduling import scheduling_worker
from app.agents.supervisor import Supervisor
from app.main import create_app
from app.schemas.images import AttachedImage, ImageOutput
from app.schemas.review import PostReview, ReviewPolicy, ReviewReport, ReviewScores
from app.schemas.supervisor import ResearchOutput, ReviewOutput, Stage
from test_images import writer


def test_workspace_rejects_invalid_media_and_duplicate_ids():
    from pydantic import ValidationError

    from app.api.workspace import WorkspacePatch

    post = {"id": "test", "title": "Draft", "body": "Example", "platform": "Facebook",
            "status": "Draft", "date": ""}
    for patch in (
        {"posts": [post, post]},
        {"posts": [{**post, "composer": {"media": None}}]},
        {"posts": [{**post, "composer": {"html": 1}}]},
        {"assets": [{"id": []}]},
    ):
        with pytest.raises(ValidationError):
            WorkspacePatch(version=0, **patch)


def test_rescheduling_cannot_reuse_a_past_date_or_change_to_a_past_timezone():
    from app.database.workspace import WorkspaceStore

    post = {"id": "test", "status": "Scheduled", "platform": "Facebook",
            "date": "2020-01-01T10:00", "timezone": "UTC"}
    state = {"posts": [post], "accounts": [{"platform": "Facebook", "enabled": True,
                                           "permissions": {"schedule": True}}]}
    for previous in ({**post, "status": "Draft"}, {**post, "timezone": "Europe/London"}):
        with pytest.raises(ValueError, match="future"):
            WorkspaceStore._validate_post_changes({"posts": [previous]}, state)


def test_saved_model_preferences_accept_the_previous_label():
    from app.api.workspace import ModelPrefs

    assert ModelPrefs(name="Qwen3 8B", temperature=.6).name == "Qwen3 1.7B"
    assert ModelPrefs(name="Qwen3 1.7B", temperature=.6).name == "Qwen3 1.7B"
    assert ModelPrefs(name="Concise preview", temperature=.6).name == "Concise preview"


def test_interrupted_saved_draft_retry_uses_original_completed_report(monkeypatch):
    from app.schemas.supervisor import WorkflowPlan, WorkflowRequest, WorkflowResult
    from app.services.workflow_jobs import WorkflowJobs

    user, source, interrupted = uuid4(), uuid4(), uuid4()
    brief = WorkflowRequest(goal="Draft a LinkedIn post", platform="linkedin", stages=[Stage.SCHEDULING])
    original = WorkflowResult(
        id=source, started_at=datetime.now(UTC), status="failed",
        plan=WorkflowPlan(brief=brief, tasks=[]), tasks=[], termination_reason="Writer failed",
    )
    jobs = WorkflowJobs.__new__(WorkflowJobs)
    rows = {
        (user, interrupted): {"result": None, "progress": {"saved_draft_source": str(source)}},
        (user, source): {"result": original.model_dump(mode="json"), "progress": {}},
    }
    monkeypatch.setattr(jobs, "lookup", lambda owner, run: rows.get((owner, run)))
    monkeypatch.setattr(jobs, "start", lambda owner, request, automatic, *, saved_from: (owner, request, automatic, saved_from))

    owner, request, automatic, saved_from = jobs.review_saved_draft(user, interrupted)
    assert (owner, automatic, saved_from.id) == (user, True, source)
    assert set(request.stages) == {Stage.RESEARCH, Stage.WRITING, Stage.IMAGES, Stage.REVIEW}
    del rows[(user, source)]
    with pytest.raises(ValueError, match="original saved draft"):
        jobs.review_saved_draft(user, interrupted)


def test_studio_removals(tmp_path):
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    with TestClient(create_app(database_url=url, media_root=tmp_path)) as client:
        client.post("/api/v1/auth/register", json={
            "email": f"{uuid4()}@example.test", "firstName": "Studio", "lastName": "Test",
            "password": "test-only-password",
        })
        image = BytesIO()
        Image.new("RGB", (20, 20)).save(image, format="PNG")
        assets = [client.post("/api/v1/media", content=image.getvalue(),
                              headers={"Content-Type": "image/png"}).json() for _ in range(2)]
        post = {"id": str(uuid4()), "title": "Draft", "body": "Test", "platform": "LinkedIn",
                "status": "Draft", "date": "", "approval": "Pending",
                "composer": {"media": assets, "activeMedia": assets[0]["id"]}}
        state = client.patch("/api/v1/workspace", json={"version": 0, "posts": [post], "assets": assets}).json()
        endpoint = "/api/v1/workspace/removals"
        request = {"version": state["version"], "kind": "approval", "ids": [post["id"]]}
        response = client.post(endpoint, json=request)
        assert response.status_code == 200
        state = response.json()
        assert state["posts"][0]["body"] == "Test" and not state["posts"][0].get("approval")
        assert client.post(endpoint, json={**request, "kind": "draft"}).status_code == 409
        assert client.post(endpoint, json={"version": state["version"], "kind": "media",
                                           "ids": [assets[0]["id"], str(uuid4())]}).status_code == 409
        assert client.get("/api/v1/workspace").json() == state
        state = client.post(endpoint, json={"version": state["version"], "kind": "media",
                                            "ids": [assets[0]["id"]]}).json()
        assert state["assets"] == [assets[1]]
        assert state["posts"][0]["composer"] == {"media": [assets[1]], "activeMedia": assets[1]["id"]}
        assert client.get("/api/v1/media/" + assets[0]["id"]).status_code == 404
        assert not list(tmp_path.glob("*/" + assets[0]["id"]))
        assert client.patch("/api/v1/workspace", json={"version": state["version"], "assets": assets}).status_code == 422
        state = client.post(endpoint, json={**request, "version": state["version"], "kind": "draft"}).json()
        assert state["posts"] == [] and state["assets"] == [assets[1]]
        assert client.get("/api/v1/workspace").json() == state


def test_bulk_studio_removals_are_atomic(tmp_path):
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    with TestClient(create_app(database_url=url, media_root=tmp_path)) as client:
        client.post("/api/v1/auth/register", json={
            "email": f"{uuid4()}@example.test", "firstName": "Studio", "lastName": "Test",
            "password": "test-only-password",
        })
        posts = [{"id": str(uuid4()), "title": title, "body": "Test", "platform": "LinkedIn",
                  "status": "Draft", "date": "", "approval": "Pending"} for title in ("One", "Two", "Three")]
        state = client.patch("/api/v1/workspace", json={"version": 0, "posts": posts}).json()
        endpoint = "/api/v1/workspace/removals"
        ids = [post["id"] for post in posts[:2]]
        request = {"version": state["version"], "kind": "approval", "ids": ids}
        withdrawn = client.post(endpoint, json=request).json()
        assert withdrawn["version"] == state["version"] + 1
        assert [item.get("approval") for item in withdrawn["posts"]] == [None, None, "Pending"]
        assert [item["id"] for item in withdrawn["posts"]] == [post["id"] for post in posts]
        request["version"] = withdrawn["version"]
        assert client.post(endpoint, json={**request, "ids": [posts[2]["id"], ids[0]]}).status_code == 409
        request["kind"] = "draft"
        assert client.post(endpoint, json={**request, "ids": [*ids, str(uuid4())]}).status_code == 409
        assert client.get("/api/v1/workspace").json() == withdrawn
        deleted = client.post(endpoint, json=request).json()
        assert deleted["version"] == withdrawn["version"] + 1
        assert deleted["posts"] == [posts[2]]
        assert client.get("/api/v1/workspace").json() == deleted


def test_workspace_end_to_end(tmp_path, monkeypatch):
    database_url = os.getenv("APP_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    monkeypatch.setenv("IMAGE_STORAGE_PATH", str(tmp_path / "images"))
    (tmp_path / "images").mkdir()
    stream = BytesIO()
    Image.new("RGB", (1080,1350), "blue").save(stream, format="JPEG")
    graphic = stream.getvalue()
    filename = sha256(graphic).hexdigest()+".jpg"
    (tmp_path / "images" / filename).write_bytes(graphic)
    stages = []

    def research(ctx):
        stages.append(Stage.RESEARCH)
        return ResearchOutput(findings=["Use a practical example."])

    def write(ctx):
        stages.append(Stage.WRITING)
        assert ctx.previous_outputs[Stage.RESEARCH].findings
        return writer(ctx)

    def images(ctx):
        stages.append(Stage.IMAGES)
        draft=ctx.previous_outputs[Stage.WRITING].content.drafts[0]
        return ImageOutput(status="complete", attached=[AttachedImage(
            post_id=draft.id,path=filename,source_url="https://example.org/credit",
            original_image_url="https://example.org/example.jpg",downloaded_url="https://example.org/example.jpg",
            author=None,license="cc0",license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            attribution=None,width=1080,height=1350,file_size=len(graphic),image_hash="0"*16,relevance=.88,
            publish_text=draft.publish_text,draft_fingerprint=sha256(draft.publish_text.encode()).hexdigest(),
        )])

    def review(ctx):
        stages.append(Stage.REVIEW)
        draft=ctx.previous_outputs[Stage.WRITING].content.drafts[0]
        assert ctx.previous_outputs[Stage.IMAGES].attached[0].post_id == draft.id
        assert ctx.previous_outputs[Stage.RESEARCH].findings
        values = ReviewScores(**dict.fromkeys(ReviewScores.model_fields,90))
        report = ReviewReport(workflow_id=ctx.run_id, attempt=ctx.attempt, status="passed", policy=ReviewPolicy(),
                              posts=[PostReview(post_id=draft.id,status="passed",scores=values,
                                                points={},total=90,issues=[],feedback="Approved")])
        return ReviewOutput(approved=True, feedback="Approved", report=report)

    def factory(user, state, stack):
        uri = make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
        return Supervisor({Stage.RESEARCH:research,Stage.WRITING:write,Stage.IMAGES:images,
            Stage.REVIEW:review,Stage.SCHEDULING:scheduling_worker(state)}, checkpoint_url=uri, checkpoint_owner=str(user))

    def register(client):
        response = client.post("/api/v1/auth/register",json={
            "email":f"{uuid4()}@example.test","firstName":"Workflow","lastName":"Test","password":"test-only-password",
        })
        assert response.status_code == 201
        return response.json()

    def wait(client, run, status):
        deadline = monotonic()+12
        while monotonic()<deadline:
            result=client.get(f"/api/v1/workflows/{run}").json()
            if result["status"] in status:
                return result
            sleep(.1)
        raise AssertionError(result)

    app=create_app(database_url=database_url,workflow_factory=factory,media_root=tmp_path/"uploads")
    with TestClient(app) as client:
        assert client.get("/api/v1/workspace").status_code == 401
        register(client)
        assert client.get("/api/v1/auth/session").json()["account"]["firstName"] == "Workflow"
        account={"id":"local-ig","platform":"Instagram","username":"owner","displayName":"Owner","enabled":True,
                 "permissions":{"post":True,"schedule":True,"analytics":True}}
        assert client.patch("/api/v1/workspace",json={"version":0,"accounts":[account]}).status_code==200
        assert client.patch("/api/v1/workspace",json={"version":0,"unread":False}).status_code==409
        response=client.post("/api/v1/workflows",json={"brief":{"goal":"Research and draft a post with an image",
                             "stages":["research","writing","images","scheduling"],"platform":"instagram"},"automatic":False})
        assert response.status_code==202
        run=response.json()["id"]
        state=wait(client,run,{"waiting","error"})
        assert state["status"]=="waiting" and state["progress"]["stage"]=="writing"
        assert client.post(f"/api/v1/workflows/{run}/control/auto").status_code==200
        assert wait(client,run,{"awaiting_approval","error","failed"})["status"]=="awaiting_approval"
        assert stages==[Stage.RESEARCH,Stage.WRITING,Stage.IMAGES,Stage.REVIEW]
        state=client.get("/api/v1/workspace").json()
        post=state["posts"][0]
        assert post["approval"]=="Pending" and post["reviewScore"]==90 and post["reviewPassed"]
        scheduled_stage = next(task for task in client.get(f"/api/v1/workflows/{run}").json()["result"]["tasks"]
                               if task["stage"] == "scheduling")
        assert scheduled_stage["status"] == "pending" and scheduled_stage["output"] is None
        events = client.get(f"/api/v1/workflows/{run}/events")
        assert events.status_code == 200
        assert '"status": "awaiting_approval"' in events.text
        assert '"output"' not in events.text
        assert "Approve the drafts" in client.get(f"/api/v1/workflows/{run}").json()["result"]["termination_reason"]
        proposals = client.get("/api/v1/knowledge/workflow-proposals").json()
        assert any(item["workflow_id"] == run and item["key"] == "review" for item in proposals)
        assert not client.get("/api/v1/scheduling").json()["entries"]
        assert client.post(f'/api/v1/workspace/posts/{post["id"]}/approve').status_code==200
        state=client.get("/api/v1/workspace").json()
        post=state["posts"][0]
        assert post["approval"]=="Approved"
        assert post["status"] == "Scheduled"
        assert client.get(f"/api/v1/workflows/{run}").json()["status"] == "succeeded"
        assert len(client.get("/api/v1/scheduling").json()["entries"]) == 1
        post.update(status="Draft", date="")
        assert client.patch("/api/v1/workspace", json={"version":state["version"], "posts":[post]}).status_code == 200
        state = client.get("/api/v1/workspace").json()
        post = state["posts"][0]
        asset=post["composer"]["activeMedia"]
        assert client.get(f"/api/v1/media/{asset}").content==graphic
        plan = client.post("/api/v1/scheduling/plan", json={"post_ids": [post["id"]]})
        assert plan.status_code == 200
        assert plan.json()[0]["status"] == "proposed"
        assert plan.json()[0]["scheduled_at"].endswith("+00:00")
        scheduled = client.post("/api/v1/scheduling/apply", json={"post_ids": [post["id"]]})
        assert scheduled.status_code == 200
        assert scheduled.json()[0]["status"] == "scheduled"
        assert client.post("/api/v1/scheduling/apply", json={"post_ids": [post["id"]]}).status_code == 409
        state = client.get("/api/v1/workspace").json()
        post = state["posts"][0]
        post.update(status="Scheduled",date="2035-01-01T10:00",timezone="Asia/Karachi")
        assert client.patch("/api/v1/workspace",json={"version":state["version"],"posts":[post]}).status_code==200
        assert client.get("/api/v1/analytics").json()["posts"][0]["status"]=="Scheduled"
        state=client.get("/api/v1/workspace").json()
        post.update(body="Changed after review.")
        assert client.patch("/api/v1/workspace",json={"version":state["version"],"posts":[post]}).status_code==422
        entries = client.get("/api/v1/scheduling").json()["entries"]
        assert entries[0]["due_at"] == "2035-01-01T05:00:00+00:00"
        from app.workers import scheduling as worker

        class AfterDue(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2035, 1, 2, tzinfo=UTC).astimezone(tz)

        monkeypatch.setenv("APP_DATABASE_URL", database_url)
        monkeypatch.setattr(worker, "datetime", AfterDue)
        entry = entries[0]
        args = (entry["user_id"], entry["post_id"], entry["account_id"])
        worker.prepare_due.run(*args, "2035-01-01T04:00:00+00:00")
        assert client.get("/api/v1/scheduling").json()["entries"][0]["status"] == "scheduled"
        worker.prepare_due.run(*args, entry["due_at"])
        worker.prepare_due.run(*args, entry["due_at"])
        assert client.get("/api/v1/scheduling").json()["entries"][0]["status"] == "awaiting_publisher"
        post = client.get("/api/v1/workspace").json()["posts"][0]
        post.update(status="Draft", date="")
        assert client.patch("/api/v1/workspace", json={"version":state["version"], "posts":[post]}).status_code == 200
        assert client.get("/api/v1/scheduling").json()["entries"][0]["status"] == "cancelled"
        response = client.post("/api/v1/workflows", json={"brief":{"goal":"Research and draft a post",
            "stages":["research","writing","images","scheduling"],"platform":"instagram"}, "automatic":True})
        assert response.status_code == 202
        rejected_run = response.json()["id"]
        assert wait(client, rejected_run, {"awaiting_approval","error","failed"})["status"] == "awaiting_approval"
        assert client.post(f"/api/v1/workflows/{rejected_run}/reject").json()["status"] == "canceled"
        rejected = client.get(f"/api/v1/workflows/{rejected_run}").json()
        assert rejected["status"] == "canceled" and rejected["result"]["status"] == "canceled"
        response = client.post("/api/v1/workflows", json={"brief":{"goal":"Research and draft a post",
            "stages":["research","writing","images","scheduling"],"platform":"instagram"}, "automatic":True})
        withdrawn_run = response.json()["id"]
        assert wait(client, withdrawn_run, {"awaiting_approval","error","failed"})["status"] == "awaiting_approval"
        state = client.get("/api/v1/workspace").json()
        target = state["posts"][0]
        assert target["workflowId"] == withdrawn_run
        result = client.post("/api/v1/workspace/removals", json={
            "version":state["version"], "kind":"approval", "ids":[target["id"]]})
        assert result.status_code == 200
        assert not result.json()["posts"][0].get("approval")
        assert client.get(f"/api/v1/workflows/{withdrawn_run}").json()["status"] == "canceled"
        assert client.post(f'/api/v1/workspace/posts/{target["id"]}/approve').status_code == 409
        assert client.post("/api/v1/auth/logout").status_code==200
        register(client)
        assert client.get("/api/v1/workspace").json()["posts"]==[]
        assert client.get(f"/api/v1/workflows/{run}").status_code==404
        assert client.get(f"/api/v1/media/{asset}").status_code==404
