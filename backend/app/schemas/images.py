from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ImageContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttachedImage(ImageContract):
    post_id: UUID
    path: str
    source_url: str
    original_image_url: str
    downloaded_url: str
    author: str | None
    license: Literal["cc0", "cc-by-4.0", "unverified"]
    license_url: str
    attribution: str | None
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    file_size: int = Field(gt=0)
    image_hash: str
    relevance: float = Field(ge=-1, le=1)
    publish_text: str
    draft_fingerprint: str


class UnavailableImage(ImageContract):
    post_id: UUID
    reason: str


class ImageOutput(ImageContract):
    status: Literal["complete", "partial", "unavailable"]
    attached: list[AttachedImage] = Field(default_factory=list, max_length=9)
    unavailable: list[UnavailableImage] = Field(default_factory=list, max_length=9)
