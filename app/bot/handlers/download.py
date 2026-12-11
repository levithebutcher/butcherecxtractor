# ============================================================
# Stream Bot — Download & Telegram Upload Callback Handler
# Handles "Download in Telegram" button clicks (`dl:<token>`),
# enforces concurrency limits, shows live progress, and cleans up.
# ============================================================

from __future__ import annotations

import asyncio
import html
import logging
import time
import uuid
from typing import Any, Optional

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import CallbackQueryHandler, ContextTypes

from app.bot.ui.keyboards import main_menu_keyboard
from app.core.exceptions import user_message_for
from app.services.downloader import cleanup_file, download_stream
from app.services.uploader import upload_video_to_chat
from config.settings import get_settings

logger = logging.getLogger(__name__)

_TARGET_TTL_SECONDS = 6 * 3600  # 6 hours
_EDIT_THROTTLE_SECONDS = 2.5

_active_downloads: set[tuple[int, int]] = set()
_semaphore: Optional[asyncio.Semaphore] = None


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(get_settings().download_concurrency)
    return _semaphore


def register_download_target(
    bot_data: dict[str, Any],
    *,
    stream_url: str,
    source_url: str,
    title: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
) -> str:
    """
    Store a stream URL in bot_data under a short token so callback_data
    stays within Telegram's 64-byte limit.
    """
    targets: dict[str, dict[str, Any]] = bot_data.setdefault("dl_targets", {})

    # Prune expired entries
    now = time.time()
    expired = [k for k, v in targets.items() if (now - v.get("ts", 0)) > _TARGET_TTL_SECONDS]
    for k in expired:
        targets.pop(k, None)

    token = uuid.uuid4().hex[:12]
    targets[token] = {
        "stream_url": stream_url,
        "source_url": source_url,
        "title": title,
        "headers": headers or {},
        "ts": now,
    }
    return token


def _format_bytes(num: int | float) -> str:
    if num <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return f"{num:.1f} GB"


def _progress_bar(pct: float, width: int = 12) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(round(width * pct / 100.0))
    return "█" * filled + "░" * (width - filled)


def _format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    mins, sec = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m {sec}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins}m"


async def _safe_edit(message, text: str, reply_markup=None) -> None:
    try:
        await message.edit_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            logger.debug("Progress edit skipped: %s", exc)
    except RetryAfter:
        # Throttled edit — skip this tick rather than stalling the download
        pass
    except TelegramError as exc:
        logger.debug("Telegram edit error: %s", exc)


async def handle_download_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle `dl:<token>` button presses."""
    query = update.callback_query
    if not query or not query.data or not query.message:
        return

    token = query.data.split(":", 1)[1].strip() if ":" in query.data else ""
    targets: dict[str, dict[str, Any]] = context.bot_data.get("dl_targets", {})
    target = targets.get(token)

    if not target:
        await query.answer("This download link expired. Please send the URL again.", show_alert=True)
        return

    chat_id = query.message.chat_id
    msg_id = query.message.message_id
    lock_key = (chat_id, msg_id)

    if lock_key in _active_downloads:
        await query.answer("Download is already in progress for this link!", show_alert=True)
        return

    await query.answer("Starting download...")
    _active_downloads.add(lock_key)

    stream_url: str = target["stream_url"]
    source_url: str = target.get("source_url") or stream_url
    title: Optional[str] = target.get("title")
    headers: dict[str, str] = target.get("headers") or {}
    reply_to_id = (
        query.message.reply_to_message.message_id
        if query.message.reply_to_message
        else None
    )

    sem = _get_semaphore()
    if sem.locked():
        await _safe_edit(
            query.message,
            "⏳ <b>Queued...</b>\nWaiting for an active download slot.",
        )

    downloaded_path = None
    try:
        async with sem:
            await _safe_edit(
                query.message,
                "📥 <b>Starting download at max speed...</b>",
            )

            last_edit = {"ts": 0.0}

            async def _on_download_progress(
                downloaded: int,
                total: int,
                speed: float,
                eta: Optional[float],
                stage: str,
            ) -> None:
                now = time.monotonic()
                if stage != "merging" and (now - last_edit["ts"]) < _EDIT_THROTTLE_SECONDS:
                    return
                last_edit["ts"] = now

                if stage == "merging":
                    await _safe_edit(
                        query.message,
                        "⚙️ <b>Download complete! Merging stream into MP4...</b>",
                    )
                    return

                if total > 0:
                    pct = (downloaded / total) * 100.0
                    bar = _progress_bar(pct)
                    text = (
                        f"📥 <b>Downloading...</b>\n"
                        f"<code>[{bar}] {pct:.1f}%</code>\n"
                        f"⚡ <b>Speed:</b> {_format_bytes(speed)}/s\n"
                        f"📦 <b>Size:</b> {_format_bytes(downloaded)} / {_format_bytes(total)}\n"
                        f"⏱ <b>ETA:</b> {_format_eta(eta)}"
                    )
                else:
                    text = (
                        f"📥 <b>Downloading...</b>\n"
                        f"⚡ <b>Speed:</b> {_format_bytes(speed)}/s\n"
                        f"📦 <b>Downloaded:</b> {_format_bytes(downloaded)}"
                    )
                await _safe_edit(query.message, text)

            # Build Referer header from source page if not explicitly set
            dl_headers = dict(headers)
            if "Referer" not in dl_headers and source_url.startswith(("http://", "https://")):
                dl_headers["Referer"] = source_url

            downloaded_path = await download_stream(
                stream_url,
                headers=dl_headers,
                progress_cb=_on_download_progress,
            )

            file_size = downloaded_path.stat().st_size
            await _safe_edit(
                query.message,
                f"📤 <b>Uploading to Telegram ({_format_bytes(file_size)})...</b>",
            )

            last_upload_edit = {"ts": 0.0}

            async def _on_upload_progress(
                current: int,
                total: int,
                speed: float,
                part_idx: int,
                total_parts: int,
            ) -> None:
                now = time.monotonic()
                if current < total and (now - last_upload_edit["ts"]) < _EDIT_THROTTLE_SECONDS:
                    return
                last_upload_edit["ts"] = now

                pct = (current / total) * 100.0 if total > 0 else 0.0
                bar = _progress_bar(pct)
                part_label = f" (Part {part_idx}/{total_parts})" if total_parts > 1 else ""
                text = (
                    f"📤 <b>Uploading to Telegram{part_label}...</b>\n"
                    f"<code>[{bar}] {pct:.1f}%</code>\n"
                    f"⚡ <b>Speed:</b> {_format_bytes(speed)}/s\n"
                    f"📦 <b>Uploaded:</b> {_format_bytes(current)} / {_format_bytes(total)}"
                )
                await _safe_edit(query.message, text)

            await upload_video_to_chat(
                context.bot,
                chat_id,
                downloaded_path,
                title=title,
                reply_to_message_id=reply_to_id,
                progress_cb=_on_upload_progress,
            )

            try:
                await query.message.delete()
            except TelegramError:
                await _safe_edit(
                    query.message,
                    "✅ <b>Video sent to Telegram!</b>",
                    reply_markup=main_menu_keyboard(),
                )

    except Exception as exc:
        logger.error("Download/upload failed for %s: %s", stream_url, exc, exc_info=True)
        err_text = html.escape(user_message_for(exc))
        await _safe_edit(
            query.message,
            f"❌ <b>Download Failed</b>\n\n⚠️ {err_text}\n\n🔗 <code>{html.escape(stream_url)}</code>",
            reply_markup=main_menu_keyboard(),
        )
    finally:
        _active_downloads.discard(lock_key)
        await cleanup_file(downloaded_path)


def register_handlers(application) -> None:
    """Register download callback handler."""
    application.add_handler(CallbackQueryHandler(handle_download_callback, pattern=r"^dl:"))
