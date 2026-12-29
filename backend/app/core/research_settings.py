from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.models import DEFAULT_OLLAMA_MODEL


class ResearchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RESEARCH_")

    database_url: SecretStr | None = None
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    searxng_url: HttpUrl = HttpUrl("http://127.0.0.1:8888")
    model: str = DEFAULT_OLLAMA_MODEL
    rounds: int = Field(default=3, ge=1, le=4)
    deadline_seconds: int = Field(default=150, ge=30, le=600)
    excerpt_chars: int = Field(default=6000, ge=500, le=6000)
