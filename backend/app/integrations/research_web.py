from dataclasses import dataclass
from datetime import UTC, date, datetime
import hashlib
import ipaddress
import re
import socket
from time import monotonic
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
from crawl4ai.content_scraping_strategy import LXMLWebScrapingStrategy
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
from lxml import etree, html

USER_AGENT = "SocialAgentResearch"


@dataclass(frozen=True)
class Hit:
    url: str
    title: str


@dataclass(frozen=True)
class Page:
    original_url: str
    resolved_url: str
    title: str
    publisher: str
    text: str
    digest: str
    retrieved_at: datetime
    published_on: date | None


class SearchUnavailable(Exception):
    pass


class PageUnavailable(Exception):
    pass


class SearxSearch:
    def __init__(self, client: httpx.Client, base_url: str, limit: int = 5):
        self.client = client
        self.url = base_url.rstrip("/") + "/search"
        self.limit = limit

    def search(self, query: str) -> list[Hit]:
        try:
            response = self.client.get(self.url, params={
                "q": query, "format": "json", "categories": "general", "safesearch": 1,
            })
            response.raise_for_status()
            rows = response.json()["results"]
            if not isinstance(rows, list):
                raise ValueError("Invalid search results")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise SearchUnavailable("Search service request failed") from error
        return [
            Hit(row["url"], str(row.get("title") or "")[:500])
            for row in rows[:self.limit]
            if isinstance(row, dict) and isinstance(row.get("url"), str)
        ]


def public_url(value: str) -> httpx.URL:
    if len(value) > 2048 or any(ord(char) < 32 for char in value):
        raise PageUnavailable("Invalid URL")
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError) as error:
        raise PageUnavailable("Invalid URL") from error
    if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
            or url.port not in (None, 443 if url.scheme == "https" else 80)):
        raise PageUnavailable("Unsupported URL")
    return url.copy_with(fragment=None)


def public_address(host: str, port: int) -> str:
    try:
        addresses = {ipaddress.ip_address(item[4][0]) for item in
                     socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, ValueError) as error:
        raise PageUnavailable("Address lookup failed") from error
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise PageUnavailable("Non-public address")
    return str(min(addresses, key=lambda ip: (ip.version, int(ip))))


def publication_date(raw_html: str) -> date | None:
    document = html.fromstring(raw_html)
    for value in document.xpath(
        '//meta[@property="article:published_time" or @itemprop="datePublished"]/@content'
        ' | //*[@itemprop="datePublished"]/@datetime'
    ):
        try:
            published = date.fromisoformat(value[:10])
        except ValueError:
            continue
        if published <= datetime.now(UTC).date():
            return published
    return None


class CrawlExtractor:
    """Fetch validated public HTML, then clean it offline with Crawl4AI."""

    def __init__(self, client: httpx.Client):
        self.client = client

    def _fetch(self, url: httpx.URL, deadline: float, robots: RobotFileParser | None = None):
        for _ in range(4):
            if monotonic() >= deadline:
                raise PageUnavailable("Page deadline exceeded")
            if robots and not robots.can_fetch(USER_AGENT, str(url)):
                raise PageUnavailable("Page disallows this crawler")
            host = url.raw_host.decode()
            address = public_address(host, url.port or (443 if url.scheme == "https" else 80))
            try:
                # Pin the public address while preserving the HTTP host and TLS identity.
                with self.client.stream(
                    "GET", url.copy_with(host=address),
                    headers={"Host": host, "User-Agent": USER_AGENT,
                             "Connection": "close", "Accept-Encoding": "identity"},
                    extensions={"sni_hostname": host}, follow_redirects=False,
                    timeout=max(.1, min(5, deadline - monotonic())),
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise PageUnavailable("Missing redirect destination")
                        target = public_url(urljoin(str(url), location))
                        if target.host != url.host or target.scheme != url.scheme:
                            raise PageUnavailable("Cross-origin redirect")
                        url = target
                        continue
                    if robots is None and response.status_code in {404, 410}:
                        return url, ""
                    response.raise_for_status()
                    if robots and not response.headers.get("content-type", "").lower().startswith(
                        ("text/html", "application/xhtml+xml")
                    ):
                        raise PageUnavailable("Expected an HTML page")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise PageUnavailable("Unexpected encoding")
                    data = bytearray()
                    for chunk in response.iter_bytes(chunk_size=8192):
                        if monotonic() >= deadline or len(data) + len(chunk) > (1_500_000 if robots else 128_000):
                            raise PageUnavailable("Page exceeds fetch limits")
                        data.extend(chunk)
                    return url, data.decode("utf-8", errors="replace")
            except httpx.HTTPError as error:
                raise PageUnavailable("Page request failed") from error
        raise PageUnavailable("Too many redirects")

    def extract(self, hit: Hit) -> Page:
        url = public_url(hit.url)
        deadline = monotonic() + 12
        _, rules = self._fetch(url.copy_with(path="/robots.txt", query=None), deadline)
        robots = RobotFileParser()
        robots.parse(rules.splitlines())
        resolved, markup = self._fetch(url, deadline, robots)
        if not markup.strip():
            raise PageUnavailable("Empty page")
        try:
            scraped = LXMLWebScrapingStrategy().scrap(str(resolved), markup)
            markdown = DefaultMarkdownGenerator().generate_markdown(
                scraped.cleaned_html, base_url=str(resolved), citations=False,
                options={"ignore_images": True, "ignore_links": True},
            ).raw_markdown
            if not isinstance(markdown, str):
                raise PageUnavailable("Page could not be converted to text")
            published_on = publication_date(markup)
        except (etree.Error, ValueError, TypeError) as error:
            raise PageUnavailable("Page could not be parsed") from error
        content = " ".join(markdown.split())
        if len(content) < 160:
            raise PageUnavailable("Too little page content")
        publisher = ".".join(resolved.host.lower().rstrip(".").split(".")[-2:])
        return Page(
            hit.url, str(resolved), " ".join(hit.title.split()) or resolved.host, publisher,
            content[:6000], hashlib.sha256(content.casefold().encode()).hexdigest(),
            datetime.now(UTC), published_on,
        )
