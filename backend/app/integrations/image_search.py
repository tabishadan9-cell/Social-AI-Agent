"""Search for images and verify license metadata when required."""

from itertools import zip_longest

from dataclasses import dataclass
import json
import re
from time import monotonic
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
from lxml import etree, html

from app.integrations.research_web import PageUnavailable, public_address, public_url

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_THUMB_WIDTH = 1280
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
OPENCLIPART = "https://openclipart.org"
IMAGE_USER_AGENT = "SocialAgentAI/1.0 (licensed editorial image retrieval)"


def commons_asset(value: str) -> httpx.URL | None:
    try:
        url = public_url(value)
    except PageUnavailable:
        return None
    if (url.host not in {"upload.wikimedia.org", "thumb.wikimedia.org"} or url.scheme != "https"
            or not url.path.startswith("/wikipedia/commons/")
            or set(url.params) - {"utm_source", "utm_campaign", "utm_content"}):
        return None
    return url.copy_with(query=None)


CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
LICENSES = {CC0: "cc0", CC_BY: "cc-by-4.0"}


@dataclass(frozen=True)
class Candidate:
    image_url: str
    source_url: str
    title: str
    advertised_license: str | None = None
    author: str | None = None


@dataclass(frozen=True)
class Provenance:
    license: str
    license_url: str
    author: str | None


def license_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    canonical = re.sub(r"/deed\.[A-Za-z_-]+/?$", "/", value).rstrip("/") + "/"
    if canonical.startswith("http://creativecommons.org/"):
        canonical = "https://" + canonical.removeprefix("http://")
    return canonical if canonical in LICENSES else None


# These search results use branded previews, even when the title omits the watermark.
STOCK_PREVIEWS = ("shutterstock.com", "istockphoto.com", "gettyimages.com", "dreamstime.com", "depositphotos.com")


class ImageSearch:
    def __init__(self, client: httpx.Client, openverse_url: str, searx_url: str, *, allow_cc_by: bool, allow_unverified: bool = False):
        self.client = client
        self.openverse_url = openverse_url.rstrip("/") + "/images/"
        self.searx_url = searx_url.rstrip("/") + "/search"
        self.allow_unverified = allow_unverified
        self.allow_cc_by = allow_cc_by

    def search(self, query: str) -> list[Candidate]:
        if self.allow_unverified:
            return self._visual_search(query)
        results_by_provider = [self._openclipart_search(query)]
        for url, params, image_key, source_key in (
            (self.openverse_url, {"q": query, "license": "cc0,by" if self.allow_cc_by else "cc0",
                                  "mature": "false", "page_size": 8}, "url", "foreign_landing_url"),
            (self.searx_url, {"q": query, "format": "json", "categories": "images", "safesearch": 2},
             "img_src", "url"),
        ):
            try:
                response = self.client.get(url, params=params)
                response.raise_for_status()
                rows = response.json()["results"]
                if not isinstance(rows, list):
                    continue
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                continue
            candidates = []
            for row in rows[:8]:
                if not isinstance(row, dict) or row.get("mature") or row.get("unstable__sensitivity"):
                    continue
                image, source = row.get(image_key), row.get(source_key)
                if isinstance(image, str) and isinstance(source, str):
                    candidates.append(Candidate(
                        image, source, str(row.get("title") or "Image")[:200],
                        row.get("license_url"), str(row["creator"])[:200] if row.get("creator") else None,
                    ))
            results_by_provider.append(candidates)
        commons = self._commons_search(query) or self._shared_commons_search(query) or self._indexed_commons_search(query)
        results_by_provider.insert(0, commons)
        return [hit for rank in zip_longest(*results_by_provider) for hit in rank if hit is not None]

    def _visual_search(self, query: str) -> list[Candidate]:
        try:
            response = self.client.get(self.searx_url, params={
                "q": query, "format": "json", "categories": "images", "safesearch": 2,
            })
            response.raise_for_status()
            rows = response.json()["results"]
            if not isinstance(rows, list):
                return []
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return []
        candidates = []
        for row in rows[:40]:
            if not isinstance(row, dict) or row.get("mature") or row.get("unstable__sensitivity"):
                continue
            image, source = row.get("img_src"), row.get("url")
            if not isinstance(image, str) or not isinstance(source, str):
                continue
            title = str(row.get("title") or "Image")[:200]
            if re.search(r"\b(?:clipart|cartoon|logo|icon|screenshot|watermarked?)\b", title, re.I):
                continue
            try:
                host = urlsplit(image).hostname or ""
            except ValueError:
                continue
            if any(host == domain or host.endswith("." + domain) for domain in STOCK_PREVIEWS):
                continue
            candidates.append(Candidate(image, source, title))
        return candidates[:16]

    def _openclipart_search(self, query: str) -> list[Candidate]:
        try:
            response = self.client.get(
                OPENCLIPART + "/search/", params={"query": query},
                headers={"User-Agent": IMAGE_USER_AGENT},
            )
            response.raise_for_status()
            document = html.fromstring(response.content)
            results = {}
            for path in document.xpath('//a[starts-with(@href, "/detail/")]/@href')[:60]:
                match = re.fullmatch(r"/detail/([0-9]+)(?:/([a-zA-Z0-9-]+))?/?", path)
                if not match:
                    continue
                identifier, slug = match.groups()
                if slug and re.search(r'(?:^|-)(?:logo|watermark)(?:-|$)', slug, re.I):
                    continue
                results.setdefault(identifier, Candidate(
                    f"{OPENCLIPART}/image/800px/{identifier}", OPENCLIPART + path,
                    slug.replace("-", " ") if slug else "Openclipart illustration", CC0,
                ))
            return list(results.values())[:6]
        except (httpx.HTTPError, ValueError, etree.LxmlError):
            return []

    def _shared_commons_search(self, query: str) -> list[Candidate]:
        try:
            response = self.client.get(self.searx_url, params={
                "q": f"site:commons.wikimedia.org/wiki/File: {query}",
                "format": "json", "categories": "general", "safesearch": 2,
            })
            response.raise_for_status()
            titles = {}
            for result in response.json()["results"][:20]:
                try:
                    url = public_url(result.get("url", ""))
                except (PageUnavailable, AttributeError, TypeError):
                    continue
                if (url.host == "commons.wikimedia.org" and url.scheme == "https"
                        and url.path.startswith("/wiki/File:")
                        and url.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))):
                    titles[url.path.removeprefix("/wiki/")] = None
            if not titles:
                return []
            metadata = self.client.get(WIKIPEDIA_API, params={
                "action": "query", "titles": "|".join(titles), "prop": "imageinfo",
                "iiprop": "url|extmetadata", "iiurlwidth": COMMONS_THUMB_WIDTH,
                "iiextmetadatafilter": "LicenseUrl|Restrictions",
                "format": "json", "formatversion": 2,
            }, headers={"User-Agent": IMAGE_USER_AGENT})
            metadata.raise_for_status()
            candidates = []
            for page in metadata.json().get("query", {}).get("pages", []):
                if page.get("imagerepository") != "shared" or not page.get("imageinfo"):
                    continue
                info = page["imageinfo"][0]
                meta = info.get("extmetadata", {})
                license = license_url(meta.get("LicenseUrl", {}).get("value"))
                if license is None or (license == CC_BY and not self.allow_cc_by) or meta.get("Restrictions", {}).get("value"):
                    continue
                asset = commons_asset(info.get("thumburl") or info.get("url") or "")
                if asset:
                    title = page["title"]
                    source = "https://commons.wikimedia.org/wiki/" + quote(title.replace(" ", "_"), safe=":")
                    candidates.append(Candidate(str(asset), source, title.removeprefix("File:"), license))
            return candidates[:8]
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
            return []

    def _indexed_commons_search(self, query: str) -> list[Candidate]:
        try:
            response = self.client.get(self.openverse_url, params={
                "q": query, "source": "wikimedia", "mature": "false", "page_size": 20,
                "license": "cc0,by" if self.allow_cc_by else "cc0",
            })
            response.raise_for_status()
            rows = response.json()["results"]
            candidates = []
            for row in rows:
                if not isinstance(row, dict) or row.get("mature") or row.get("unstable__sensitivity"):
                    continue
                license = license_url(row.get("license_url"))
                if license is None or (license == CC_BY and not self.allow_cc_by):
                    continue
                asset = commons_asset(row.get("url") or "")
                if not asset or not asset.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    continue
                if asset.path.startswith("/wikipedia/commons/thumb/"):
                    continue
                filename = asset.path.rsplit("/", 1)[-1]
                source = "https://commons.wikimedia.org/wiki/File:" + quote(filename)
                candidates.append(Candidate(str(asset), source, str(row.get("title") or filename)[:200], license))
            return candidates[:8]
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
            return []

    def _commons_search(self, query: str) -> list[Candidate]:
        try:
            response = self.client.get(COMMONS_API, params={
                "action": "query", "generator": "search", "gsrsearch": query,
                "gsrnamespace": 6, "gsrlimit": 12, "prop": "imageinfo",
                "iiprop": "url|extmetadata", "iiurlwidth": COMMONS_THUMB_WIDTH,
                "iiextmetadatafilter": "LicenseUrl|Restrictions",
                "format": "json", "formatversion": 2,
            }, headers={"User-Agent": IMAGE_USER_AGENT})
            response.raise_for_status()
            pages = response.json().get("query", {}).get("pages", [])
            candidates = []
            for page in pages:
                if not page.get("imageinfo"):
                    continue
                info = page["imageinfo"][0]
                meta = info.get("extmetadata", {})
                url = license_url(meta.get("LicenseUrl", {}).get("value"))
                if url is None or (url == CC_BY and not self.allow_cc_by):
                    continue
                if meta.get("Restrictions", {}).get("value"):
                    continue
                image = info.get("thumburl") or info.get("url")
                title = page.get("title", "")
                if isinstance(image, str) and title.startswith("File:"):
                    source = "https://commons.wikimedia.org/wiki/" + quote(title.replace(" ", "_"), safe=":")
                    candidates.append(Candidate(image, source, title.removeprefix("File:"), url))
            return candidates
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
            return []


class PublicImageFetch:
    def __init__(self, client: httpx.Client):
        self.client = client

    def get(self, value: str, *, kinds: tuple[str, ...], max_bytes: int) -> tuple[str, bytes]:
        url = public_url(value)
        deadline = monotonic() + 10
        for _ in range(4):
            if url.scheme != "https" or monotonic() >= deadline:
                raise PageUnavailable("HTTPS and a bounded fetch are required")
            host = url.raw_host.decode()
            address = public_address(host, 443)
            try:
                with self.client.stream(
                    "GET", url.copy_with(host=address),
                    headers={"Host": host, "Connection": "close", "Accept-Encoding": "identity",
                             "User-Agent": IMAGE_USER_AGENT},
                    extensions={"sni_hostname": host},
                    follow_redirects=False, timeout=max(.1, min(4, deadline - monotonic())),
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise PageUnavailable("Missing redirect URL")
                        url = public_url(urljoin(str(url), location))
                        continue
                    response.raise_for_status()
                    kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                    if kind not in kinds or response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise PageUnavailable("Unsupported response encoding or media type")
                    size = response.headers.get("content-length", "")
                    if size.isdecimal() and int(size) > max_bytes:
                        raise PageUnavailable("Response is oversized")
                    data = bytearray()
                    for chunk in response.iter_raw():
                        if monotonic() >= deadline:
                            raise PageUnavailable("Response exceeded the download deadline")
                        if len(data) + len(chunk) > max_bytes:
                            raise PageUnavailable("Response exceeded the download size limit")
                        data.extend(chunk)
                    return str(url), bytes(data)
            except httpx.HTTPStatusError as error:
                raise PageUnavailable(f"Publisher returned HTTP {error.response.status_code}") from error
            except httpx.HTTPError as error:
                raise PageUnavailable("Public download connection failed") from error
        raise PageUnavailable("Redirect limit exceeded")


class LicenseVerifier:
    def __init__(self, fetch: PublicImageFetch, *, allow_cc_by: bool):
        self.fetch = fetch
        self.allow_cc_by = allow_cc_by

    def verify(self, candidate: Candidate) -> Provenance:
        source, image = public_url(candidate.source_url), public_url(candidate.image_url)
        if source.scheme != "https" or image.scheme != "https":
            raise PageUnavailable("Source and image must use HTTPS")
        if source.host == "openclipart.org":
            verified, author = self._openclipart(source, image)
        elif source.host == "commons.wikimedia.org" and source.path.startswith("/wiki/File:"):
            verified, author = self._commons(source.path, str(image))
        else:
            verified, author = self._json_ld(str(source), str(image))
        advertised = candidate.advertised_license
        if not verified or (advertised is not None and license_url(advertised) != verified):
            raise PageUnavailable("Image license could not be verified at its source")
        if verified == CC_BY and (not self.allow_cc_by or not author):
            raise PageUnavailable("Attribution licensing is disabled or creator information is missing")
        return Provenance(LICENSES[verified], verified, author)

    def _openclipart(self, source: httpx.URL, image: httpx.URL) -> tuple[str | None, str | None]:
        item = re.fullmatch(r"/detail/([0-9]+)(?:/[a-zA-Z0-9-]+)?/?", source.path)
        if not item or source.query or image != httpx.URL(f"{OPENCLIPART}/image/800px/{item[1]}"):
            return None, None
        resolved, data = self.fetch.get(str(source), kinds=("text/html", "application/xhtml+xml"), max_bytes=700_000)
        page = public_url(resolved)
        if page.host != source.host or not re.fullmatch(rf"/detail/{item[1]}(?:/[a-zA-Z0-9-]+)?/?", page.path):
            return None, None
        try:
            document = html.fromstring(data)
        except (ValueError, etree.LxmlError):
            return None, None
        linked = document.xpath('//a[@download]/@href')
        if not any(urljoin(resolved, path) in {str(image), str(image) + "?disposition=attachment"} for path in linked):
            return None, None
        for block in document.xpath('//script[@type="application/ld+json"]/text()')[:10]:
            try:
                artwork = json.loads(block)
                original = artwork["image"]
                vector = public_url(original["url"])
                if (artwork["@type"] == "VisualArtwork" and original["@type"] == "ImageObject"
                        and vector.scheme == "https" and vector.host == source.host
                        and vector.path.startswith(f"/download/{item[1]}/") and vector.path.endswith(".svg")
                        and license_url(artwork["license"]) == license_url(original["license"]) == CC0):
                    artist = original.get("author") or {}
                    author = artist.get("name") if isinstance(artist, dict) else None
                    return CC0, author[:200] if isinstance(author, str) and author else None
            except (PageUnavailable, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
        return None, None

    def _commons(self, path: str, image: str) -> tuple[str | None, str | None]:
        api = httpx.URL(COMMONS_API, params={
            "action": "query", "titles": unquote(path.removeprefix("/wiki/")), "prop": "imageinfo",
            "iiprop": "url|extmetadata", "iiurlwidth": COMMONS_THUMB_WIDTH,
            "iiextmetadatafilter": "LicenseUrl|Artist|Restrictions",
            "format": "json", "formatversion": 2,
        })
        shared = False
        try:
            _, data = self.fetch.get(str(api), kinds=("application/json",), max_bytes=350_000)
        except PageUnavailable:
            if commons_asset(image) is None:
                raise
            fallback = httpx.URL(WIKIPEDIA_API, params=api.params)
            _, data = self.fetch.get(str(fallback), kinds=("application/json",), max_bytes=350_000)
            shared = True
        try:
            page = json.loads(data)["query"]["pages"][0]
            if shared and page.get("imagerepository") != "shared":
                return None, None
            info = page["imageinfo"][0]
            asset = commons_asset(image)
            if not any(isinstance(info.get(key), str) and (
                str(public_url(info[key])) == image or
                (asset is not None and commons_asset(info[key]) == asset)
            ) for key in ("url", "thumburl")):
                return None, None
            meta = info.get("extmetadata", {})
            if meta.get("Restrictions", {}).get("value"):
                return None, None
            raw_author = meta.get("Artist", {}).get("value") or ""
            author = html.fragment_fromstring(raw_author, create_parent=True).text_content().strip()
            return license_url(meta.get("LicenseUrl", {}).get("value")), author[:200] or None
        except (KeyError, TypeError, IndexError, ValueError, AttributeError, etree.LxmlError):
            return None, None

    def _json_ld(self, source: str, image: str) -> tuple[str | None, str | None]:
        resolved, data = self.fetch.get(source, kinds=("text/html", "application/xhtml+xml"), max_bytes=700_000)
        if public_url(resolved).host != public_url(image).host:
            return None, None
        try:
            document = html.fromstring(data)
        except (ValueError, etree.LxmlError):
            return None, None
        for block in document.xpath('//script[@type="application/ld+json"]/text()')[:20]:
            try:
                parsed = json.loads(block)
            except (ValueError, RecursionError):
                continue
            queue = [parsed]
            for _ in range(150):
                if not queue:
                    break
                item = queue.pop(0)
                if isinstance(item, list):
                    queue.extend(item[:50])
                elif isinstance(item, dict):
                    kind = item.get("@type")
                    if (kind in ("ImageObject", "https://schema.org/ImageObject")
                            or isinstance(kind, list) and "ImageObject" in kind):
                        content = item.get("contentUrl")
                        if isinstance(content, str):
                            try:
                                matches = str(public_url(urljoin(resolved, content))) == image
                            except PageUnavailable:
                                matches = False
                            if matches:
                                author = item.get("creator") or item.get("author")
                                if isinstance(author, dict):
                                    author = author.get("name")
                                return license_url(item.get("license")), author.strip()[:200] if isinstance(author, str) else None
                    queue.extend(value for value in item.values() if isinstance(value, (dict, list)))
        return None, None
