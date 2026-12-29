from pathlib import Path
from threading import Lock
from collections.abc import Sequence

from app.agents.specialist import SpecialistUnavailable


class BgeEmbedder:
    def __init__(self, model_path: Path):
        self._path = model_path
        self._model = None
        self._lock = Lock()

    def encode(self, texts: Sequence[str], *, query: bool = False) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            try:
                if self._model is None:
                    from sentence_transformers import SentenceTransformer

                    self._model = SentenceTransformer(str(self._path), local_files_only=True, device="cpu")
                prefix = "Represent this sentence for searching relevant passages: " if query else ""
                return self._model.encode(
                    [prefix + text for text in texts], normalize_embeddings=True, show_progress_bar=False,
                ).tolist()
            except (OSError, RuntimeError, ValueError) as error:
                raise SpecialistUnavailable("The local embedding model is unavailable") from error
