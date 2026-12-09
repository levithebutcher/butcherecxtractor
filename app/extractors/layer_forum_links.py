# ============================================================
# Stream Bot — Forum Multi-Link Extractor
# Specifically handles community/forum pages where multiple
# download/stream links are scattered across a single page.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from app.core.exceptions import ExtractionError
from app.services.proxy import fetch_text_requests
from app.utils.url import (
    absolutize,
    get_registered_domain,
    is_valid_url,
    link_priority_score,
    looks_like_stream_url,
    normalize_url,
)
from config.settings import get_settings

logger = logging.getLogger(__name__)

# Domains that frequently host file-sharing / mirror links
_HOSTING_DOMAINS = (
    "mega.nz", "mediafire.com", "drive.google.com", "dropbox.com",
    "gofile.io", "pixeldrain.com", "1fichier.com", "rapidgator.net",
    "uploadhaven.com", "anonfiles.com", "bayfiles.com",
)

# Keywords used to flag link text as a likely stream/mirror
_LINK_TEXT_HINTS = (
    "download", "watch", "stream", "play", "mirror", "server",
    "1080p", "720p", "480p", "360p", "hd", "sd", "full",
)


# ------------------------------------------------------------
# Heuristics
# ------------------------------------------------------------
def _is_mirror_link(url: str, text: str) -> bool:
    """Check if a link looks like a mirror/download link."""
    url_lower = url.lower()
    text_lower = (text or "").strip().lower()

    # Direct media file
    if looks_like_stream_url(url):
        return True

    # Known hosting domains
    domain = get_registered_domain(url)
    if domain and any(d in domain for d in _HOSTING_DOMAINS):
        return True

    # Keywords in the anchor text
    if any(kw in text_lower for kw in _LINK_TEXT_HINTS):
        return True

    return False


def _extract_from_html(html: str, base_url: str) -> list[dict]:
    """
    Parse the forum page and return a ranked list of candidate links.
    Each candidate is a dict with: url, text, score, is_mirror.
    """
    if not html or len(html) < 100:
        return []

    soup = BeautifulSoup(html, "lxml")
    candidates: dict[str, dict] = {}

    # 1. All anchor tags
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(strip=True) or ""

        absolute = absolutize(base_url, href)
        if not absolute:
            continue

        # Skip same-page anchors, mail, tel
        if absolute == base_url or absolute.startswith("javascript:"):
            continue

        # Clean up tracking for deduplication
        normalized = normalize_url(absolute)

        # Score the link
        score = link_priority_score(absolute)
        is_mirror = _is_mirror_link(absolute, text)

        # If it doesn't look like a mirror or stream, and has low score, skip
        if not is_mirror and score < 20:
            continue

        if normalized not in candidates:
            candidates[normalized] = {
                "url": absolute,
                "text": text[:100],  # Keep it short
                "score": score,
                "is_mirror": is_mirror,
            }
        else:
            # Keep the one with the higher score
            if score > candidates[normalized]["score"]:
                candidates[normalized]["score"] = score
                candidates[normalized]["text"] = text[:100]

    # 2. Look for embedded URLs inside script or code blocks (common on forums)
    script_urls = re.findall(
        r'(?:https?:)?//[^\s"\'<>()\\;,}\]]+?\.(?:m3u8|mp4|mkv|mpd|webm|ts)(?:\?[^\s"\'<>()\\;,}\]]*)?',
        html,
        re.IGNORECASE,
    )
    for raw_url in script_urls:
        if raw_url.startswith("//"):
            raw_url = "https:" + raw_url
        if not is_valid_url(raw_url):
            continue
        normalized = normalize_url(raw_url)
        if normalized not in candidates:
            candidates[normalized] = {
                "url": raw_url,
                "text": "[Embedded in script]",
                "score": link_priority_score(raw_url),
                "is_mirror": True,
            }

    # 3. Sort by score descending, then mirror status
    sorted_links = sorted(
        candidates.values(),
        key=lambda x: (x["score"], x["is_mirror"]),
        reverse=True,
    )

    return sorted_links


# ------------------------------------------------------------
# Main entry
# ------------------------------------------------------------
async def extract_links(url: str) -> list[dict]:
    """
    Fetch the forum page and return a list of candidate links.
    This layer doesn't try to find *the* stream link;
    it returns a ranked list that the user (or later layers) can choose from.
    """
    start = time.monotonic()
    logger.debug("Forum extractor starting for %s", url)

    settings = get_settings()

    def _fetch() -> list[dict]:
        try:
            status, html = fetch_text_requests(url, timeout=settings.request_timeout)
        except Exception as exc:
            raise ExtractionError(
                f"Forum fetch failed: {exc}",
                context={"url": url},
            )

        if status >= 400:
            raise ExtractionError(
                f"Forum fetch returned HTTP {status}",
                context={"url": url, "status": status},
            )

        return _extract_from_html(html, url)

    try:
        result = await asyncio.to_thread(_fetch)
    except Exception as exc:
        logger.debug("Forum extractor failed for %s: %s", url, exc)
        return []

    elapsed = int((time.monotonic() - start) * 1000)

    if result:
        logger.info("Forum extractor found %d link(s) in %dms", len(result), elapsed)
    else:
        logger.debug("Forum extractor found no links in %dms", elapsed)

    return result