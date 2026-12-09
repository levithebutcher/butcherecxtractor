# ============================================================
# Stream Bot — Scheduler & Daily Feed Checker
# Runs every X hours (configurable), checks sites for new posts,
# deduplicates them, and triggers notifications.
# ============================================================

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload
from telegram import Bot

from app.core.timezone import now_local, to_utc
from app.db.dedup import filter_new_urls, mark_many_seen
from app.db.models import Post, Site, Subscription, User
from app.db.session import get_session
from app.feeds import rss, scraper
from app.services.notifier import notify_new_post
from app.utils.url import url_hash
from config.settings import get_settings

logger = logging.getLogger(__name__)

_scheduler: Optional[AsyncIOScheduler] = None
_bot: Optional[Bot] = None


def _normalize_db_dt(dt: Optional[datetime]) -> Optional[datetime]:
    """SQLite returns naive datetimes; treat stored timestamps as UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _to_utc_datetime(value: datetime | date | None) -> Optional[datetime]:
    """Convert a datetime or date object to an aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return to_utc(value)


# ------------------------------------------------------------
# Core check logic for one site
# ------------------------------------------------------------
async def check_site(site_id: int) -> None:
    """
    Check a single site for new posts and notify subscribers.
    Runs in a separate task by the scheduler.
    """
    global _bot

    async with get_session() as session:
        # Fetch site
        site_result = await session.execute(
            select(Site).where(Site.id == site_id)
        )
        site = site_result.scalar_one_or_none()
        if not site or not site.is_active:
            return

        # Fetch active (non-blocked) subscribers
        sub_result = await session.execute(
            select(Subscription)
            .options(selectinload(Subscription.user))
            .where(Subscription.site_id == site_id)
        )
        subscriptions = [
            s for s in sub_result.scalars().all()
            if s.user and not s.user.is_blocked
        ]
        if not subscriptions:
            logger.debug("Site %d has no active subscribers, skipping.", site_id)
            return

        # Determine "since" timestamp
        since = _normalize_db_dt(site.last_checked_at)
        if since is None:
            # First run: baseline. We don't want to spam users with old posts.
            since = now_local() - timedelta(days=1)

        logger.info("Checking site %s (id=%d) since %s", site.domain, site.id, since)

        # Update last_checked_at immediately to avoid race conditions if it takes long
        site.last_checked_at = to_utc(now_local())
        await session.commit()

    # ---- Fetch new items ----
    new_items = []

    # 1. Try RSS first
    rss_items = await rss.fetch_new_items(
        site_url=site.url,
        rss_url=site.rss_url,
        since=since,
    )
    if rss_items:
        new_items = [
            {
                "url": item.url,
                "title": item.title,
                "thumbnail": item.thumbnail_url,
                "published_at": item.published_at,
            }
            for item in rss_items
        ]
    else:
        # 2. Fallback to HTML Scraper
        scraped_posts = await scraper.scrape_new_posts(
            url=site.url,
            only_today=True,
        )
        new_items = [
            {
                "url": p.url,
                "title": p.title,
                "thumbnail": p.thumbnail_url,
                "published_at": p.published_date,
            }
            for p in scraped_posts
        ]

    if not new_items:
        logger.debug("No new items found for site %s", site.domain)
        async with get_session() as session:
            site_result = await session.execute(select(Site).where(Site.id == site_id))
            db_site = site_result.scalar_one_or_none()
            if db_site:
                db_site.consecutive_failures = 0
                db_site.last_success_at = to_utc(now_local())
                db_site.last_error = None
                await session.commit()
        return

    # ---- Deduplicate ----
    urls_to_check = [item["url"] for item in new_items]
    fresh_urls = await filter_new_urls(site_id, urls_to_check)

    if not fresh_urls:
        logger.debug("All %d items found for %s were already seen.", len(new_items), site.domain)
        async with get_session() as session:
            site_result = await session.execute(select(Site).where(Site.id == site_id))
            db_site = site_result.scalar_one_or_none()
            if db_site:
                db_site.consecutive_failures = 0
                db_site.last_success_at = to_utc(now_local())
                db_site.last_error = None
                await session.commit()
        return

    fresh_hashes = {url_hash(u) for u in fresh_urls}
    unique_items: list[dict] = []
    seen_item_hashes: set[str] = set()
    for item in new_items:
        h = url_hash(item["url"])
        if h in fresh_hashes and h not in seen_item_hashes:
            seen_item_hashes.add(h)
            unique_items.append({**item, "_hash": h})

    # ---- Save new posts to DB ----
    async with get_session() as session:
        for item in unique_items:
            post = Post(
                site_id=site_id,
                url=item["url"],
                url_hash=item["_hash"],
                title=item["title"],
                thumbnail_url=item["thumbnail"],
                published_at=_to_utc_datetime(item["published_at"]),
                notified=False,
            )
            session.add(post)

        site_result = await session.execute(select(Site).where(Site.id == site_id))
        db_site = site_result.scalar_one_or_none()
        if db_site:
            db_site.consecutive_failures = 0
            db_site.last_success_at = to_utc(now_local())
            db_site.last_error = None

        await session.commit()

    # Mark URLs as globally seen
    await mark_many_seen([item["url"] for item in unique_items], site_id=site_id)

    if _bot is None:
        logger.warning("Scheduler has no Bot instance; skipping notifications for %s", site.domain)
        return

    # ---- Notify subscribers ----
    logger.info(
        "Found %d new posts for site %s. Notifying %d users.",
        len(unique_items),
        site.domain,
        len(subscriptions),
    )

    notified_hashes: set[str] = set()
    for sub in subscriptions:
        for item in unique_items:
            try:
                ok = await notify_new_post(
                    bot=_bot,
                    user=sub.user,
                    site=site,
                    post_url=item["url"],
                    title=item["title"],
                    thumbnail_url=item["thumbnail"],
                )
                if ok:
                    notified_hashes.add(item["_hash"])
                await asyncio.sleep(0.5)  # Rate limiting safety
            except Exception as exc:
                logger.error("Failed to notify user %d: %s", sub.user.telegram_id, exc)

    # Update `notified` flags only for posts that actually succeeded
    if notified_hashes:
        async with get_session() as session:
            await session.execute(
                update(Post)
                .where(Post.site_id == site_id)
                .where(Post.url_hash.in_(notified_hashes))
                .values(notified=True)
            )
            await session.commit()


# ------------------------------------------------------------
# Scheduler lifecycle
# ------------------------------------------------------------
async def _run_check_job(site_id: int) -> None:
    """Wrapper with error handling for the scheduler."""
    try:
        await check_site(site_id)
    except Exception as exc:
        logger.error("Error checking site %d: %s", site_id, exc, exc_info=True)
        # Increment failure count
        try:
            async with get_session() as session:
                result = await session.execute(select(Site).where(Site.id == site_id))
                site = result.scalar_one_or_none()
                if site:
                    site.consecutive_failures += 1
                    site.last_error = str(exc)[:500]
                    await session.commit()
        except Exception:
            pass


async def start_scheduler(bot: Optional[Bot] = None) -> None:
    """Initialize and start the APScheduler."""
    global _scheduler, _bot
    settings = get_settings()
    if bot is not None:
        _bot = bot

    if _scheduler is not None:
        return

    _scheduler = AsyncIOScheduler(timezone=settings.tz)
    _scheduler.start()
    logger.info("Scheduler started.")

    # Load all active sites and register jobs
    async with get_session() as session:
        result = await session.execute(select(Site).where(Site.is_active == True))
        sites = result.scalars().all()

    for site in sites:
        add_site_job(site)


def add_site_job(site: Site) -> None:
    """Register a job for a specific site."""
    global _scheduler
    if not _scheduler:
        return

    settings = get_settings()
    interval = site.check_interval_minutes or settings.default_check_interval_minutes

    # Jitter is passed to add_job (not IntervalTrigger) in APScheduler 3.x
    job_id = f"site_{site.id}"
    _scheduler.add_job(
        _run_check_job,
        trigger=IntervalTrigger(minutes=interval),
        jitter=settings.jitter_max_seconds,
        args=[site.id],
        id=job_id,
        replace_existing=True,
        next_run_time=now_local() + timedelta(minutes=1),  # Start soon
    )
    logger.info("Scheduled job for site %s every %d minutes", site.domain, interval)


def remove_site_job(site_id: int) -> None:
    """Unregister a job when a site is deleted or paused."""
    global _scheduler
    if _scheduler:
        try:
            _scheduler.remove_job(f"site_{site_id}")
            logger.info("Removed schedule for site %d", site_id)
        except Exception:
            pass


async def stop_scheduler() -> None:
    """Shutdown the scheduler."""
    global _scheduler, _bot
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("Scheduler stopped.")
    _bot = None