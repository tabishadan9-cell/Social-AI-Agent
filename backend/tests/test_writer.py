from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.agents.specialist import AgentContext
from app.agents.supervisor import Supervisor
from app.agents.writer import Audit, Candidates, DuplicateDraft, InvalidDraft, OllamaWriter, ReferenceNote, WriterAgent
from app.schemas.research import ResearchDetails
from app.schemas.supervisor import PlannedTask, ResearchOutput, Stage, WorkflowRequest
from app.schemas.writer import WritingOptions, WritingPlan


class Model:
    def __init__(self):
        self.attempts = 0
        self.plan_calls = 0
        self.payloads = []
        self.audit_issues = []
        self.mutate = lambda candidate: None

    def plan(self, payload):
        self.plan_calls += 1
        assert payload["preferences"] == ["Prefer conversational writing."]
        return WritingPlan(platform="facebook", count=1, variations=1, language="English",
                           content_type="post", audience="Engineers", tone="conversational")

    def generate(self, payload):
        self.attempts += 1
        self.payloads.append(payload)
        plan = payload["plan"]
        posts = []
        for topic in range(1, plan["count"] + 1):
            for variant in range(1, plan["variations"] + 1):
                item = {
                    "topic_number": topic, "variation": variant,
                    "research_topic": topic if payload["topics"] else None,
                    "title": f"Workflow {topic}/{variant}",
                    "hook": f"Start with a narrow goal {variant}.",
                    "body": f"Try a practical workflow experiment for scenario {topic}.",
                    "caption": f"See the workflow in action for example {topic}.",
                    "hashtags": ["#Workflows"],
                    "cta": "What would you try?" if payload["revision_feedback"] else None,
                    "image_prompt": "Editorial illustration of an engineer comparing workflow diagrams.",
                    "finding_numbers": [topic] if payload["topics"] else [],
                    "knowledge_numbers": [],
                }
                self.mutate(item)
                posts.append(item)
        return Candidates(posts=posts)

    def audit(self, payload):
        return Audit(posts=[{
            "topic_number": post["topic_number"], "variation": post["variation"],
            "issues": self.audit_issues,
        } for post in payload["posts"]])


class Store:
    def __init__(self, *, duplicates=0):
        self.saved = {}
        self.duplicates = duplicates

    def retrieve(self, query):
        assert query
        return [ReferenceNote(kind="preference", text="Prefer conversational writing.")]

    def previous(self, workflow_id):
        return self.saved.get(workflow_id)

    def save(self, batch):
        if self.duplicates:
            self.duplicates -= 1
            raise DuplicateDraft("Duplicate content; change the angle.")
        self.saved[batch.workflow_id] = batch


def brief(**options):
    return WorkflowRequest(goal="Draft material about workflows", **options)


def context(request=None):
    return AgentContext(run_id=uuid4(), brief=request or brief(), attempt=1,
                        task=PlannedTask(stage=Stage.WRITING, objective="Write a draft"), previous_outputs={})


def test_explicit_platform_count_and_variants_override_model_and_save():
    model, store = Model(), Store()
    ctx = context(brief(platform="instagram", writing=WritingOptions(
        count=2, variations=2, language="French", content_type="caption",
    )))
    output = WriterAgent(model, store)(ctx).content
    assert output.plan.platform == "instagram"
    assert output.plan.language == "French"
    assert output.plan.tone == "conversational"
    assert [(post.topic_number, post.variation) for post in output.drafts] == [(1,1),(1,2),(2,1),(2,2)]
    assert all(post.caption in post.publish_text and post.status == "draft" for post in output.drafts)
    assert store.saved[ctx.run_id] == output


def test_duplicate_error_causes_bounded_regeneration():
    model, store = Model(), Store(duplicates=1)
    WriterAgent(model, store)(context())
    assert model.attempts == 2
    assert model.payloads[1]["validation_issues"] == ["Duplicate content; change the angle."]


@pytest.mark.parametrize("failure", ["length", "citation", "audit"])
def test_invalid_drafts_never_save(failure):
    model, store = Model(), Store()
    if failure == "length":
        model.mutate = lambda post: post.update(body="界" * 160)
    elif failure == "citation":
        model.mutate = lambda post: post.update(finding_numbers=[99])
    else:
        model.audit_issues = ["Unsupported factual claim."]
    with pytest.raises(InvalidDraft):
        WriterAgent(model, store, attempts=2)(context(brief(platform="x")))
    assert model.attempts == 2
    assert not store.saved


def test_audit_rejection_keeps_only_a_nonpublishable_preview():
    from app.agents.writer import DraftNeedsReview

    model, store = Model(), Store()
    model.audit_issues = ["Check the source."]
    with pytest.raises(DraftNeedsReview) as error:
        WriterAgent(model, store, attempts=1)(context())
    assert error.value.preview.content.drafts[0].status == "draft"
    assert not store.saved
    model.mutate = lambda post: post.update(body="Password: example-secret-value")
    with pytest.raises(InvalidDraft):
        WriterAgent(model, store, attempts=1)(context())
    assert not store.saved


def test_writer_constrains_model_to_available_slots_and_evidence():
    class LocalModel:
        def with_structured_output(self, schema, **kwargs):
            self.schema = schema
            return self

        def invoke(self, messages):
            return {"posts": []}

    model = LocalModel()
    writer = OllamaWriter(model)
    with pytest.raises(InvalidDraft):
        writer.generate({
            "plan": {"count": 1, "variations": 2},
            "topics": [{}],
            "findings": [{}, {}],
            "knowledge": [],
            "hashtag_limit": 5,
        })
    assert model.schema["properties"]["posts"]["minItems"] == 2
    assert model.schema["properties"]["posts"]["maxItems"] == 2
    post = model.schema["$defs"]["PostCandidate"]["properties"]
    assert post["topic_number"]["maximum"] == 1
    assert post["variation"]["maximum"] == 2
    assert post["finding_numbers"]["items"]["enum"] == [1, 2]
    assert post["knowledge_numbers"]["maxItems"] == 0
    assert post["hashtags"]["maxItems"] == 5


def test_supervisor_reports_writer_deadline_without_saving(monkeypatch):
    from app.agents import writer

    model, store = Model(), Store()
    elapsed = 0
    generate = model.generate

    def slow_generation(payload):
        nonlocal elapsed
        elapsed = 11
        return generate(payload)

    model.generate = slow_generation
    monkeypatch.setattr(writer, "monotonic", lambda: elapsed)
    result = Supervisor({Stage.WRITING: WriterAgent(model, store, deadline_seconds=10)}).run(
        brief(stages=[Stage.WRITING])
    )
    assert result.tasks[0].detail == "The writing deadline elapsed before a draft passed validation."
    assert model.attempts == 1
    assert not store.saved


def test_review_feedback_reuses_original_plan_and_replaces_same_draft():
    model, store = Model(), Store()
    first_ids = []
    def review(ctx):
        draft = ctx.previous_outputs[Stage.WRITING].content.drafts[0]
        first_ids.append(draft.id)
        return {"approved": draft.cta is not None, "feedback": "End with a relevant question."}

    result = Supervisor({Stage.WRITING: WriterAgent(model, store), Stage.REVIEW: review}).run(brief())
    assert result.status == "succeeded"
    assert len(first_ids) == 2 and first_ids[0] == first_ids[1]
    assert model.plan_calls == 1
    assert model.payloads[1]["revision_feedback"] == "End with a relevant question."
    assert model.payloads[1]["previous_drafts"]
    assert len(store.saved) == 1


def test_supervisor_passes_research_sources_verbatim_and_links_drafts():
    url = "https://example.org/report?version=2#methods"
    def research(ctx):
        report = ResearchDetails(
            id=ctx.run_id, status="sufficient", summary="Workflow testing", rounds=1, gaps=[], queries=["workflow"],
            sources=[{"id":"S1","original_url":url,"resolved_url":url,"title":"Report","publisher_domain":"example.org",
                      "retrieved_at":datetime.now(UTC),"credibility":"primary","credibility_reason":"Original report"}],
            key_findings=[{"claim":"Start with a practical experiment.","requirement_ids":[],
                           "evidence":[{"source_id":"S1","quote":"Start with a practical experiment."}]}],
            topics=[{"title":"Experiments","angle":"Small steps","finding_numbers":[1]}],
        )
        return ResearchOutput(findings=["Start with a practical experiment."], research=report)
    model, store = Model(), Store()
    result = Supervisor({
        Stage.RESEARCH: research, Stage.WRITING: WriterAgent(model,store),
        Stage.REVIEW: lambda _: {"approved":True,"feedback":"Ready"},
    }).run(WorkflowRequest(goal="Research and draft a post"))
    assert result.status == "succeeded"
    assert result.tasks[1].output.content.drafts[0].source_urls == [url]

def test_pgvector_writer_storage_and_duplicate_check():
    import os
    from sqlalchemy import text
    from app.database.research import research_engine
    from app.database.writer import PostgresWriterStore, metadata
    from app.schemas.writer import WritingBatch

    url = os.getenv("WRITER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Provide an isolated pgvector database for Writer storage testing")

    class Embeddings:
        def encode(self, texts, *, query=False):
            return [[1.0] + [0.0] * 383 for _ in texts]

    engine = research_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            metadata.create_all(conn)
        store = PostgresWriterStore(engine, Embeddings(), "writer-test")
        store.replace_notes([
            ReferenceNote(kind="preference", text="Prefer conversational writing."),
            ReferenceNote(kind="knowledge", text="Use examples with concrete goals."),
        ])
        assert [note.kind for note in store.retrieve("workflow")] == ["preference", "knowledge"]
        ctx = context()
        result = WriterAgent(Model(), store)(ctx).content
        assert store.previous(ctx.run_id) == result
        assert PostgresWriterStore(engine, Embeddings(), "other-workspace").retrieve("workflow") == []
        draft_copy = result.drafts[0].model_copy(update={"id": uuid4(), "publish_text": "Similar workflow draft."})
        duplicate = WritingBatch(workflow_id=uuid4(), plan=result.plan, drafts=[draft_copy])
        with pytest.raises(DuplicateDraft):
            store.save(duplicate)
        assert store.previous(duplicate.workflow_id) is None
        store.save(result)
        assert store.previous(ctx.run_id) == result
    finally:
        engine.dispose()
