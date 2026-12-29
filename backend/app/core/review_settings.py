from pydantic import HttpUrl, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Annotated

from app.core.models import DEFAULT_OLLAMA_MODEL
from app.schemas.review import ReviewPolicy


class ReviewSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REVIEW_", env_nested_delimiter="__")

    database_url: SecretStr | None = None
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    language_tool_url: HttpUrl = HttpUrl("http://127.0.0.1:8010")
    model: str = DEFAULT_OLLAMA_MODEL
    workspace: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] = "local"
    policy: ReviewPolicy = ReviewPolicy()
