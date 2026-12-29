from io import BytesIO
import os
from uuid import uuid4

import pymupdf
import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.agents.supervisor import Supervisor, run_checkpoint_async, setup_checkpoints
from app.database.research import research_engine
from app.main import create_app
from app.rag import knowledge
from app.schemas.supervisor import ResearchOutput, Stage, WorkflowRequest, WritingOutput


def test_documents_and_secret_filter():
    assert knowledge.extract("notes.txt", b"Clean\r\n notes") == "Clean\n notes"
    assert knowledge.extract("notes.md", b"# Topic") == "# Topic"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "A sample portfolio.")
        assert knowledge.extract("portfolio.pdf", pdf.tobytes()) == "A sample portfolio."
    doc = Document()
    doc.add_paragraph("A professional skill.")
    stream = BytesIO()
    doc.save(stream)
    assert knowledge.extract("skills.docx", stream.getvalue()) == "A professional skill."
    with pytest.raises(ValueError, match="credentials"):
        knowledge.extract("secrets.txt", b"API_KEY=do-not-store-this")
    with pytest.raises(ValueError):
        knowledge.extract("bad.docx", b"not a document")
    sections = knowledge.split_text(" ".join(str(number) for number in range(140)))
    assert sections[0].split()[-15:] == sections[1].split()[:15]


class Model:
    def encode(self, values, *, query=False):
        return [[1.0, *([0.0]*383)] if "graph" in value.lower()
                else [0.0, 1.0, *([0.0]*382)] for value in values]


def url_or_skip():
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    return url


def register(client):
    email = f"{uuid4()}@example.test"
    response = client.post("/api/v1/auth/register", json={"firstName":"Knowledge","lastName":"Test",
        "email":email,"password":"synthetic-test-password"})
    assert response.status_code == 201
    return email


def test_knowledge_search_update_delete_and_isolation(monkeypatch):
    url = url_or_skip()
    monkeypatch.setattr(knowledge, "embedder", lambda settings: Model())
    with TestClient(create_app(database_url=url)) as client:
        owner_email = register(client)
        uploaded = client.post("/api/v1/knowledge/upload?filename=resume.md&category=skills",
                               content=b"I build Graph workflow systems.")
        assert uploaded.status_code == 201, uploaded.text
        entry = uploaded.json()
        identifier = entry["id"]
        matches = client.get("/api/v1/knowledge/search", params={"q":"graph","category":"skills"}).json()
        assert matches["matches"][0]["id"] == identifier
        semantic = client.get("/api/v1/knowledge/search", params={"q":"graph pipelines"}).json()
        assert semantic["matches"][0]["id"] == identifier
        assert client.get("/api/v1/knowledge/search", params={"q":"unrelated","category":"projects"}).json()["status"] == "insufficient_knowledge"
        assert client.post("/api/v1/knowledge/upload?filename=again.md&category=skills",
                           content=b"I build Graph workflow systems.").status_code == 409
        revised = client.put(f"/api/v1/knowledge/{identifier}", json={"title":"Updated","text":"Testing revised graph code.",
                             "category":"projects","revision":entry["revision"]})
        assert revised.status_code == 200
        register(client)
        assert client.get(f"/api/v1/knowledge/{identifier}").status_code == 404
        assert client.get("/api/v1/knowledge/search", params={"q":"graph"}).json()["matches"] == []
        assert client.post("/api/v1/auth/login", json={"email":owner_email,"password":"synthetic-test-password"}).status_code == 200
        assert client.delete(f"/api/v1/knowledge/{identifier}").status_code == 204
        assert client.get("/api/v1/knowledge/search", params={"q":"graph"}).json()["matches"] == []


def test_postgres_checkpoint_resumes_after_completed_stage():
    engine = research_engine(url_or_skip())
    uri = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    engine.dispose()
    user, run = str(uuid4()), uuid4()
    calls = []
    brief = WorkflowRequest(goal="Research and write", stages=[Stage.RESEARCH, Stage.WRITING])

    def research(context):
        calls.append("research")
        return ResearchOutput(findings=["Evidence"])

    def writer(context):
        calls.append("writer")
        return WritingOutput(title="Title", body="Draft from evidence")

    workers = {Stage.RESEARCH:research, Stage.WRITING:writer}

    def interrupt(stage, tasks):
        if stage == Stage.WRITING:
            raise RuntimeError("Simulated worker interruption")

    run_checkpoint_async(setup_checkpoints(uri))
    supervisor = Supervisor(workers, checkpoint_url=uri, checkpoint_owner=user)
    with pytest.raises(RuntimeError, match="Simulated"):
        supervisor.run(brief, run_id=run, before_stage=interrupt)
    recovered = Supervisor(workers, checkpoint_url=uri, checkpoint_owner=user)
    assert recovered.has_checkpoint(run)
    progress = []
    resumed_stages = []
    result = recovered.run(brief, run_id=run, resume=True,
                           before_stage=lambda stage, tasks: resumed_stages.append(stage.value),
                           on_progress=lambda tasks: progress.append([task.status for task in tasks]))
    assert result.tasks[0].status == "succeeded"
    assert resumed_stages == ["writing"]
    assert calls == ["research", "writer"]
    assert progress and any(statuses[:2] == ["succeeded", "succeeded"] for statuses in progress)
    with pytest.raises(ValueError, match="owned checkpoint"):
        Supervisor(workers, checkpoint_url=uri, checkpoint_owner=str(uuid4())).run(brief, run_id=run, resume=True)

def test_semantic_conflict_preserves_confirmed_memory_until_resolution(monkeypatch):
    monkeypatch.setattr(knowledge, "embedder", lambda settings: Model())
    with TestClient(create_app(database_url=url_or_skip())) as client:
        register(client)
        old = {"title": "Graph tone", "text": "Write graph posts in a formal tone.", "category": "writing"}
        new = {"title": "Graph tone", "text": "Use a conversational tone for graph posts.", "category": "writing"}
        created = client.post("/api/v1/knowledge/memory", json=old).json()
        candidates = client.post("/api/v1/knowledge/conflicts", json=new).json()
        assert candidates[0]["relationship"] == "conflict"
        assert candidates[0]["id"] == created["id"]
        assert client.post("/api/v1/knowledge/memory", json=new).status_code == 422
        assert client.get("/api/v1/knowledge/"+created["id"]).json()["text"] == old["text"]
        replaced = client.put("/api/v1/knowledge/"+created["id"], json={**new, "revision":created["revision"]})
        assert replaced.status_code == 200
        assert client.get("/api/v1/knowledge/"+created["id"]).json()["text"] == new["text"]


def test_approval_of_one_draft_does_not_release_the_batch():
    from datetime import UTC, datetime
    from uuid import UUID
    from sqlalchemy import insert, update
    from app.database.workspace import jobs, workspaces

    with TestClient(create_app(database_url=url_or_skip())) as client:
        register(client)
        user = UUID(client.get("/api/v1/auth/session").json()["account"]["id"])
        database = client.app.state.workspace
        run = uuid4()
        ids = [str(uuid4()), str(uuid4())]
        now = datetime.now(UTC)
        state = {key: value for key, value in database.snapshot(user).items() if key != "version"}
        state["posts"] = [{"id": post_id, "status": "Draft", "workflowId": str(run),
                           "approval": "Pending", "reviewPassed": True} for post_id in ids]
        with database.engine.begin() as connection:
            connection.execute(update(workspaces).where(workspaces.c.user_id == user).values(state=state))
            connection.execute(insert(jobs).values(id=run, user_id=user, status="awaiting_approval",
                control="auto", brief={}, progress={"approval_drafts": ids}, created_at=now, updated_at=now))
        first = database.human_approve(user, ids[0])
        assert [post["approval"] for post in first["posts"]] == ["Pending", "Pending"]
        again = database.human_approve(user, ids[0])
        assert [post["approval"] for post in again["posts"]] == ["Pending", "Pending"]
        all_approved = database.human_approve(user, ids[1])
        assert [post["approval"] for post in all_approved["posts"]] == ["Approved", "Approved"]
