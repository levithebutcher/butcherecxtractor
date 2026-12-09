# ============================================================
# Stream Bot — Deduplication Logic
# Prevents the same URL/post from being processed or notified twice.
# Uses the `seen_urls` table with URL-hash as the key.
# ============================================================

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.timezone import now_local, to_utc
from app.db.models import Post, SeenURL
from app.db.session import get_session
from app.utils.url import normalize_url, url_hash

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Basic check / mark
# ------------------------------------------------------------
async def is_seen(url: str) -> bool:
    """
    Return True if this URL has already been seen (any site).
    Uses the normalized hash so tracking params don't cause false negatives.
    """
    h = url_hash(url)
    async with get_session() as session:
        result = await session.execute(
            select(SeenURL.url_hash).where(SeenURL.url_hash == h)
        )
        return result.scalar_one_or_none() is not None


async def mark_seen(
    url: str,
    *,
    site_id: Optional[int] = None,
) -> bool:
    """
    Mark a URL as seen.

    Returns:
        True  -> newly inserted
        False -> already existed (no-op)
    """
    h = url_hash(url)
    normalized = normalize_url(url)

    async with get_session() as session:
        # Fast path: already exists
        existing = await session.execute(
            select(SeenURL.url_hash).where(SeenURL.url_hash == h)
        )
        if existing.scalar_one_or_none() is not None:
            return False

        session.add(
            SeenURL(url_hash=h, url=normalized, site_id=site_id)
        )
        try:
            await session.flush()
            return True
        except IntegrityError:
            # Race condition: another task inserted it between check and insert
            await session.rollback()
            return False


async def mark_many_seen(
    urls: Iterable[str],
    *,
    site_id: Optional[int] = None,
) -> int:
    """
    Bulk-mark multiple URLs as seen in one transaction.
    Returns the number of newly inserted rows.

    Useful for the "first run baseline" case: on the first check of a site,
    we mark all existing posts as seen without notifying anyone.
    """
    urls = list(urls)
    if not urls:
        return 0

    # Deduplicate input by hash, keeping the first occurrence
    unique: dict[str, str] = {}
    for u in urls:
        h = url_hash(u)
        if h not in unique:
            unique[h] = normalize_url(u)

    inserted = 0
    async with get_session() as session:
        # Fetch which hashes already exist
        existing_result = await session.execute(
            select(SeenURL.url_hash).where(SeenURL.url_hash.in_(unique.keys()))
        )
        existing = set(existing_result.scalars().all())

        new_rows = [
            SeenURL(url_hash=h, url=norm, site_id=site_id)
            for h, norm in unique.items()
            if h not in existing
        ]
        if new_rows:
            session.add_all(new_rows)
            try:
                await session.flush()
                inserted = len(new_rows)
            except IntegrityError:
                await session.rollback()
                # Fall back to per-row inserts with fresh ORM instances
                for row in new_rows:
                    try:
                        async with get_session() as s2:
                            s2.add(
                                SeenURL(
                                    url_hash=row.url_hash,
                                    url=row.url,
                                    site_id=row.site_id,
                                )
                            )
                            await s2.flush()
                            inserted += 1
                    except IntegrityError:
                        continue
    return inserted


# ------------------------------------------------------------
# Post-level dedup (site-scoped)
# ------------------------------------------------------------
async def is_post_known(site_id: int, url: str) -> bool:
    """
    Check whether a specific site has already recorded this post.
    More precise than global `is_seen` when the same URL appears
    on multiple sites and you want per-site tracking.
    """
    h = url_hash(url)
    async with get_session() as session:
        result = await session.execute(
            select(Post.id).where(
                Post.site_id == site_id, Post.url_hash == h
            )
        )
        return result.scalar_one_or_none() is not None


async def filter_new_urls(
    site_id: int,
    urls: Iterable[str],
) -> list[str]:
    """
    Given a list of URLs from a site, return only the ones not yet seen
    (either globally or for this site). Preserves input order.
    """
    urls = list(urls)
    if not urls:
        return []

    # Map hash -> original URL (preserve order)
    hash_to_url: dict[str, str] = {}
    order: list[str] = []
    for u in urls:
        h = url_hash(u)
        if h not in hash_to_url:
            hash_to_url[h] = u
            order.append(h)

    hashes = list(hash_to_url.keys())

    async with get_session() as session:
        # Check global seen_urls
        seen_result = await session.execute(
            select(SeenURL.url_hash).where(SeenURL.url_hash.in_(hashes))
        )
        globally_seen = set(seen_result.scalars().all())

        # Check site-specific posts
        posts_result = await session.execute(
            select(Post.url_hash).where(
                Post.site_id == site_id, Post.url_hash.in_(hashes)
            )
        )
        site_seen = set(posts_result.scalars().all())

    known = globally_seen | site_seen
    return [hash_to_url[h] for h in order if h not in known]


# ------------------------------------------------------------
# Cleanup / maintenance
# ------------------------------------------------------------
async def prune_old_seen_urls(older_than_days: int = 90) -> int:
    """
    Delete seen_urls older than N days to keep the table small.
    Returns the number of rows deleted.

    Default 90 days: after that, it's unlikely a post will reappear,
    and if it does, re-notifying once is acceptable.
    """
    cutoff_local = now_local() - timedelta(days=older_than_days)
    cutoff_utc = to_utc(cutoff_local)

    async with get_session() as session:
        result = await session.execute(
            delete(SeenURL).where(SeenURL.first_seen_at < cutoff_utc)
        )
        deleted = result.rowcount or 0

    if deleted:
        logger.info(
            "Pruned %d seen_urls older than %d days", deleted, older_than_days
        )
    return deleted


async def seen_stats() -> dict:
    """
    Small stats dict for admin /stats command.
    """
    from sqlalchemy import func

    async with get_session() as session:
        total = await session.execute(select(func.count()).select_from(SeenURL))
        total_count = total.scalar_one()

        today = now_local().date()
        start_local = datetime(
            today.year, today.month, today.day, tzinfo=now_local().tzinfo
        )
        start_utc = to_utc(start_local)

        today_count = await session.execute(
            select(func.count())
            .select_from(SeenURL)
            .where(SeenURL.first_seen_at >= start_utc)
        )
        today_total = today_count.scalar_one()

    return {"total": total_count, "today": today_total}