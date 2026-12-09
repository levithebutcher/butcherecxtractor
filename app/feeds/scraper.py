# ============================================================
# Stream Bot — HTML Scraper for Non-RSS Sites
# Extracts daily posts from websites that don't provide RSS.
# Uses BeautifulSoup + our timezone helpers to find "today's" posts.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from app.core.timezone import parse_date_safe, today_local, is_today
from app.services.proxy import fetch_text_requests
from app.utils.retry import safe_call
from app.utils.url import absolutize, get_registered_domain, normalize_url
from config.settings import get_settings

logger = logging.getLogger(__name__)


class ScrapedPost:
    def __init__(
        self,
        url: str,
        title: Optional[str] = None,
        published_date=None,
        thumbnail_url: Optional[str] = None,
    ):
        self.url = url
        self.title = title
        self.published_date = published_date  # datetime.date object
        self.thumbnail_url = thumbnail_url

    def __repr__(self) -> str:
        return f"<ScrapedPost title={self.title!r} date={self.published_date}>"


# ------------------------------------------------------------
# Heuristic extraction
# ------------------------------------------------------------
def _extract_posts_from_html(html: str, base_url: str) -> list[ScrapedPost]:
    """
    Parse HTML and try to find post/article links with dates.
    This is a generic heuristic parser — works for many blogs/forums.
    """
    if not html or len(html) < 100:
        return []

    soup = BeautifulSoup(html, "lxml")
    posts: list[ScrapedPost] = []
    seen_urls: set[str] = set()

    # Common containers for posts/articles on blogs/forums
    containers = soup.find_all(
        ["article", "div", "li"],
        class_=re.compile(
            r"(post|article|entry|item|thread|topic|card|story|blog|news)",
            re.IGNORECASE,
        ),
    )

    # Fallback: if no containers found, just look at direct <a> tags
    if not containers:
        containers = [soup]

    for container in containers:
        # Find the main link
        link_tag = container.find("a", href=True)
        if not link_tag:
            continue

        href = link_tag["href"]
        absolute = absolutize(base_url, href)
        if not absolute:
            continue

        # Skip same page or obvious non-post links
        if absolute == base_url or absolute.startswith(("javascript:", "mailto:", "#")):
            continue

        # Normalize to prevent duplicates
        normalized = normalize_url(absolute)
        if normalized in seen_urls:
            continue

        # Try to find a title
        title = link_tag.get_text(strip=True)
        if not title and link_tag.find("img"):
            title = link_tag.find("img").get("alt", "")

        # Try to find a date inside this container
        published_date = None

        # 1. Look for <time datetime="...">
        time_tag = container.find("time")
        if time_tag:
            dt_str = time_tag.get("datetime") or time_tag.get_text(strip=True)
            published_date = parse_date_safe(dt_str)

        # 2. Look for common date class names
        if not published_date:
            for date_cls in ("date", "published", "post-date", "entry-date", "meta"):
                date_tag = container.find(class_=re.compile(date_cls, re.I))
                if date_tag:
                    published_date = parse_date_safe(date_tag.get_text(strip=True))
                    if published_date:
                        break

        # 3. Look for date pattern in the container text
        if not published_date:
            text_content = container.get_text(" ", strip=True)
            # Regex for common date formats (e.g., "08 Dec 2026", "2026-12-08")
            date_match = re.search(
                r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2})\b",
                text_content,
            )
            if date_match:
                published_date = parse_date_safe(date_match.group(1))

        # Try to find a thumbnail
        thumbnail_url = None
        img_tag = container.find("img")
        if img_tag:
            src = img_tag.get("src") or img_tag.get("data-src")
            if src:
                thumbnail_url = absolutize(base_url, src)

        posts.append(
            ScrapedPost(
                url=absolute,
                title=title,
                published_date=published_date,
                thumbnail_url=thumbnail_url,
            )
        )
        seen_urls.add(normalized)

    return posts


# ------------------------------------------------------------
# Main entry
# ------------------------------------------------------------
def _fetch_and_scrape_sync(
    url: str,
    only_today: bool = True,
) -> list[ScrapedPost]:
    settings = get_settings()
    try:
        status, html = fetch_text_requests(url, timeout=settings.request_timeout)
    except Exception as exc:
        logger.warning("Scraper fetch failed for %s: %s", url, exc)
        return []

    if status >= 400:
        logger.warning("Scraper got HTTP %d for %s", status, url)
        return []

    posts = _extract_posts_from_html(html, url)

    if only_today:
        today = today_local()
        filtered = []
        for p in posts:
            if p.published_date is None:
                # If we can't determine the date, we include it as a fallback
                filtered.append(p)
            elif p.published_date == today:
                filtered.append(p)
        return filtered

    return posts


async def scrape_new_posts(
    url: str,
    only_today: bool = True,
    max_posts: Optional[int] = None,
) -> list[ScrapedPost]:
    """
    Scrape a website for today's posts (or all posts if only_today=False).
    Deduplication against seen_urls is handled by the caller (scheduler).
    """
    settings = get_settings()
    logger.debug("Scraper starting for %s (only_today=%s)", url, only_today)

    result, err = await safe_call(
        asyncio.to_thread,
        _fetch_and_scrape_sync,
        url,
        only_today,
        log_errors=False,
    )

    if err:
        logger.warning("Scraper failed for %s: %s", url, err)
        return []

    posts = result or []
    limit = max_posts or settings.max_posts_per_run
    return posts[:limit]