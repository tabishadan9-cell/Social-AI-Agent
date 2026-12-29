from contextlib import ExitStack
from os import getenv

import httpx
from langchain_ollama import ChatOllama

from app.agents.review import OllamaReviewer, ReviewAgent
from app.agents.review_checks import ImageInspector, LanguageTool
from app.core.image_settings import ImageSettings
from app.core.review_settings import ReviewSettings
from app.core.writer_settings import WriterSettings
from app.database.research import research_engine
from app.database.review import PostgresReviewStore
from app.integrations.image_search import LicenseVerifier, PublicImageFetch
from app.rag.writer_embeddings import BgeEmbedder
from app.services.clip_ranker import ClipRanker


def build_review_agent(settings: ReviewSettings, stack: ExitStack, *, preferences: list[str] | None = None) -> ReviewAgent:
    if not settings.database_url:
        raise ValueError("Configure REVIEW_DATABASE_URL to enable review")
    engine = research_engine(settings.database_url.get_secret_value())
    stack.callback(engine.dispose)
    client = stack.enter_context(httpx.Client(timeout=httpx.Timeout(30, connect=5), trust_env=False, follow_redirects=False))
    public = stack.enter_context(httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=16), trust_env=False,
    ))
    images = ImageSettings()
    inspector = ImageInspector(images.storage_path, LicenseVerifier(
        PublicImageFetch(public), allow_cc_by=images.allow_cc_by,
    ), ClipRanker(images.clip_path, photos_and_diagrams=images.allow_unverified),
        allow_unverified=images.allow_unverified)
    model = ChatOllama(
        model=settings.model, base_url=str(settings.ollama_url), temperature=0,
        num_ctx=int(getenv("SOCIALAGENT_OLLAMA_CONTEXT", "32768")), num_predict=5000, reasoning=False,
        client_kwargs={"timeout": int(getenv("SOCIALAGENT_OLLAMA_TIMEOUT", "60")), "trust_env": False},
    )
    store = PostgresReviewStore(engine, BgeEmbedder(WriterSettings().embedding_path), settings.workspace, preferences)
    return ReviewAgent(
        OllamaReviewer(model), LanguageTool(client, str(settings.language_tool_url)),
        inspector, store, settings.policy,
    )
