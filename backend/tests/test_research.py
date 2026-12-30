from dataclasses import replace
from datetime import UTC, date, datetime
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.agents.research import Assessment, OllamaReasoner, QueryPlan, ResearchAgent
from app.agents.supervisor import Supervisor
from app.database.research import PostgresResearchStore, metadata, reports, research_engine
from app.integrations import research_web
from app.integrations.research_web import CrawlExtractor, Hit, Page, PageUnavailable, SearxSearch
from app.schemas.research import ResearchDetails, Source
from app.schemas.supervisor import Requirement, Stage, WorkflowRequest

QUOTE = "A reproducible workflow makes evaluation more reliable."
HITS = [Hit("https://docs.example.com/article#section", "Documentation"), Hit("https://example.org/study", "Study")]


def test_assessment_limits_source_ids_to_pages_with_evidence():
    class Model:
        def with_structured_output(self, schema, method):
            self.schema = schema
            return self

        def invoke(self, messages):
            return {
                "topic": "Evaluation", "angle": "Reproducibility",
                "findings": [
                    {"evidence_id": "S1.2", "credibility": "primary",
                     "reason": "Documentation", "requirement_ids": []},
                    {"evidence_id": "S2.1", "credibility": "primary",
                     "reason": "Unknown excerpt", "requirement_ids": []},
                    {"evidence_id": "S3.1", "credibility": "reject",
                     "reason": "Unreliable", "requirement_ids": []},
                ],
            }

    model = Model()
    result = OllamaReasoner(model).assess({"pages": [
        {"id": "S1", "excerpt": "New users can build for free through 12/31. " + QUOTE},
        {"id": "S2", "excerpt": "Too short."},
        {"id": "S3", "excerpt": QUOTE},
        {"id": "S4", "excerpt": QUOTE, "publisher": "example.org"},
        {"id": "S5", "excerpt": QUOTE, "publisher": "example.org"},
    ]})
    assert model.schema["$defs"]["IndexedFinding"]["properties"]["evidence_id"]["enum"] == [
        "S1.2", "S3.1", "S4.1"]
    assert [source.id for source in result.sources] == ["S1", "S3"]
    assert len(result.findings) == 1
    assert result.findings[0].evidence[0].source_id == "S1"
    assert result.findings[0].claim == result.findings[0].evidence[0].quote == QUOTE


class Search:
    def __init__(self):
        self.queries = []

    def search(self, query):
        self.queries.append(query)
        return [HITS[0]] if len(self.queries) == 1 else HITS


class Extractor:
    def __init__(self, *, duplicate=False, old=False):
        self.duplicate = duplicate
        self.old = old

    def extract(self, hit):
        publisher = "example.com" if hit == HITS[0] else "example.org"
        now = datetime.now(UTC)
        return Page(hit.url, hit.url.split("#")[0], hit.title, publisher, QUOTE,
                    "same" if self.duplicate else publisher, now,
                    date(2020, 1, 1) if self.old else now.date())


class Reasoner:
    def __init__(self, *, fake_quote=False, fresh=False):
        self.fake_quote = fake_quote
        self.fresh = fresh

    def plan(self, payload):
        assert payload["goal"].startswith("Research")
        return QueryPlan(queries=[f"workflow evaluation {len(payload['previous_queries'])}"],
                         additional_needs=[], maximum_age_days=30 if self.fresh else None)

    def assess(self, payload):
        return Assessment(
            sources=[{"id": page["id"], "credibility": "primary", "reason": "Original documentation or study"}
                     for page in payload["pages"]],
            findings=[{
                "claim": "Workflow evaluation is more reliable with reproducible inputs.",
                "evidence": [{"source_id": page["id"], "quote": "This quoted text was never on the page."
                              if self.fake_quote else QUOTE} for page in payload["pages"]],
                "requirement_ids": ["R1"],
            }],
            topics=[{"title": "Make workflows reproducible", "angle": "A practical checklist", "finding_numbers": [1]}],
        )


class Store:
    def __init__(self):
        self.reports = []

    def save(self, report):
        self.reports.append(report)


@pytest.mark.parametrize("valid", [True, False])
def test_single_publisher_assessment_checks_other_retrieved_pages(valid):
    class OnePublisher(Reasoner):
        def assess(self, payload):
            if payload["previous_findings"]:
                assert [page["publisher"] for page in payload["pages"]] == ["example.org"]
                self.fake_quote = not valid
            return super().assess({**payload, "pages": payload["pages"][:1]})

    search = Search()
    search.search = lambda query: HITS
    store = Store()
    agent = ResearchAgent(search, Extractor(), OnePublisher(), store, rounds=1)
    Supervisor({Stage.RESEARCH: agent}).run(WorkflowRequest(goal="Research workflow evaluation"))
    report = store.reports[0]
    assert report.status == ("sufficient" if valid else "insufficient")
    assert [source.publisher_domain for source in report.sources] == (
        ["example.com", "example.org"] if valid else ["example.com"])
    assert report.topics[0].finding_numbers == ([1, 2] if valid else [1])


def test_full_first_search_can_still_collect_an_independent_publisher():
    class ManyPages(Extractor):
        def extract(self, hit):
            page = super().extract(hit)
            return replace(page, publisher="example.com", digest=hit.url) if hit != HITS[1] else page

    search = Search()
    first = [Hit(f"https://example.com/{i}", "Documentation") for i in range(8)]
    search.search = lambda query: first if query.endswith("0") else [HITS[1]]
    store = Store()
    class LimitedReasoner(Reasoner):
        def assess(self, payload):
            pages = {page["publisher"]: page for page in payload["pages"]}
            return super().assess({**payload, "pages": list(pages.values())})

    agent = ResearchAgent(search, ManyPages(), LimitedReasoner(), store, rounds=2)
    Supervisor({Stage.RESEARCH: agent}).run(WorkflowRequest(goal="Research workflow evaluation"))
    assert store.reports[0].status == "sufficient"
    assert store.reports[0].rounds == 2


def test_research_iterates_saves_and_hands_citations_to_writer():
    store = Store()
    search = Search()
    agent = ResearchAgent(search, Extractor(), Reasoner(), store)

    def writer(context):
        report = context.previous_outputs[Stage.RESEARCH].research
        assert len(report.sources) == 2
        assert str(report.sources[0].original_url) == HITS[0].url
        assert report.topics[0].finding_numbers == [1]
        return {"title": "Draft", "body": "Draft based on verified research."}

    result = Supervisor({
        Stage.RESEARCH: agent, Stage.WRITING: writer,
        Stage.REVIEW: lambda _: {"approved": True, "feedback": "Clear."},
    }).run(WorkflowRequest(goal="Research and draft a post", stages=[Stage.WRITING], requirements=[
        Requirement(stage=Stage.RESEARCH, instruction="Find evaluation advice", required_terms=["evaluation"]),
    ]))
    assert result.status == "succeeded"
    assert search.queries == ["workflow evaluation 0", "workflow evaluation 1"]
    assert len(store.reports) == 1 and store.reports[0].id == result.id
    assert store.reports[0].status == "sufficient"


@pytest.mark.parametrize("options", ["duplicate", "stale", "fabricated_quote"])
def test_insufficient_research_is_persisted_and_never_delegated_to_writer(options):
    store = Store()
    agent = ResearchAgent(
        Search(), Extractor(duplicate=options == "duplicate", old=options == "stale"),
        Reasoner(fake_quote=options == "fabricated_quote", fresh=options == "stale"),
        store, rounds=2,
    )
    result = Supervisor({Stage.RESEARCH: agent, Stage.WRITING: lambda _: pytest.fail("Writer should be blocked")}).run(
        WorkflowRequest(goal="Research recent sources and draft a post" if options == "stale" else "Research and draft a post")
    )
    assert result.status == "failed"
    assert len(result.tasks[0].attempts) == 1
    assert result.tasks[0].output.research.rounds == 2
    assert store.reports[0].status == "insufficient"
    assert result.tasks[1].status == "blocked"


def test_extractor_uses_crawl4ai_and_preserves_url(monkeypatch):
    monkeypatch.setattr(research_web, "public_address", lambda host, port: "93.184.216.34")
    requests = []
    paragraph = "Research findings can support a well-documented result. " * 12

    def server(request):
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/old":
            return httpx.Response(302, headers={"Location": "/article"})
        return httpx.Response(200, text=(
            '<html><head><meta property="article:published_time" content="2025-01-01T00:00:00Z">'
            '</head><body><main><p>' + paragraph + '</p></main></body></html>'
        ), headers={"Content-Type": "text/html; charset=utf-8"})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        result = CrawlExtractor(client).extract(Hit("https://example.com/old#details", "Source"))
    assert result.original_url.endswith("/old#details")
    assert result.resolved_url == "https://example.com/article"
    assert result.published_on == date(2025, 1, 1)
    assert "well-documented result" in result.text
    assert all(request.url.host == "93.184.216.34" for request in requests)
    assert requests[-1].headers["Host"] == requests[-1].extensions["sni_hostname"] == "example.com"


def test_crawler_rejects_private_dns_and_honors_robots(monkeypatch):
    monkeypatch.setattr(research_web.socket, "getaddrinfo", lambda *a, **kw: [(None, None, None, None, ("127.0.0.1", 80))])
    with pytest.raises(PageUnavailable):
        research_web.public_address("example.com", 80)

    monkeypatch.setattr(research_web, "public_address", lambda host, port: "93.184.216.34")
    def server(request):
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")
    with httpx.Client(transport=httpx.MockTransport(server)) as client, pytest.raises(PageUnavailable):
        CrawlExtractor(client).extract(Hit("https://example.com/private", "Disallowed"))


def test_searxng_contract():
    def server(request):
        assert request.url.path == "/search"
        assert request.url.params["q"] == "workflow evaluation"
        assert request.url.params["format"] == "json"
        return httpx.Response(200, json={"results": [{"url": HITS[0].url, "title": HITS[0].title}]})
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        assert SearxSearch(client, "http://search.test").search("workflow evaluation") == HITS[:1]


def test_postgres_round_trip():
    database_url = os.getenv("RESEARCH_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Provide an isolated PostgreSQL database to test persistence")
    engine = research_engine(database_url)
    try:
        metadata.create_all(engine)
        report = ResearchDetails(id=uuid4(), status="insufficient", summary="Partial",
                                 sources=[], key_findings=[], topics=[], queries=["demo"], rounds=1, gaps=["Missing evidence"])
        store = PostgresResearchStore(engine)
        store.save(report)
        store.save(report.model_copy(update={"rounds": 2}))
        with engine.begin() as connection:
            row = connection.execute(select(reports.c.report).where(reports.c.workflow_id == report.id)).scalar_one()
            assert row["rounds"] == 2
    finally:
        engine.dispose()


def test_research_source_survives_workflow_checkpoint():
    source = Source(
        id="S1", original_url="https://example.org/source#details",
        resolved_url="https://example.org/source", publisher_domain="example.org",
        title="Source", retrieved_at=datetime.now(UTC), credibility="primary",
        credibility_reason="Original documentation",
    )
    serializer = JsonPlusSerializer(allowed_msgpack_modules=[Source])
    restored = serializer.loads_typed(serializer.dumps_typed(source))
    assert restored == source
    assert str(restored.resolved_url) == "https://example.org/source"
    assert restored.original_url.endswith("#details")
