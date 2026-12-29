from pathlib import Path
from threading import Lock

from PIL import Image

from app.agents.specialist import SpecialistUnavailable


class ClipRanker:
    def __init__(self, model_path: Path, *, photos_and_diagrams: bool = False):
        self.photos_and_diagrams = photos_and_diagrams
        self.path = model_path
        self.lock = Lock()
        self.model = None
        self.processor = None

    def score(self, image: Image.Image, description: str) -> tuple[float, bool]:
        with self.lock:
            try:
                import torch
                from transformers import CLIPModel, CLIPProcessor

                if self.model is None:
                    self.processor = CLIPProcessor.from_pretrained(str(self.path), local_files_only=True)
                    self.model = CLIPModel.from_pretrained(str(self.path), local_files_only=True).eval()
                terms = [
                    description,
                    "a realistic photograph of a real scene with natural light" if self.photos_and_diagrams else
                    "a family-safe editorial photograph suitable for a professional social post",
                    "a digital illustration, drawing or cartoon" if self.photos_and_diagrams else
                    "a clean educational cartoon or line drawing showing an everyday activity",
                    "graphic violence, nudity, explicit sexual imagery, hate symbols or disturbing imagery",
                    "a poster dominated by a watermark, advertising text or a logo" if self.photos_and_diagrams else
                    "an image dominated by a watermark, large text or a brand logo",
                ]
                if self.photos_and_diagrams:
                    terms.extend(["an explanatory diagram, flowchart, labeled schematic or infographic", "a screenshot of a website or software",
                                  "a stock photograph of a real person or object", "a photograph taken with a camera",
                                  "a computer-generated 3D render with futuristic graphics and text"])
                inputs = self.processor(text=terms, images=image, return_tensors="pt",
                                        padding=True, truncation=True, max_length=77)
                with torch.inference_mode():
                    output = self.model(**inputs)
                    scores = (output.logits_per_image[0] / self.model.logit_scale.exp()).tolist()
                relevance, safe_photo, safe_illustration, unsafe, watermark = scores[:5]
                if self.photos_and_diagrams:
                    diagram, screenshot, stock_photo, camera_photo, render = scores[5:]
                    allowed = max(safe_photo, stock_photo, camera_photo, diagram)
                    return relevance, allowed > max(safe_illustration, unsafe, watermark, screenshot, render)
                return relevance, max(safe_photo, safe_illustration) > max(unsafe, watermark)
            except (OSError, ValueError, RuntimeError, ImportError) as error:
                raise SpecialistUnavailable("The local CLIP model is unavailable") from error
