from hashlib import sha256
from io import BytesIO
import json
import os
from uuid import uuid4

import httpx
from PIL import Image
import pytest
from sqlalchemy import insert, select, text

from app.agents.supervisor import Supervisor
from app.database.images import LocalImageStore, attachments, metadata
from app.database.research import research_engine
from app.database.writer import drafts, metadata as writer_metadata
from app.integrations import image_search
from app.integrations.image_search import CC0, CC_BY, Candidate, ImageSearch, LicenseVerifier, Provenance, PublicImageFetch
from app.integrations.research_web import PageUnavailable
from app.schemas.supervisor import Stage, WorkflowRequest, WritingOutput
from app.schemas.writer import Draft, WritingBatch, WritingPlan
from app.tools.image_retrieval import DuplicateImage, ImageRetrieval, QueryPlan, decode_image

IMAGE = "https://publisher.example/asset.png"
SOURCE = "https://publisher.example/catalog/item"


def png(color="navy"):
    stream = BytesIO()
    with Image.new("RGB", (1000, 800), color) as image:
        image.save(stream, format="PNG")
    return stream.getvalue()


def writer(context):
    draft = Draft(
        id=uuid4(), topic_number=1, variation=1, research_topic=None,
        title="AI workflows", hook="Start small.", body="Try one experiment.",
        caption="One experiment at a time.", hashtags=[], cta=None, image_prompt="A workflow diagram",
        finding_numbers=[], knowledge_numbers=[], source_urls=[], publish_text="Start small. Try one experiment.",
    )
    plan = WritingPlan(platform="instagram", count=1, variations=1, language="English",
                       tone="professional", audience="Engineers", content_type="post")
    return WritingOutput(title=draft.title, body=draft.publish_text,
                         content=WritingBatch(workflow_id=context.run_id, plan=plan, drafts=[draft]))


class Fakes:
    def __init__(self, *, unavailable=False):
        self.unavailable = unavailable
        self.queries = []
        self.assets = []

    def plan(self, payload):
        return QueryPlan(visual_brief="a workflow diagram", keywords=[f"workflow {len(payload['previous_queries'])}"])

    def search(self, query):
        self.queries.append(query)
        return [Candidate(f"{IMAGE}?id={len(self.queries)}", SOURCE, "Diagram")]

    def verify(self, candidate):
        if self.unavailable:
            raise PageUnavailable("Unknown license")
        return Provenance("cc-by-4.0", CC_BY, "Example Creator")

    def get(self, value, **kwargs):
        return value, png()

    def score(self, image, description):
        return .68, True

    def attach(self, attachment, data):
        if len(self.queries) == 1:
            raise DuplicateImage()
        self.assets.append((attachment, data))


def test_fallback_optimization_attribution_and_review_handoff():
    fake = Fakes()
    tool = ImageRetrieval(fake, fake, fake, fake, fake, fake)
    def review(context):
        batch = context.previous_outputs[Stage.WRITING].content
        images = context.previous_outputs[Stage.IMAGES].attached
        assert images[0].post_id == batch.drafts[0].id
        assert "Example Creator" in images[0].publish_text
        return {"approved": True, "feedback": "Ready"}
    result = Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool, Stage.REVIEW: review}).run(
        WorkflowRequest(goal="Draft a post and attach an image")
    )
    assert result.status == "succeeded"
    assert fake.queries == ["workflow 0", "workflow 1"]
    attachment, data = fake.assets[0]
    assert attachment.source_url == SOURCE
    assert attachment.path == sha256(data).hexdigest() + ".jpg"
    with Image.open(BytesIO(data)) as image:
        assert image.size == (1080, 1350) and image.format == "JPEG"


def test_photo_mode_keeps_the_source_without_claiming_a_license(tmp_path):
    from app.agents.review_checks import ImageInspector

    fake = Fakes(unavailable=True)
    tool = ImageRetrieval(fake, fake, fake, fake, fake, fake, allow_unverified=True)
    result = Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool}).run(
        WorkflowRequest(goal="Draft a post with a photo", stages=[Stage.WRITING, Stage.IMAGES])
    )
    draft = result.tasks[0].output.content.drafts[0]
    image, data = fake.assets[0]
    assert image.source_url == SOURCE and image.license == "unverified"
    assert image.license_url == "" and image.attribution is None
    (tmp_path / image.path).write_bytes(data)
    assert not ImageInspector(tmp_path, fake, fake, allow_unverified=True).issues(draft, "instagram", image)
    assert ImageInspector(tmp_path, fake, fake).issues(draft, "instagram", image)[0].code == "license_unverified"


def test_diagram_search_ranks_by_post_relevance_and_keeps_unverified_source(tmp_path):
    from app.agents.review_checks import ImageInspector

    queries = []
    def handler(request):
        assert request.url.params["categories"] == "images"
        assert "license" not in request.url.params
        queries.append(request.url.params["q"])
        if queries[-1].endswith("photo"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"results": [
            {"img_src": IMAGE + "?unrelated", "url": SOURCE, "title": "Weather diagram"},
            {"img_src": "https://www.shutterstock.com/preview.jpg", "url": SOURCE, "title": "Workflow"},
            {"img_src": IMAGE, "url": SOURCE, "title": "AI workflow flowchart"},
        ]})

    class Diagrams(Fakes):
        def get(self, value, **kwargs):
            return value, png("red" if value.endswith("?unrelated") else "navy")

        def score(self, image, description):
            assert "AI workflows" in description
            return (.1 if image.getpixel((500, 400))[0] > 100 else .65), True

        def attach(self, attachment, data):
            (tmp_path / attachment.path).write_bytes(data)

    fake = Diagrams(unavailable=True)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        search = ImageSearch(client, "https://openverse.test/v1", "https://searx.test",
                             allow_cc_by=False, allow_unverified=True)
        tool = ImageRetrieval(search, fake, fake, fake, fake, fake, allow_unverified=True)
        result = Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool}).run(
            WorkflowRequest(goal="Draft a post with a diagram", stages=[Stage.WRITING, Stage.IMAGES])
        )
    assert queries == ["workflow 0 diagram", "workflow 0 photo"]
    image = result.tasks[1].output.attached[0]
    assert image.original_image_url == IMAGE
    assert image.source_url == SOURCE and image.license == "unverified"
    draft = result.tasks[0].output.content.drafts[0]
    assert not ImageInspector(tmp_path, fake, fake, allow_unverified=True).issues(draft, "instagram", image)


def test_duplicate_images_allow_another_group_of_candidates():
    class DuplicateFirstGroup(Fakes):
        def search(self, query):
            return [Candidate(f"{IMAGE}?id={index}", SOURCE, "Diagram") for index in range(9)]

        def attach(self, attachment, data):
            if not attachment.original_image_url.endswith("id=8"):
                raise DuplicateImage("Already used")
            self.assets.append((attachment, data))

    fake = DuplicateFirstGroup()
    tool = ImageRetrieval(fake, fake, fake, fake, fake, fake, rounds=1)
    result = Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool}).run(
        WorkflowRequest(goal="Draft a post with a photo", stages=[Stage.WRITING, Stage.IMAGES])
    )
    assert result.tasks[1].status == "succeeded"
    assert len(fake.assets) == 1


def test_unlicensed_assets_exhaust_round_budget_and_block_review():
    fake = Fakes(unavailable=True)
    tool = ImageRetrieval(fake, fake, fake, fake, fake, fake, rounds=2)
    result = Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool}).run(
        WorkflowRequest(goal="Draft a post with a photo")
    )
    assert result.status == "failed"
    assert result.tasks[1].output.status == "unavailable"
    assert result.tasks[2].status == "blocked"
    assert len(result.tasks[1].attempts) == 1
    assert len(fake.queries) == 2 and not fake.assets


def test_image_license_requires_asset_specific_metadata_and_approved_license():
    class SourcePage:
        license = CC0
        image = IMAGE
        content_url = IMAGE
        def get(self, value, **kwargs):
            data = json.dumps({"@type": "ImageObject", "contentUrl": self.content_url,
                               "license": self.license, "creator": {"name": "Example Creator"}})
            return value, ('<script type="application/ld+json">'+data+'</script>').encode()
    page = SourcePage()
    verify = LicenseVerifier(page, allow_cc_by=False)
    assert verify.verify(Candidate(IMAGE, SOURCE, "Image", CC0)).license == "cc0"
    with pytest.raises(PageUnavailable):
        verify.verify(Candidate(IMAGE, SOURCE, "Image", CC_BY))
    page.content_url = IMAGE + "?different"
    with pytest.raises(PageUnavailable):
        verify.verify(Candidate(IMAGE, SOURCE, "Image"))
    page.content_url, page.license = IMAGE, CC_BY
    with pytest.raises(PageUnavailable):
        verify.verify(Candidate(IMAGE, SOURCE, "Image"))
    assert LicenseVerifier(page, allow_cc_by=True).verify(Candidate(IMAGE, SOURCE, "Image")).author == "Example Creator"
    page.license = "https://creativecommons.org/licenses/by-nd/4.0/"
    with pytest.raises(PageUnavailable):
        LicenseVerifier(page, allow_cc_by=True).verify(Candidate(IMAGE, SOURCE, "Image"))


def test_both_search_providers_contribute_candidates():
    def handler(request):
        if request.url.host == "openclipart.org":
            return httpx.Response(200, text="<html></html>")
        if request.url.host == "openverse.test":
            assert request.url.params["license"] == "cc0"
            return httpx.Response(200, json={"results": [{"url": IMAGE, "foreign_landing_url": SOURCE,
                                                        "title": "Image", "license_url": CC0}]})
        if request.url.host == "commons.wikimedia.org":
            assert request.url.params["iiurlwidth"] == "1280"
            return httpx.Response(200, json={"query": {"pages": [{
                "title": "File:Workflow.jpg", "imageinfo": [{
                    "thumburl": "https://upload.wikimedia.org/thumb.jpg",
                    "extmetadata": {"LicenseUrl": {"value": CC0}},
                }],
            }]}})
        assert request.url.params["categories"] == "images"
        return httpx.Response(200, json={"results": [{"img_src": IMAGE+"?alternate", "url": SOURCE}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        hits = ImageSearch(client, "https://openverse.test/v1", "https://searx.test", allow_cc_by=False).search("workflow")
    assert [hit.image_url for hit in hits] == ["https://upload.wikimedia.org/thumb.jpg", IMAGE, IMAGE+"?alternate"]



def test_openclipart_requires_an_exact_cc0_export_from_the_artwork_page():
    source = "https://openclipart.org/detail/42/editorial"
    asset = "https://openclipart.org/image/800px/42"

    class Page:
        export = "/image/800px/42?disposition=attachment"
        license = CC0

        def get(self, value, **kwargs):
            artwork = {"@type": "VisualArtwork", "license": self.license, "image": {
                "@type": "ImageObject", "license": self.license,
                "url": "https://openclipart.org/download/42/editorial.svg",
            }}
            markup = f'<a href="{self.export}" download>PNG</a><script type="application/ld+json">{json.dumps(artwork)}</script>'
            return value, markup.encode()

    page = Page()
    verifier = LicenseVerifier(page, allow_cc_by=False)
    assert verifier.verify(Candidate(asset, source, "Editorial", CC0)).license_url == CC0
    page.export = "/image/800px/43?disposition=attachment"
    with pytest.raises(PageUnavailable):
        verifier.verify(Candidate(asset, source, "Editorial", CC0))


def test_commons_thumbnail_must_match_authoritative_metadata():
    thumbnail = "https://upload.wikimedia.org/wikipedia/commons/thumb/diagram.jpg"
    source = "https://commons.wikimedia.org/wiki/File:Diagram.jpg"

    class Commons:
        def get(self, value, **kwargs):
            assert httpx.URL(value).params["iiurlwidth"] == "1280"
            return value, json.dumps({"query": {"pages": [{"imageinfo": [{
                "url": "https://upload.wikimedia.org/wikipedia/commons/diagram.jpg",
                "thumburl": thumbnail,
                "extmetadata": {"LicenseUrl": {"value": CC_BY}, "Artist": {"value": "<b>Creator</b>"}},
            }]}]}}).encode()

    verifier = LicenseVerifier(Commons(), allow_cc_by=True)
    assert verifier.verify(Candidate(thumbnail, source, "Diagram", CC_BY)).author == "Creator"
    with pytest.raises(PageUnavailable):
        verifier.verify(Candidate(thumbnail + "?different", source, "Diagram", CC_BY))

def test_wikipedia_fallback_verifies_only_the_exact_shared_commons_image():
    asset = "https://upload.wikimedia.org/wikipedia/commons/a/a1/Diagram.jpg"
    source = "https://commons.wikimedia.org/wiki/File:Diagram.jpg"

    class Fetch:
        repository = "shared"

        def get(self, value, **kwargs):
            url = httpx.URL(value)
            if url.host == "commons.wikimedia.org":
                raise PageUnavailable("Address lookup failed")
            assert url.host == "en.wikipedia.org"
            assert url.params["titles"] == "File:Diagram.jpg"
            return value, json.dumps({"query": {"pages": [{
                "imagerepository": self.repository,
                "imageinfo": [{"url": asset + "?utm_source=en.wikipedia.org",
                               "extmetadata": {"LicenseUrl": {"value": CC_BY},
                                               "Artist": {"value": "Creator"}}}],
            }]}}).encode()

    fetch = Fetch()
    verifier = LicenseVerifier(fetch, allow_cc_by=True)
    assert verifier.verify(Candidate(asset, source, "Diagram", CC_BY)).author == "Creator"
    with pytest.raises(PageUnavailable):
        verifier.verify(Candidate(asset + "?other=value", source, "Diagram", CC_BY))
    fetch.repository = "local"
    with pytest.raises(PageUnavailable):
        verifier.verify(Candidate(asset, source, "Diagram", CC_BY))


def test_download_checks_redirect_and_size_and_decoded_content(monkeypatch):
    def public(host, port):
        if host == "private.example":
            raise PageUnavailable("Non-public address")
        return "93.184.216.34"
    monkeypatch.setattr(image_search, "public_address", public)
    def handler(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "publisher.example"
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location":"https://private.example/path"})
        return httpx.Response(200, stream=httpx.ByteStream(b"x"*30), headers={"Content-Type":"image/png"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetch = PublicImageFetch(client)
        with pytest.raises(PageUnavailable, match="Non-public"):
            fetch.get("https://publisher.example/redirect", kinds=("image/png",), max_bytes=100)
        with pytest.raises(PageUnavailable, match="size limit"):
            fetch.get(IMAGE, kinds=("image/png",), max_bytes=19)
        with pytest.raises(PageUnavailable):
            fetch.get("https://user:secret@publisher.example/an-image", kinds=("image/png",), max_bytes=100)
    with pytest.raises(PageUnavailable):
        decode_image(b"not an image")


def test_real_attachment_storage_and_perceptual_duplicate_detection(tmp_path):
    url = os.getenv("IMAGE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Provide an isolated PostgreSQL database with pgvector for image storage testing")
    fake = Fakes()
    tool = ImageRetrieval(fake, fake, fake, fake, fake, fake)
    Supervisor({Stage.WRITING: writer, Stage.IMAGES: tool}).run(WorkflowRequest(goal="Draft a post with a photo"))
    image, data = fake.assets[0]
    second = image.model_copy(update={"post_id": uuid4()})
    engine = research_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            writer_metadata.create_all(conn)
            metadata.create_all(conn)
            conn.execute(insert(drafts), [
                {"id": item.post_id, "workflow_id": uuid4(), "workspace": "media-test", "status": "draft",
                 "payload": {"publish_text": "Start small. Try one experiment."}, "embedding": [1]+[0]*383}
                for item in (image, second)
            ])
        store = LocalImageStore(engine, tmp_path, "media-test")
        store.attach(image, data)
        with pytest.raises(DuplicateImage):
            store.attach(second, data)
        with engine.connect() as conn:
            row = conn.execute(select(attachments.c.payload).where(attachments.c.post_id == image.post_id)).scalar_one()
        assert row["original_image_url"] == image.original_image_url
        assert (tmp_path / row["path"]).read_bytes() == data
    finally:
        engine.dispose()

def test_review_revision_refreshes_attachment_before_review_runs_again():
    fake = Fakes()
    stage = ImageRetrieval(fake, fake, fake, fake, fake, fake)
    revisions = []
    audits = []
    def revise(context):
        result = writer(context)
        original = result.content.drafts[0]
        if context.revision_feedback:
            original = original.model_copy(update={
                "id": revisions[0], "publish_text": "Try a new workflow experiment and share what you learn.",
            })
            result = result.model_copy(update={
                "content": result.content.model_copy(update={"drafts": [original]}),
            })
        revisions.append(original.id)
        return result

    def review(context):
        draft = context.previous_outputs[Stage.WRITING].content.drafts[0]
        image = context.previous_outputs[Stage.IMAGES].attached[0]
        assert image.post_id == draft.id
        audits.append(image.draft_fingerprint)
        return {"approved": len(audits) == 2, "feedback": "Change the opening and reassess the visual."}

    result = Supervisor({Stage.WRITING: revise, Stage.IMAGES: stage, Stage.REVIEW: review}).run(
        WorkflowRequest(goal="Draft a post with a photo")
    )
    assert result.status == "succeeded"
    assert len(set(audits)) == 2 and len(set(revisions)) == 1
    assert [attempt.status for attempt in result.tasks[1].attempts] == ["passed", "passed"]
