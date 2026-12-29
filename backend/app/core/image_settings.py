from pathlib import Path
from typing import Annotated

from pydantic import Field, HttpUrl, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.models import DEFAULT_OLLAMA_MODEL
from app.core.writer_settings import PROJECT


class ImageSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IMAGE_", env_file=PROJECT / ".env", extra="ignore")

    database_url: SecretStr | None = None
    openverse_url: HttpUrl = HttpUrl("https://api.openverse.org/v1")
    searxng_url: HttpUrl = HttpUrl("http://127.0.0.1:8888")
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    model: str = DEFAULT_OLLAMA_MODEL
    clip_path: Path = PROJECT / ".cache" / "models" / "clip-vit-base-patch32"
    storage_path: Path = PROJECT / ".cache" / "post-images"
    workspace: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] = "local"
    allow_cc_by: bool = False
    allow_unverified: bool = True
    rounds: int = Field(default=2, ge=1, le=3)
