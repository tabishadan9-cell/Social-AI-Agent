from pathlib import Path

from pydantic import HttpUrl, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Annotated

from app.core.models import DEFAULT_OLLAMA_MODEL

PROJECT = Path(__file__).resolve().parents[3]


class WriterSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WRITER_")

    database_url: SecretStr | None = None
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    model: str = DEFAULT_OLLAMA_MODEL
    embedding_path: Path = PROJECT / ".cache" / "models" / "bge-small-en-v1.5"
    workspace: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] = "local"
