# ============================================================
# Stream Bot — RSS Feed Parser & Monitor
# Handles RSS/Atom feeds: discovery, parsing, and dedup.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional
from urllib.parse import urlparse

import feedparser
import httpx

from app.core.timezone import parse_datetime_safe, to_utc
from app.services.proxy import get_proxy_config
from app.utils.retry import safe_call
from app.utils.url import absolutize
from config.settings import get_settings

logger = logging.getLogger(__name__)


# Common RSS URL paths to try if auto-discovery fails
_COMMON_RSS_PATHS = (
    "/feed",
    "/rss",
    "/rss.xml",
    "/feed.xml",
    "/atom.xml",
    "/index.xml",
    "/feeds/posts/default",
)


# ------------------------------------------------------------
# Feed item dataclass
# ------------------------------------------------------------
class FeedItem:
    def __init__(
        self,
        url: str,
        title: Optional[str] = None,
        published_at=None,
        thumbnail_url: Optional[str] = None,
    ):
        self.url = url
        self.title = title
        self.published_at = published_at
        self.thumbnail_url = thumbnail_url

    def __repr__(self) -> str:
        return f"<FeedItem title={self.title!r} url={self.url}>"


# ------------------------------------------------------------
# RSS discovery
# ------------------------------------------------------------
async def discover_rss(url: str) -> Optional[str]:
    """
    Try to auto-discover an RSS feed for the given site URL.
    1. Look for <link type="application/rss+xml"> in the HTML.
    2. Try common paths (/feed, /rss, etc.).
    """
    settings = get_settings()
    proxy = get_proxy_config()

    # Try fetching the base page to look for <link> tags
    try:
        async with httpx.AsyncClient(
            timeout=settings.request_timeout,
            follow_redirects=True,
            proxy=proxy.url if proxy.enabled else None,
        ) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                import re
                # Look for <link ... type="application/rss+xml" href="..."> (preserve original URL case)
                match = re.search(
                    r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]+href=["\']([^"\']+)["\']',
                    resp.text,
                    re.IGNORECASE,
                )
                if not match:
                    # Try reversed attribute order (href before type)
                    match = re.search(
                        r'<link[^>]+href=["\']([^"\']+)["\'][^>]+type=["\']application/(?:rss|atom)\+xml["\']',
                        resp.text,
                        re.IGNORECASE,
                    )
                if match:
                    feed_url = absolutize(url, match.group(1))
                    if feed_url:
                        logger.info("Discovered RSS feed via <link> tag: %s", feed_url)
                        return feed_url
    except Exception as exc:
        logger.debug("RSS discovery HTML fetch failed: %s", exc)

    # Try common paths
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"

    for path in _COMMON_RSS_PATHS:
        candidate = base + path
        try:
            async with httpx.AsyncClient(
                timeout=5,
                follow_redirects=True,
                proxy=proxy.url if proxy.enabled else None,
            ) as client:
                resp = await client.head(candidate)
                if resp.status_code == 405:
                    resp = await client.get(candidate)
                if resp.status_code == 200:
                    content_type = resp.headers.get("content-type", "").lower()
                    if "xml" in content_type or "rss" in content_type or "atom" in content_type:
                        logger.info("Discovered RSS feed via common path: %s", candidate)
                        return candidate
        except Exception:
            continue

    return None


# ------------------------------------------------------------
# Feed parsing
# ------------------------------------------------------------
def _parse_feed_sync(content: str | bytes) -> list[FeedItem]:
    """
    Parse RSS/Atom content and return a list of FeedItem.
    Blocking — call via asyncio.to_thread.
    """
    parsed = feedparser.parse(content)
    items = []

    if parsed.bozo and not parsed.entries:
        raise ValueError(f"Feed parse error: {parsed.bozo_exception}")

    for entry in parsed.entries:
        link = entry.get("link")
        if not link:
            continue

        title = entry.get("title")

        # Parse date
        published_at = None
        for date_field in ("published", "updated", "created"):
            date_str = entry.get(date_field)
            if date_str:
                published_at = parse_datetime_safe(date_str)
                if published_at:
                    break

        # Extract thumbnail
        thumbnail_url = None

        # 1. media:thumbnail
        media_thumb = entry.get("media_thumbnail")
        if media_thumb and isinstance(media_thumb, list):
            thumbnail_url = media_thumb[0].get("url")

        # 2. media:content
        if not thumbnail_url:
            media_content = entry.get("media_content")
            if media_content and isinstance(media_content, list):
                for mc in media_content:
                    if mc.get("medium") == "image" or mc.get("type", "").startswith("image/"):
                        thumbnail_url = mc.get("url")
                        break

        # 3. enclosures
        if not thumbnail_url:
            enclosures = entry.get("enclosures", [])
            for enc in enclosures:
                if enc.get("type", "").startswith("image/"):
                    thumbnail_url = enc.get("href") or enc.get("url")
                    break

        # 4. links with rel="enclosure" and type="image/*"
        if not thumbnail_url:
            for link_obj in entry.get("links", []):
                if link_obj.get("rel") == "enclosure" and link_obj.get("type", "").startswith("image/"):
                    thumbnail_url = link_obj.get("href")
                    break

        items.append(
            FeedItem(
                url=link,
                title=title,
                published_at=published_at,
                thumbnail_url=thumbnail_url,
            )
        )

    return items


async def parse_feed(url: str, content: Optional[str | bytes] = None) -> list[FeedItem]:
    """
    Fetch (if content not provided) and parse a feed URL.
    Returns a list of FeedItem.
    """
    settings = get_settings()
    proxy = get_proxy_config()

    if content is None:
        try:
            async with httpx.AsyncClient(
                timeout=settings.request_timeout,
                follow_redirects=True,
                proxy=proxy.url if proxy.enabled else None,
            ) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                content = resp.content
        except Exception as exc:
            logger.warning("Failed to fetch feed %s: %s", url, exc)
            return []

    result, err = await safe_call(
        asyncio.to_thread,
        _parse_feed_sync,
        content,
        log_errors=False,
    )

    if err:
        logger.warning("Failed to parse feed %s: %s", url, err)
        return []

    return result or []


# ------------------------------------------------------------
# Public API: process a site's feed
# ------------------------------------------------------------
async def fetch_new_items(
    site_url: str,
    rss_url: Optional[str] = None,
    since=None,
    max_items: Optional[int] = None,
) -> list[FeedItem]:
    """
    Get new feed items for a site.
    If rss_url is None, auto-discovers one.
    Filters out items older than `since` (a datetime) if provided.
    """
    settings = get_settings()

    feed_url = rss_url or await discover_rss(site_url)
    if not feed_url:
        logger.debug("No RSS feed found for %s", site_url)
        return []

    items = await parse_feed(feed_url)
    if not items:
        return []

    # Filter by `since` if given (normalize both to aware UTC to avoid naive/aware TypeError)
    if since is not None:
        since_utc = to_utc(since)
        filtered = []
        for item in items:
            if item.published_at is None:
                # If date is missing, we can't tell — include it
                filtered.append(item)
            elif to_utc(item.published_at) >= since_utc:
                filtered.append(item)
        items = filtered

    # Apply max limit
    limit = max_items or settings.max_posts_per_run
    return items[:limit]