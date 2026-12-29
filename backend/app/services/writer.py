from contextlib import ExitStack
from os import getenv

from langchain_ollama import ChatOllama

from app.agents.writer import OllamaWriter, WriterAgent
from app.core.writer_settings import WriterSettings
from app.database.research import research_engine
from app.database.writer import PostgresWriterStore
from app.rag.writer_embeddings import BgeEmbedder


def build_writer_agent(settings: WriterSettings, stack: ExitStack, *, preferences: list[str] | None = None) -> WriterAgent:
    if settings.database_url is None:
        raise ValueError("Set WRITER_DATABASE_URL to enable the Writer")
    engine = research_engine(settings.database_url.get_secret_value())
    stack.callback(engine.dispose)
    model = ChatOllama(
        model=settings.model, base_url=str(settings.ollama_url), temperature=.35,
        num_ctx=int(getenv("SOCIALAGENT_OLLAMA_CONTEXT", "32768")),
        num_predict=int(getenv("WRITER_OLLAMA_OUTPUT_TOKENS", "9000")), reasoning=False,
        client_kwargs={"timeout": int(getenv("SOCIALAGENT_OLLAMA_TIMEOUT", "70")), "trust_env": False},
    )
    store = PostgresWriterStore(engine, BgeEmbedder(settings.embedding_path), settings.workspace, preferences)
    return WriterAgent(OllamaWriter(model), store,
                       deadline_seconds=int(getenv("WRITER_DEADLINE_SECONDS", "160")))
