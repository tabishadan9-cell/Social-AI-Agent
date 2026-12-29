"""Deterministic review checks and independent revalidation of attached assets."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Protocol
import re

import httpx
from PIL import Image, UnidentifiedImageError

from app.agents.specialist import SpecialistUnavailable
from app.agents.writer import DRAFT_BUDGETS, HASHTAG_BUDGETS, normalized, x_weight
from app.integrations.image_search import CC0, CC_BY, Candidate, LicenseVerifier
from app.integrations.research_web import PageUnavailable
from app.schemas.images import AttachedImage
from app.schemas.review import ReviewIssue
from app.schemas.writer import Draft, Platform
from app.tools.image_retrieval import Ranker, SIZES

CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:api[_ -]?key|password|access[_ -]?token)\s*[:=]\s*[^\s,;]{8,}"
    r"|\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b", re.I,
)
METRIC = re.compile(r"[$€£]\s*\d[\d,.]*|\b\d[\d,.]*\s*%")
TOKEN = re.compile(r"\w+", re.UNICODE)


def content_checks(draft: Draft, platform: Platform, publish_text: str, terms: list[str],
                   evidence: list[str], source_urls: set[str]) -> list[ReviewIssue]:
    issues = []
    def add(category, code, feedback, target="writing"):
        issues.append(ReviewIssue(category=category, code=code, target=target, feedback=feedback))
    limit = x_weight(publish_text) if platform == "x" else len(publish_text)
    if limit > DRAFT_BUDGETS[platform]:
        add("platform_optimization", "platform", "Shorten the full publish text, including any image credit.")
    tags = draft.hashtags
    if (len(tags) > HASHTAG_BUDGETS[platform] or len({normalized(tag) for tag in tags}) != len(tags)
            or any(not re.fullmatch(r"#[^\W\d]\w{0,48}", tag) for tag in tags)):
        add("platform_optimization", "platform", "Use distinct, valid hashtags within the platform budget.")
    if any(normalized(term) not in normalized(draft.publish_text) for term in terms):
        add("content_quality", "requirements", "Include the required terms from the brief in the publish text.")
    if CREDENTIAL.search(publish_text):
        add("content_quality", "privacy", "Remove the apparent credential or private key. Confirm the redacted version manually.")
    if set(draft.source_urls) - source_urls:
        add("factual_accuracy", "fabricated_information", "The draft cites a URL absent from the verified research.")
    claims = {"".join(match.split()) for match in METRIC.findall(draft.publish_text)}
    documented = {"".join(match.split()) for source in evidence for match in METRIC.findall(source)}
    if claims - documented:
        add("factual_accuracy", "unsupported_claim", "Verify the numerical claims against source evidence or remove them.", "research")
    return issues


def overlaps_research(publish_text: str, passages: list[str], phrase_size: int = 16) -> bool:
    words = TOKEN.findall(publish_text.casefold())
    phrases = {tuple(words[i:i+phrase_size]) for i in range(len(words)-phrase_size+1)}
    if not phrases:
        return False
    for passage in passages:
        source = TOKEN.findall(passage.casefold())
        if any(tuple(source[i:i+phrase_size]) in phrases for i in range(len(source)-phrase_size+1)):
            return True
    return False


class Grammar(Protocol):
    def issues(self, copy: str, language: str) -> list[str]: ...


class LanguageTool:
    """Use an operator-configured private LanguageTool service."""

    def __init__(self, client: httpx.Client, base_url: str):
        self.client = client
        self.url = base_url.rstrip("/") + "/v2/check"

    def issues(self, copy: str, language: str) -> list[str]:
        code = {
            "english": "en-US", "french": "fr", "german": "de", "spanish": "es",
            "portuguese": "pt", "italian": "it", "dutch": "nl",
        }.get(language.casefold(), language if re.fullmatch(r"[a-z]{2,3}(?:-[A-Z]{2})?", language) else "auto")
        try:
            response = self._check(copy, code)
            response.raise_for_status()
            matches = response.json()["matches"]
            if not isinstance(matches, list):
                raise ValueError("Invalid grammar response")
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
            raise SpecialistUnavailable("LanguageTool is unavailable") from error
        return list(dict.fromkeys(
            str(match.get("message", "Check grammar."))[:300] for match in matches[:25]
            if isinstance(match, dict) and isinstance(match.get("rule"), dict)
            and match["rule"].get("issueType") in {"grammar", "misspelling", "typographical"}
        ))[:6]


    def _check(self, copy: str, code: str) -> httpx.Response:
        payload = {"text": copy, "language": code}
        try:
            response = self.client.post(self.url, data=payload)
        except (httpx.TimeoutException, httpx.NetworkError):
            return self.client.post(self.url, data=payload)
        if response.status_code in {502, 503, 504}:
            return self.client.post(self.url, data=payload)
        return response


class ImageInspector:
    def __init__(self, root: Path, licenses: LicenseVerifier, ranker: Ranker, minimum_relevance: float = .22,
                 *, allow_unverified: bool = False):
        self.allow_unverified = allow_unverified
        self.root = root
        self.licenses = licenses
        self.ranker = ranker
        self.minimum_relevance = minimum_relevance

    def issues(self, draft: Draft, platform: Platform, attachment: AttachedImage | None) -> list[ReviewIssue]:
        def issue(code, message):
            return ReviewIssue(category="image_quality", code=code, target="images", feedback=message)
        if attachment is None:
            return [issue("image_quality", "Retrieve a relevant image for this draft.")]
        if (attachment.post_id != draft.id
                or attachment.draft_fingerprint != sha256(draft.publish_text.encode()).hexdigest()):
            return [issue("image_quality", "Refresh the image for the current draft version.")]
        expected_text = "\n\n".join(part for part in (draft.publish_text, attachment.attribution) if part)
        if attachment.license == "cc-by-4.0":
            credit = attachment.attribution or ""
            required = (attachment.author, attachment.source_url, CC_BY)
            if (not all(value and value in credit for value in required) or credit not in attachment.publish_text
                    or not any(word in credit.casefold() for word in ("resized", "adapted", "modified"))):
                return [issue("copyright", "The image is missing author, source, license or modification credit.")]
        if expected_text != attachment.publish_text:
            return [issue("image_quality", "Reattach the image without changing the original draft text.")]
        if attachment.license == "unverified":
            if not self.allow_unverified or attachment.license_url or attachment.attribution:
                return [issue("license_unverified", "The current image policy requires verified source metadata.")]
        else:
            expected_license = CC_BY if attachment.license == "cc-by-4.0" else CC0
            if attachment.license_url != expected_license:
                return [issue("copyright", "The declared image license and recorded license URL disagree.")]
            try:
                provenance = self.licenses.verify(Candidate(
                    attachment.original_image_url, attachment.source_url, draft.title, attachment.license_url,
                ))
            except PageUnavailable:
                return [issue("license_unverified", "Recheck reuse and modification rights at the original image source.")]
            if provenance.license != attachment.license or (
                attachment.license == "cc-by-4.0" and provenance.author != attachment.author
            ):
                return [issue("copyright", "The source license or creator no longer matches the attachment.")]
        if not re.fullmatch(r"[0-9a-f]{64}\.jpg", attachment.path):
            return [issue("image_quality", "Replace the attachment with a valid stored JPEG.")]
        try:
            root = self.root.resolve()
            file = (root / attachment.path).resolve()
            if (file.parent != root or not file.is_file() or file.stat().st_size != attachment.file_size
                    or attachment.file_size > 1_500_000):
                raise ValueError("Image metadata mismatch")
            data = file.read_bytes()
            if len(data) != attachment.file_size or sha256(data).hexdigest() + ".jpg" != attachment.path:
                raise ValueError("Image digest mismatch")
            with Image.open(BytesIO(data), formats=("JPEG",)) as image:
                if image.size != (attachment.width, attachment.height) or image.size != SIZES[platform]:
                    raise ValueError("Unexpected image dimensions")
                image.verify()
            with Image.open(BytesIO(data), formats=("JPEG",)) as image:
                image.load()
                relevance, suitable = self.ranker.score(image, draft.title + " " + draft.publish_text[:200])
        except (OSError, UnidentifiedImageError, ValueError, Image.DecompressionBombError):
            return [issue("image_quality", "Replace the damaged or incorrectly sized image.")]
        if not suitable:
            return [issue("safety", "The image failed the suitability check. Inspect it before release.")]
        if not self.minimum_relevance <= relevance <= 1:
            return [issue("image_quality", "Choose a sharper visual match for the post's main topic.")]
        return []
