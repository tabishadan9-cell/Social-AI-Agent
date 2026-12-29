from contextlib import ExitStack
from os import getenv

import httpx
from langchain_ollama import ChatOllama

from app.core.image_settings import ImageSettings
from app.database.images import LocalImageStore
from app.database.research import research_engine
from app.integrations.image_search import ImageSearch, LicenseVerifier, PublicImageFetch
from app.services.clip_ranker import ClipRanker
from app.tools.image_retrieval import ImageRetrieval, OllamaImagePlanner


def build_image_tool(settings: ImageSettings, stack: ExitStack) -> ImageRetrieval:
    if settings.database_url is None:
        raise ValueError("Configure IMAGE_DATABASE_URL to enable image retrieval")
    engine = research_engine(settings.database_url.get_secret_value())
    stack.callback(engine.dispose)
    api = stack.enter_context(httpx.Client(timeout=6, trust_env=False))
    public = stack.enter_context(httpx.Client(
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=16), trust_env=False,
    ))
    fetch = PublicImageFetch(public)
    search = ImageSearch(api, str(settings.openverse_url), str(settings.searxng_url), allow_cc_by=settings.allow_cc_by,
                         allow_unverified=settings.allow_unverified)
    planner = OllamaImagePlanner(ChatOllama(
        model=settings.model, base_url=str(settings.ollama_url), temperature=0,
        reasoning=False, num_predict=500, num_ctx=int(getenv("SOCIALAGENT_OLLAMA_CONTEXT", "8192")),
        client_kwargs={"timeout": int(getenv("SOCIALAGENT_OLLAMA_TIMEOUT", "60")), "trust_env": False},
    ))
    return ImageRetrieval(
        search, LicenseVerifier(fetch, allow_cc_by=settings.allow_cc_by), fetch,
        ClipRanker(settings.clip_path, photos_and_diagrams=settings.allow_unverified), planner,
        LocalImageStore(engine, settings.storage_path, settings.workspace),
        rounds=settings.rounds, allow_unverified=settings.allow_unverified,
    )
