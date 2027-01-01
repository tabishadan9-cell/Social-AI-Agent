from hashlib import sha256
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text

from app.agents.review import ReviewAgent
from app.agents.review_checks import LanguageTool, overlaps_research
from app.agents.specialist import AgentContext
from app.agents.supervisor import Supervisor
from app.database.research import research_engine
from app.database.review import PostgresReviewStore, PublishedPost, metadata, reviews
from app.integrations.image_search import CC0
from app.schemas.images import AttachedImage, ImageOutput
from app.schemas.review import ModelAssessment, ReviewIssue, ReviewPolicy, ReviewScores
from app.schemas.supervisor import PlannedTask, ResearchOutput, Stage, WorkflowRequest
from test_images import writer as make_writer


def scores(value):
    return ReviewScores(**dict.fromkeys(ReviewScores.model_fields, value))


class Model:
    def __init__(self, assessments=None):
        self.assessments = iter(assessments or [ModelAssessment(
            scores=scores(95), claims=[], issues=[], feedback="Clear and useful.",
        )])
        self.payloads = []

    def assess(self, data):
        self.payloads.append(data)
        return next(self.assessments)


class Grammar:
    def issues(self, copy, language):
        return []


class Images:
    def __init__(self, issues=()):
        self.result = iter(issues)

    def issues(self, draft, platform, attachment):
        return next(self.result, [])


class Store:
    def __init__(self):
        self.history = []

    def preferences(self, query):
        return ["Use a practical and professional tone."]

    def is_duplicate(self, post_id, publish_text):
        return False

    def save(self, report):
        self.history.append(report)


def context():
    return AgentContext(run_id=uuid4(), brief=WorkflowRequest(goal="Draft a post"), attempt=1,
                        task=PlannedTask(stage=Stage.REVIEW, objective="Review draft", depends_on=[Stage.WRITING]),
                        previous_outputs={}, revision_budgets={Stage.REVIEW: 2, Stage.WRITING: 2, Stage.RESEARCH: 2})


@pytest.mark.parametrize(("verdict", "numbers", "claim", "expected"), [
    ("supported", [1], "Agents can assist developers", None),
    ("supported", [9], "Agents can assist developers", "unsupported_claim"),
    ("supported", [1], "Agents save 50% of time", "unsupported_claim"),
    ("unsupported", [1], "Agents can assist developers", "unsupported_claim"),
    ("contradicted", [1], "Agents can assist developers", "factual_inaccuracy"),
    ("fabricated", [1], "Agents can assist developers", "fabricated_information"),
])
def test_claim_verdict_overrides_duplicate_issue_without_penalizing_style(verdict, numbers, claim, expected):
    assessment = ModelAssessment(
        scores=scores(95), feedback="Review complete.",
        claims=[dict(claim=claim, verdict=verdict, evidence_numbers=numbers)],
        issues=[ReviewIssue(category="audience_style", code="unsupported_claim", target="research",
                            feedback=f"The claim that '{claim}' is supported by evidence number 1.")],
    )
    issues = ReviewAgent._claim_issues(assessment, [{"number": 1, "finding": "Agents can assist developers", "quotes": []}])
    assert [item.code for item in issues] == ([expected] if expected else [])
    assert all(item.category == "factual_accuracy" for item in issues)


def test_reader_prompts_do_not_need_citations_but_factual_questions_do():
    cta = "Let’s discuss a practical test case. Comment below with your thoughts!"
    claims = ["How do you test an agent?", cta, "Did the agent improve accuracy by 50%?"]
    assessment = ModelAssessment(
        scores=scores(95), issues=[], feedback="Review complete.",
        claims=[dict(claim=text, verdict="unsupported", evidence_numbers=[]) for text in claims],
    )
    issues = ReviewAgent._claim_issues(assessment, [], cta)
    assert [item.feedback for item in issues] == ["Verify or remove: " + claims[-1]]


def test_passed_text_review_reweights_image_category_and_preserves_history():
    ctx = context()
    ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
    store, model = Store(), Model()
    output = ReviewAgent(model, Grammar(), Images(), store)(ctx)
    assert output.approved
    assert output.report.posts[0].total == 95
    assert output.report.posts[0].points["image_quality"] is None
    assert model.payloads[0]["preferences"] == ["Use a practical and professional tone."]
    assert store.history == [output.report]


@pytest.mark.parametrize("code", ["copyright", "factual_inaccuracy", "fabricated_information", "privacy", "safety"])
def test_critical_issue_overrides_a_95_point_score(code):
    ctx = context()
    ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
    model = Model([ModelAssessment(
        scores=scores(95), claims=[], issues=[ReviewIssue(
            category="content_quality", code=code, target="writing", feedback="Needs manual inspection.",
        )], feedback="Do not release.",
    )])
    store = Store()
    output = ReviewAgent(model, Grammar(), Images(), store)(ctx)
    assert output.report.posts[0].total == 95
    assert output.report.status == "rejected"
    assert output.report.requires_human
    assert not output.approved


def test_secret_triggers_rejection_before_grammar_or_model():
    ctx = context()
    writer = make_writer(ctx)
    draft = writer.content.drafts[0].model_copy(update={"publish_text": "password: abcdef1234"})
    writer = writer.model_copy(update={"content":writer.content.model_copy(update={"drafts":[draft]})})
    ctx.previous_outputs[Stage.WRITING] = writer
    model, store = Model(), Store()
    output = ReviewAgent(model, Grammar(), Images(), store)(ctx)
    assert not model.payloads
    assert output.report.posts[0].issues[0].code == "privacy"
    assert "abcdef1234" not in output.model_dump_json()


@pytest.mark.parametrize("total,expected", [(49, "rejected"), (50, "needs_revision"), (51, "passed")])
def test_default_review_threshold(total, expected):
    ctx = context()
    ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
    model = Model([ModelAssessment(scores=scores(total), issues=[], claims=[], feedback="Reviewed.")])
    result = ReviewAgent(model, Grammar(), Images(), Store())(ctx)
    assert result.report.posts[0].total == total
    assert result.report.status == expected


def test_style_feedback_is_advisory_above_threshold():
    ctx = context()
    ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
    issue = ReviewIssue(category="audience_style", code="style", target="writing", feedback="Try a warmer tone.")
    model = Model([ModelAssessment(scores=scores(82), claims=[], issues=[issue], feedback="Reviewed.")])
    result = ReviewAgent(model, Grammar(), Images(), Store())(ctx)
    assert result.approved and result.report.posts[0].issues == [issue]


def test_scoring_policy_is_configurable():
    ctx = context()
    ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
    output = ReviewAgent(Model(), Grammar(), Images(), Store(), ReviewPolicy(pass_threshold=97))(ctx)
    assert output.report.status == "needs_revision"
    assert output.report.revision_targets == ["writing"]


def test_image_only_revision_preserves_existing_draft():
    calls = []
    def write(ctx):
        calls.append("write")
        return make_writer(ctx)

    def image(ctx):
        draft = ctx.previous_outputs[Stage.WRITING].content.drafts[0]
        calls.append("image")
        return ImageOutput(status="complete", attached=[AttachedImage(
            post_id=draft.id, path="sample.jpg", source_url="https://example.org/source",
            original_image_url="https://example.org/image.jpg", downloaded_url="https://example.org/image.jpg",
            author=None, license="cc0", license_url=CC0, attribution=None, width=1080, height=1350,
            file_size=1200, image_hash="aabbccddeeff0011", relevance=.8, publish_text=draft.publish_text,
            draft_fingerprint=sha256(draft.publish_text.encode()).hexdigest(),
        )])
    store = Store()
    comment = ReviewIssue(category="image_quality", code="image_quality", target="images",
                          feedback="The image prompt is clear, with no issues found.")
    assessments = [ModelAssessment(scores=scores(95), claims=[], issues=[comment], feedback="Clear.")] * 2
    inspector = Images([[ReviewIssue(category="image_quality", code="image_quality", target="images",
                                    feedback="Select a photo with a clearer match.")], []])
    result = Supervisor({
        Stage.WRITING: write, Stage.IMAGES: image,
        Stage.REVIEW: ReviewAgent(Model(assessments), Grammar(), inspector, store),
    }).run(WorkflowRequest(goal="Draft a post with a photo"))
    assert result.status == "succeeded"
    assert calls == ["write", "image", "image"]
    assert [report.status for report in store.history] == ["needs_revision", "passed"]
    assert not store.history[-1].posts[0].issues


def test_missing_evidence_adds_research_then_reruns_writer():
    calls = []
    def write(ctx):
        calls.append("write")
        return make_writer(ctx)
    def research(ctx):
        calls.append("research")
        assert "evidence" in ctx.revision_feedback
        return ResearchOutput(findings=["Verified information."])
    issues = [ReviewIssue(category="factual_accuracy", code="unsupported_claim", target="research",
                          feedback="Find evidence for the factual claim.")]
    assessments = [ModelAssessment(scores=scores(95), claims=[], issues=items, feedback="Review complete.")
                   for items in (issues, [])]
    store = Store()
    result = Supervisor({
        Stage.WRITING: write, Stage.RESEARCH: research,
        Stage.REVIEW: ReviewAgent(Model(assessments), Grammar(), Images(), store),
    }).run(WorkflowRequest(goal="Draft a post"))
    assert result.status == "succeeded"
    assert calls == ["write", "research", "write"]
    assert result.plan.tasks[0].stage == Stage.RESEARCH
    assert [report.attempt for report in store.history] == [1, 2]


def test_unplanned_image_revision_keeps_review_for_manual_inspection():
    issues = [
        ReviewIssue(category="image_quality", code="image_quality", target="images", feedback="Add an image."),
        ReviewIssue(category="factual_accuracy", code="unsupported_claim", target="research", feedback="Find evidence."),
    ]
    assessment = ModelAssessment(scores=scores(95), claims=[], issues=issues, feedback="Review complete.")
    store = Store()
    result = Supervisor({
        Stage.WRITING: make_writer,
        Stage.RESEARCH: lambda _: pytest.fail("Do not start a partial revision"),
        Stage.IMAGES: lambda _: pytest.fail("Images were not requested"),
        Stage.REVIEW: ReviewAgent(Model([assessment]), Grammar(), Images(), store),
    }).run(WorkflowRequest(goal="Draft a post", stages=[Stage.WRITING]))
    assert result.status == "needs_human_review"
    assert [task.stage for task in result.tasks] == [Stage.WRITING, Stage.REVIEW]
    assert result.tasks[-1].output.report == store.history[-1]


def test_retry_limit_reports_manual_review_and_blocks_scheduling():
    assessment = ModelAssessment(scores=scores(50), claims=[], issues=[], feedback="Improve clarity.")
    store = Store()
    result = Supervisor({
        Stage.WRITING: make_writer, Stage.REVIEW: ReviewAgent(Model([assessment]*2), Grammar(), Images(), store),
        Stage.SCHEDULING: lambda _: pytest.fail("Unapproved posts must not be scheduled"),
    }, max_attempts=2).run(WorkflowRequest(goal="Draft a post and schedule it"))
    assert result.status == "needs_human_review"
    assert result.tasks[-1].status == "blocked"
    assert store.history[-1].requires_human
    assert len(store.history) == 2


def test_language_tool_post_contract_and_plagiarism_signal():
    responses = iter([503, 200])
    def handler(request):
        assert request.url.path == "/v2/check"
        assert request.method == "POST"
        assert b"language=en-US" in request.content
        return httpx.Response(next(responses), json={"matches":[{"message":"Fix agreement", "rule":{"issueType":"grammar"}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert LanguageTool(client, "http://lt.test").issues("A grammar error", "English") == ["Fix agreement"]
    passage = " ".join(f"word{i}" for i in range(20))
    assert overlaps_research("Intro " + passage, [passage])


def test_real_review_history_and_published_pgvector_index():
    url = os.getenv("REVIEW_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Provide an isolated PostgreSQL database with pgvector for review testing")

    class Embeddings:
        def encode(self, texts, *, query=False):
            return [[1.0] + [0.0]*383 for _ in texts]

    engine = research_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            metadata.create_all(connection)
        store = PostgresReviewStore(engine, Embeddings(), "review-test")
        post_id = uuid4()
        store.index([PublishedPost(post_id=post_id, text="An earlier published post.")])
        assert store.is_duplicate(uuid4(), "A post similar to earlier content.")
        assert not store.is_duplicate(post_id, "The same post is excluded.")
        assert not PostgresReviewStore(engine, Embeddings(), "other").is_duplicate(uuid4(), "A workspace boundary.")
        ctx = context()
        ctx.previous_outputs[Stage.WRITING] = make_writer(ctx)
        agent = ReviewAgent(Model([ModelAssessment(
            scores=scores(95), claims=[], issues=[], feedback="Clear."
        )]*2), Grammar(), Images(), store)
        for attempt in (1,2):
            agent(ctx.model_copy(update={"attempt": attempt}))
        with engine.connect() as connection:
            attempts = connection.scalars(select(reviews.c.attempt).where(
                reviews.c.workflow_id == ctx.run_id).order_by(reviews.c.attempt)).all()
        assert attempts == [1,2]
    finally:
        engine.dispose()

def test_missing_attribution_in_publish_text_is_a_copyright_violation(tmp_path):
    from app.agents.review_checks import ImageInspector
    from app.integrations.image_search import CC_BY

    ctx = context()
    draft = make_writer(ctx).content.drafts[0]
    attachment = AttachedImage(
        post_id=draft.id, path="unused.jpg", source_url="https://example.org/source",
        original_image_url="https://example.org/image.jpg", downloaded_url="https://example.org/image.jpg",
        author="Example Creator", license="cc-by-4.0", license_url=CC_BY,
        attribution=f"Example Creator https://example.org/source {CC_BY} (resized).",
        width=1080, height=1350, file_size=1200, image_hash="aabbccddeeff0011", relevance=.8,
        publish_text=draft.publish_text, draft_fingerprint=sha256(draft.publish_text.encode()).hexdigest(),
    )
    assert ImageInspector(tmp_path, None, None).issues(draft, "instagram", attachment)[0].code == "copyright"
