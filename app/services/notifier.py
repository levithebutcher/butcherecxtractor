# ============================================================
# Stream Bot — Telegram Notifier Service
# Formats and sends messages to users.
# Handles rate limits, thumbnail uploads, and long messages.
# ============================================================

from __future__ import annotations

import asyncio
import html
import logging
from typing import Optional

import httpx
from telegram import Bot, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import TelegramError, RetryAfter

from app.db.models import Site, User
from app.utils.validators import clamp_message
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Core Send Helper (handles retries on rate limits)
# ------------------------------------------------------------
async def _safe_send(
    bot: Bot,
    chat_id: int,
    text: str,
    parse_mode: str = ParseMode.HTML,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    disable_web_page_preview: bool = True,
    _retry: int = 0,
) -> bool:
    """Send a text message safely, catching rate limits and network errors."""
    text = clamp_message(text, limit=4000)
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
        return True
    except RetryAfter as e:
        if _retry >= 3:
            logger.error("Max Telegram RetryAfter retries reached for %d", chat_id)
            return False
        logger.warning("Telegram rate limit hit. Sleeping for %s seconds.", e.retry_after)
        await asyncio.sleep(float(e.retry_after) + 0.5)
        return await _safe_send(
            bot,
            chat_id,
            text,
            parse_mode,
            reply_markup,
            disable_web_page_preview,
            _retry=_retry + 1,
        )
    except TelegramError as e:
        # If user blocked the bot, we catch it here
        if "blocked" in str(e).lower() or "chat not found" in str(e).lower():
            logger.info("User %d blocked the bot or chat not found.", chat_id)
        else:
            logger.error("Failed to send message to %d: %s", chat_id, e)
        return False
    except Exception as e:
        logger.error("Unexpected error sending message to %d: %s", chat_id, e)
        return False


# ------------------------------------------------------------
# Thumbnail Downloader
# ------------------------------------------------------------
async def _download_thumbnail(url: str) -> Optional[bytes]:
    """Download an image safely into memory."""
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and "image" in resp.headers.get("content-type", ""):
                return resp.content
    except Exception as e:
        logger.debug("Failed to download thumbnail %s: %s", url, e)
    return None


# ------------------------------------------------------------
# Notification Formats
# ------------------------------------------------------------
async def notify_new_post(
    bot: Bot,
    user: User,
    site: Site,
    post_url: str,
    title: Optional[str] = None,
    thumbnail_url: Optional[str] = None,
) -> bool:
    """
    Send a notification for a newly discovered post from a monitored site.
    """
    title = html.escape(title or "New Post")
    safe_domain = html.escape(site.domain)
    safe_url = html.escape(post_url, quote=True)

    # Premium Modern UI Format
    text = (
        f"🔔 <b>New Update from {safe_domain}</b>\n\n"
        f"📌 <b>{title}</b>\n\n"
        f"🔗 <a href='{safe_url}'>Click here to view</a>"
    )

    image_bytes = await _download_thumbnail(thumbnail_url)

    if image_bytes and len(text) <= 1024:
        try:
            await bot.send_photo(
                chat_id=user.telegram_id,
                photo=image_bytes,
                caption=text,
                parse_mode=ParseMode.HTML,
            )
            return True
        except TelegramError as e:
            logger.warning("Failed to send photo to %d, falling back to text: %s", user.telegram_id, e)
            # Fallback to text if photo fails
            return await _safe_send(bot, user.telegram_id, text)

    return await _safe_send(bot, user.telegram_id, text)


async def notify_extraction_result(
    bot: Bot,
    chat_id: int,
    url: str,
    stream_url: Optional[str] = None,
    forum_links: Optional[list[dict]] = None,
    error_msg: Optional[str] = None,
) -> bool:
    """
    Send the result of an on-demand extraction (user sent a link).
    """
    if error_msg:
        text = (
            f"❌ <b>Extraction Failed</b>\n\n"
            f"🔗 <code>{html.escape(url)}</code>\n\n"
            f"⚠️ {html.escape(error_msg)}"
        )
        return await _safe_send(bot, chat_id, text)

    # Case 1: Direct Stream Link Found
    if stream_url:
        text = (
            f"✅ <b>Stream Link Found</b>\n\n"
            f"🎬 <b>Direct Link:</b>\n"
            f"<code>{html.escape(stream_url)}</code>\n\n"
            f"<i>Copy the link above or click below to open.</i>"
        )
        return await _safe_send(bot, chat_id, text)

    # Case 2: Forum Multi-Links Found
    if forum_links:
        text = f"🔍 <b>Found {len(forum_links)} Links on this page:</b>\n\n"

        for i, link in enumerate(forum_links, 1):
            link_title = link.get("text") or "Media Link"
            link_url = link["url"]

            # Truncate the title if it's too long
            if len(link_title) > 50:
                link_title = link_title[:47] + "..."

            safe_title = html.escape(link_title)
            safe_link_url = html.escape(link_url, quote=True)
            entry = f"{i}. <a href='{safe_link_url}'>{safe_title}</a>\n"

            # Stop if the message gets too long
            if len(text) + len(entry) > 3800:
                text += "\n<i>(List truncated due to Telegram limits)</i>"
                break
            text += entry

        return await _safe_send(bot, chat_id, text)

    # Fallback
    return await _safe_send(bot, chat_id, "⚠️ No links were found and no error occurred.")


# ------------------------------------------------------------
# Broadcast (Admin Only)
# ------------------------------------------------------------
async def broadcast_message(bot: Bot, user_ids: list[int], text: str) -> int:
    """Broadcast a message to a list of users. Returns success count."""
    success = 0
    for uid in user_ids:
        ok = await _safe_send(bot, uid, text)
        if ok:
            success += 1
        await asyncio.sleep(0.05)  # ~20 messages per second max
    return success