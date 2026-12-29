"""Build and own the Research Agent's service clients."""

from contextlib import ExitStack
from os import getenv

import httpx
from langchain_ollama import ChatOllama

from app.agents.research import OllamaReasoner, ResearchAgent
from app.core.research_settings import ResearchSettings
from app.database.research import PostgresResearchStore, research_engine
from app.integrations.research_web import CrawlExtractor, SearxSearch


def build_research_agent(settings: ResearchSettings, stack: ExitStack) -> ResearchAgent:
    if settings.database_url is None:
        raise ValueError("Set RESEARCH_DATABASE_URL to enable research")
    engine = research_engine(settings.database_url.get_secret_value())
    stack.callback(engine.dispose)
    search_client = stack.enter_context(httpx.Client(timeout=8, trust_env=False))
    public_client = stack.enter_context(httpx.Client(
        trust_env=False, limits=httpx.Limits(max_keepalive_connections=0, max_connections=16),
    ))
    model = ChatOllama(
        model=settings.model, base_url=str(settings.ollama_url), temperature=0,
        num_ctx=int(getenv("SOCIALAGENT_OLLAMA_CONTEXT", "32768")), num_predict=int(getenv("RESEARCH_OLLAMA_OUTPUT_TOKENS", "2500")), reasoning=False,
        keep_alive=getenv("RESEARCH_OLLAMA_KEEP_ALIVE"),
        client_kwargs={"timeout": int(getenv("SOCIALAGENT_OLLAMA_TIMEOUT", "40")), "trust_env": False},
    )
    return ResearchAgent(
        SearxSearch(search_client, str(settings.searxng_url)),
        CrawlExtractor(public_client), OllamaReasoner(model),
        PostgresResearchStore(engine), rounds=settings.rounds,
        deadline_seconds=settings.deadline_seconds, excerpt_chars=settings.excerpt_chars,
    )
