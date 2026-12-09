# ============================================================
# Stream Bot — Scheduler & Daily Feed Checker
# Runs every X hours (configurable), checks sites for new posts,
# deduplicates them, and triggers notifications.
# ============================================================

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.dedup import filter_new_urls, mark_many_seen
from app.core.timezone import now_local, to_utc
from app.db.models import Post, Site, Subscription, User
from app.db.session import get_session
from app.feeds import rss, scraper
from app.services.notifier import notify_new_post
from config.settings import get_settings

logger = logging.getLogger(__name__)

_scheduler: Optional[AsyncIOScheduler] = None


# ------------------------------------------------------------
# Core check logic for one site
# ------------------------------------------------------------
async def check_site(site_id: int) -> None:
    """
    Check a single site for new posts and notify subscribers.
    Runs in a separate task by the scheduler.
    """
    settings = get_settings()

    async with get_session() as session:
        # Fetch site
        site_result = await session.execute(
            select(Site).where(Site.id == site_id)
        )
        site = site_result.scalar_one_or_none()
        if not site or not site.is_active:
            return

        # Fetch subscribers
        sub_result = await session.execute(
            select(Subscription)
            .options(selectinload(Subscription.user))
            .where(Subscription.site_id == site_id)
        )
        subscriptions = sub_result.scalars().all()
        if not subscriptions:
            logger.debug("Site %d has no subscribers, skipping.", site_id)
            return

        # Determine "since" timestamp
        since = site.last_checked_at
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
            {"url": item.url, "title": item.title, "thumbnail": item.thumbnail_url, "published_at": item.published_at}
            for item in rss_items
        ]
    else:
        # 2. Fallback to HTML Scraper
        scraped_posts = await scraper.scrape_new_posts(
            url=site.url,
            only_today=True,
        )
        new_items = [
            {"url": p.url, "title": p.title, "thumbnail": p.thumbnail_url, "published_at": p.published_date}
            for p in scraped_posts
        ]

    if not new_items:
        logger.debug("No new items found for site %s", site.domain)
        # Update consecutive failures to 0 (success)
        async with get_session() as session:
            site_result = await session.execute(select(Site).where(Site.id == site_id))
            site = site_result.scalar_one_or_none()
            if site:
                site.consecutive_failures = 0
                site.last_success_at = to_utc(now_local())
                await session.commit()
        return

    # ---- Deduplicate ----
    urls_to_check = [item["url"] for item in new_items]
    fresh_urls = await filter_new_urls(site_id, urls_to_check)
    
    if not fresh_urls:
        logger.debug("All %d items found for %s were already seen.", len(new_items), site.domain)
        return

    # ---- Save new posts to DB ----
    async with get_session() as session:
        for item in new_items:
            if item["url"] not in fresh_urls:
                continue

            post = Post(
                site_id=site_id,
                url=item["url"],
                url_hash=__import__("app.utils.url", fromlist=["url_hash"]).url_hash(item["url"]),
                title=item["title"],
                thumbnail_url=item["thumbnail"],
                published_at=to_utc(item["published_at"]) if item["published_at"] else None,
                notified=False,
            )
            session.add(post)

        await session.commit()

    # Mark URLs as globally seen
    await mark_many_seen(fresh_urls, site_id=site_id)

    # ---- Notify subscribers ----
    logger.info("Found %d new posts for site %s. Notifying %d users.", len(fresh_urls), site.domain, len(subscriptions))
    
    for sub in subscriptions:
        for item in new_items:
            if item["url"] in fresh_urls:
                try:
                    await notify_new_post(
                        user=sub.user,
                        site=site,
                        post_url=item["url"],
                        title=item["title"],
                        thumbnail_url=item["thumbnail"],
                    )
                    await asyncio.sleep(0.5)  # Rate limiting safety
                except Exception as exc:
                    logger.error("Failed to notify user %d: %s", sub.user.telegram_id, exc)

    # Update `notified` flags
    async with get_session() as session:
        from sqlalchemy import update
        await session.execute(
            update(Post)
            .where(Post.site_id == site_id)
            .where(Post.url_hash.in_([__import__("app.utils.url", fromlist=["url_hash"]).url_hash(u) for u in fresh_urls]))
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


async def start_scheduler() -> None:
    """Initialize and start the APScheduler."""
    global _scheduler
    settings = get_settings()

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

    # Jitter is important to avoid exact fixed-pattern requests
    job_id = f"site_{site.id}"
    _scheduler.add_job(
        _run_check_job,
        trigger=IntervalTrigger(
            minutes=interval,
            jitter=settings.jitter_max_seconds,
        ),
        args=[site.id],
        id=job_id,
        replace_existing=True,
        next_run_time=now_local() + timedelta(minutes=1),  # Start soon
    )
    logger.info("Scheduled job for site %s every %d minutes", site.domain, interval)


def remove_site_job(site_id: int) -> None:
    """Unregister a job when a site is deleted."""
    global _scheduler
    if _scheduler:
        try:
            _scheduler.remove_job(f"site_{site_id}")
            logger.info("Removed schedule for site %d", site_id)
        except Exception:
            pass


async def stop_scheduler() -> None:
    """Shutdown the scheduler."""
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("Scheduler stopped.")