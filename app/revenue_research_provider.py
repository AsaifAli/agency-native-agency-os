"""Controlled Firecrawl adapter for one public research source at a time.

The provider is an untrusted-content boundary, not a lead discovery or truth
verification service. It receives no client credentials or workspace data.
"""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

import httpx

from app.data_protection import DataProtectionBlocked, sanitize_text


ENDPOINT = "https://api.firecrawl.dev/v2/scrape"
MAX_CONTENT_CHARS = 20_000


class ResearchSourceUnavailable(RuntimeError):
    """The source could not be safely fetched; callers must not persist a draft."""


def _validate_source_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 1000:
        raise ResearchSourceUnavailable("Invalid source URL")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ResearchSourceUnavailable("Invalid source URL") from exc
    if (
        parsed.scheme != "https" or not host or parsed.username or parsed.password
        or port not in (None, 443) or parsed.fragment
    ):
        raise ResearchSourceUnavailable("Invalid source URL")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(
        (".local", ".internal", ".test", ".localhost")
    ):
        raise ResearchSourceUnavailable("Private source URL")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
    ):
        raise ResearchSourceUnavailable("Private source URL")
    return host


def fetch_public_research_source(
    url: str,
    *,
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Fetch and DPG-sanitize one public page using the fixed Firecrawl API.

    Redirect following is disabled for the API request. Firecrawl may resolve a
    page redirect internally; its final source URL must remain on the exact
    requested hostname or the result is rejected for manual review.
    """
    requested_host = _validate_source_url(url)
    key = api_key if api_key is not None else os.environ.get("FIRECRAWL_API_KEY", "")
    if not isinstance(key, str) or len(key.strip()) < 20:
        raise ResearchSourceUnavailable("Research source provider is not configured")
    try:
        with httpx.Client(timeout=httpx.Timeout(25.0, connect=5.0), follow_redirects=False, transport=transport) as client:
            response = client.post(
                ENDPOINT,
                headers={
                    "Authorization": f"Bearer {key.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "url": url,
                    "formats": ["markdown"],
                    "onlyMainContent": True,
                    "timeout": 20_000,
                },
            )
    except httpx.HTTPError as exc:
        raise ResearchSourceUnavailable("Research source provider transport failed") from exc

    if response.status_code in {408, 425, 429} or response.status_code >= 500:
        raise ResearchSourceUnavailable("Research source provider is temporarily unavailable")
    if response.status_code < 200 or response.status_code >= 300:
        raise ResearchSourceUnavailable("Research source provider rejected the request")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ResearchSourceUnavailable("Research source provider returned invalid data") from exc
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ResearchSourceUnavailable("Research source provider did not complete the fetch")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ResearchSourceUnavailable("Research source provider returned no page data")
    metadata = data.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    final_url = metadata.get("sourceURL") or url
    if not isinstance(final_url, str) or _validate_source_url(final_url) != requested_host:
        raise ResearchSourceUnavailable("Source redirected to a different host; manual review required")
    markdown = data.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        raise ResearchSourceUnavailable("Source contained no extractable text")
    truncated = len(markdown) > MAX_CONTENT_CHARS
    markdown = markdown[:MAX_CONTENT_CHARS]
    title = metadata.get("title")
    if not isinstance(title, str) or not title.strip():
        title = requested_host
    try:
        safe_title, _ = sanitize_text(title.strip()[:300])
        safe_content, _ = sanitize_text(markdown)
    except DataProtectionBlocked as exc:
        raise ResearchSourceUnavailable("Source content was blocked by data-protection policy") from exc
    if not safe_content.strip():
        raise ResearchSourceUnavailable("Source content was empty after data-protection filtering")
    return {
        "source_url": url,
        "title": safe_title,
        "content": safe_content,
        "content_truncated": truncated,
    }
