# ============================================================
# Stream Bot — Layer 1.5: BeautifulSoup Static Pre-check
# Fast path: fetch raw HTML, look for stream links without a browser.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Optional

from bs4 import BeautifulSoup

from app.core.exceptions import ExtractionError, AntiBotBlockedError
from app.services.proxy import fetch_text_requests
from app.utils.retry import safe_call
from app.utils.url import absolutize, looks_like_stream_url
from config.settings import get_settings

logger = logging.getLogger(__name__)


# Regex to find stream URLs embedded inside <script> tags or raw HTML.
# Looks for m3u8 / mp4 / mpd with or without quotes.
_STREAM_URL_REGEX = re.compile(
    r'(?:https?:)?//[^\s"\'<>()\\;,}\]]+?\.(?:m3u8|mp4|mpd|mkv|webm|ts)(?:\?[^\s"\'<>()\\;,}\]]*)?',
    re.IGNORECASE,
)

# Common player iframe URL patterns
_PLAYER_IFRAME_HINTS = (
    "embed",
    "player",
    "iframe",
    "stream",
    "video",
    "watch",
)


def _parse_and_find(html: str, base_url: str) -> list[str]:
    """
    Parse HTML and return a list of candidate stream URLs.
    Deduplicates and absolutizes before returning.
    """
    found: list[str] = []
    seen: set[str] = set()

    def _add(candidate: Optional[str]) -> None:
        if not candidate:
            return
        absolute = absolutize(base_url, candidate)
        if not absolute:
            return
        if absolute in seen:
            return
        seen.add(absolute)
        found.append(absolute)

    soup = BeautifulSoup(html, "lxml")

    # 1. <video> and <source> tags
    for tag in soup.find_all(["video", "source"]):
        _add(tag.get("src"))
        _add(tag.get("data-src"))

    # 2. <iframe> tags (player embeds)
    for iframe in soup.find_all("iframe"):
        src = iframe.get("src") or iframe.get("data-src")
        if not src:
            continue
        src_lower = src.lower()
        if looks_like_stream_url(src) or any(h in src_lower for h in _PLAYER_IFRAME_HINTS):
            _add(src)

    # 3. <a> tags with direct media links
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if looks_like_stream_url(href):
            _add(href)

    # 4. Regex over raw HTML (catches JS-embedded URLs in <script> blocks)
    for match in _STREAM_URL_REGEX.finditer(html):
        candidate = match.group(0)
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        _add(candidate)

    return found


def _fetch_and_parse_sync(url: str) -> list[str]:
    """
    Blocking fetch + parse. Wrap in asyncio.to_thread when calling.
    """
    settings = get_settings()
    try:
        status, html = fetch_text_requests(url, timeout=settings.request_timeout)
    except Exception as exc:
        raise ExtractionError(
            f"Layer1.5 fetch failed: {exc}",
            context={"url": url},
        )

    if status in (403, 503):
        raise AntiBotBlockedError(
            f"Layer1.5 got HTTP {status}",
            context={"url": url, "status": status},
        )
    if status >= 400:
        raise ExtractionError(
            f"Layer1.5 HTTP {status}",
            context={"url": url, "status": status},
        )

    if not html or len(html) < 100:
        return []

    return _parse_and_find(html, url)


async def extract(url: str) -> list[str]:
    """
    Returns a list of candidate stream URLs found in the static HTML.
    An empty list means this layer found nothing (not necessarily an error).
    """
    start = time.monotonic()
    logger.debug("Layer1.5 (bs4) starting for %s", url)

    result, err = await safe_call(
        asyncio.to_thread,
        _fetch_and_parse_sync,
        url,
        log_errors=False,
    )

    elapsed = int((time.monotonic() - start) * 1000)

    if err is not None:
        if isinstance(err, (AntiBotBlockedError, ExtractionError)):
            raise err
        logger.debug("Layer1.5 (bs4) failed in %dms: %s", elapsed, err)
        return []

    if result:
        logger.info("Layer1.5 (bs4) found %d link(s) in %dms", len(result), elapsed)
    else:
        logger.debug("Layer1.5 (bs4) found nothing in %dms", elapsed)

    return result or []