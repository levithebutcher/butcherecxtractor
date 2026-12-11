# ============================================================
# Stream Bot — High-Speed 2 GB MTProto Uploader Service
# Uses Kurigram (Pyrogram) in bot-token mode (no_updates=True)
# for parallel DC uploads up to 2 GB, with Bot API fallback.
# ============================================================

from __future__ import annotations

import asyncio
import html
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

from telegram import Bot
from telegram.constants import ParseMode as PTBParseMode

from app.core.exceptions import BotError
from app.services.downloader import (
    cleanup_file,
    generate_thumbnail,
    probe_video_metadata,
    split_large_video,
)
from app.services.proxy import get_proxy_config
from config.settings import get_settings

logger = logging.getLogger(__name__)

UploadProgressCallback = Callable[[int, int, float, int, int], Awaitable[None]]

_mtproto_client = None
_client_lock = asyncio.Lock()

BOT_API_MAX_BYTES = 49 * 1024 * 1024  # Safe 49 MB threshold for standard Bot API


def _build_pyrogram_proxy() -> Optional[dict]:
    proxy = get_proxy_config()
    if not proxy.enabled or not proxy.host or not proxy.port:
        return None
    scheme = proxy.scheme.lower()
    if scheme.startswith("socks5"):
        scheme = "socks5"
    elif scheme.startswith("socks4"):
        scheme = "socks4"
    else:
        scheme = "http"
    cfg: dict = {
        "scheme": scheme,
        "hostname": proxy.host,
        "port": proxy.port,
    }
    if proxy.username:
        cfg["username"] = proxy.username
    if proxy.password:
        cfg["password"] = proxy.password
    return cfg


async def start_uploader() -> None:
    """Start the MTProto uploader client if API_ID & API_HASH are configured."""
    global _mtproto_client
    settings = get_settings()

    if not settings.api_id or not settings.api_hash:
        logger.info("API_ID / API_HASH not set — uploader will use 50 MB Bot API fallback.")
        return

    async with _client_lock:
        if _mtproto_client is not None:
            return
        try:
            from pyrogram import Client

            settings.sessions_dir.mkdir(parents=True, exist_ok=True)
            client = Client(
                name="uploader_bot",
                api_id=settings.api_id,
                api_hash=settings.api_hash,
                bot_token=settings.bot_token,
                workdir=str(settings.sessions_dir),
                no_updates=True,
                workers=8,
                max_concurrent_transmissions=settings.mtproto_upload_workers,
                proxy=_build_pyrogram_proxy(),
                sleep_threshold=30,
            )
            await client.start()
            _mtproto_client = client
            logger.info(
                "MTProto 2 GB uploader started (workers=%d).",
                settings.mtproto_upload_workers,
            )
        except Exception as exc:
            logger.warning(
                "Failed to start MTProto uploader (%s). Falling back to 50 MB Bot API.",
                exc,
                exc_info=True,
            )
            _mtproto_client = None


async def stop_uploader() -> None:
    """Gracefully stop the MTProto uploader client."""
    global _mtproto_client
    async with _client_lock:
        if _mtproto_client is not None:
            try:
                await _mtproto_client.stop()
                logger.info("MTProto uploader stopped.")
            except Exception as exc:
                logger.warning("Error stopping MTProto uploader: %s", exc)
            finally:
                _mtproto_client = None


def is_mtproto_ready() -> bool:
    return _mtproto_client is not None


async def _upload_single_mtproto(
    chat_id: int,
    file_path: Path,
    *,
    caption: str,
    part_index: int,
    total_parts: int,
    reply_to_message_id: Optional[int] = None,
    progress_cb: Optional[UploadProgressCallback] = None,
) -> None:
    from pyrogram.enums import ParseMode as PyroParseMode

    client = _mtproto_client
    if client is None:
        raise RuntimeError("MTProto client is not initialized")

    duration, width, height = await probe_video_metadata(file_path)
    thumb_path = await generate_thumbnail(file_path, duration=duration)

    start_ts = time.monotonic()
    last_report = {"ts": 0.0}

    async def _progress(current: int, total: int) -> None:
        if not progress_cb:
            return
        now = time.monotonic()
        if current < total and (now - last_report["ts"]) < 1.5:
            return
        last_report["ts"] = now
        elapsed = max(0.001, now - start_ts)
        speed = current / elapsed
        await progress_cb(current, total, speed, part_index, total_parts)

    try:
        try:
            await client.send_video(
                chat_id=chat_id,
                video=str(file_path),
                caption=caption,
                parse_mode=PyroParseMode.HTML,
                duration=duration,
                width=width,
                height=height,
                thumb=str(thumb_path) if thumb_path else None,
                file_name=file_path.name,
                supports_streaming=True,
                reply_to_message_id=reply_to_message_id,
                progress=_progress,
            )
        except Exception as exc:
            logger.warning("MTProto send_video failed (%s), retrying as document", exc)
            await client.send_document(
                chat_id=chat_id,
                document=str(file_path),
                caption=caption,
                parse_mode=PyroParseMode.HTML,
                thumb=str(thumb_path) if thumb_path else None,
                file_name=file_path.name,
                force_document=False,
                reply_to_message_id=reply_to_message_id,
                progress=_progress,
            )
    finally:
        await cleanup_file(thumb_path)


async def _upload_single_bot_api(
    bot: Bot,
    chat_id: int,
    file_path: Path,
    *,
    caption: str,
    reply_to_message_id: Optional[int] = None,
) -> None:
    duration, width, height = await probe_video_metadata(file_path)
    thumb_path = await generate_thumbnail(file_path, duration=duration)
    try:
        with open(file_path, "rb") as f:
            if thumb_path and thumb_path.exists():
                with open(thumb_path, "rb") as tf:
                    await bot.send_video(
                        chat_id=chat_id,
                        video=f,
                        caption=caption[:1024],
                        parse_mode=PTBParseMode.HTML,
                        duration=duration or None,
                        width=width or None,
                        height=height or None,
                        thumbnail=tf,
                        filename=file_path.name,
                        supports_streaming=True,
                        reply_to_message_id=reply_to_message_id,
                        read_timeout=300,
                        write_timeout=300,
                    )
            else:
                await bot.send_video(
                    chat_id=chat_id,
                    video=f,
                    caption=caption[:1024],
                    parse_mode=PTBParseMode.HTML,
                    duration=duration or None,
                    width=width or None,
                    height=height or None,
                    filename=file_path.name,
                    supports_streaming=True,
                    reply_to_message_id=reply_to_message_id,
                    read_timeout=300,
                    write_timeout=300,
                )
    finally:
        await cleanup_file(thumb_path)


async def upload_video_to_chat(
    bot: Bot,
    chat_id: int,
    file_path: Path,
    *,
    title: Optional[str] = None,
    reply_to_message_id: Optional[int] = None,
    progress_cb: Optional[UploadProgressCallback] = None,
) -> None:
    """
    Upload a downloaded video to Telegram at max speed.
    Uses MTProto (up to 2 GB, auto-splitting larger files) when configured,
    or falls back to Bot API for files <= 49 MB.
    """
    if not file_path.exists():
        raise BotError("Downloaded video file is missing.")

    settings = get_settings()
    file_size = file_path.stat().st_size

    # Lazy start attempt if API_ID/API_HASH are present but client didn't start yet
    if _mtproto_client is None and settings.api_id and settings.api_hash:
        await start_uploader()

    base_caption = f"🎬 <b>{html.escape(title)}</b>" if title else "🎬 <b>Downloaded Video</b>"

    if _mtproto_client is None:
        if file_size > BOT_API_MAX_BYTES:
            size_mb = file_size / (1024 * 1024)
            raise BotError(
                f"File is {size_mb:.1f} MB (exceeds 50 MB Bot API limit) and MTProto uploader is unavailable.",
                user_message=(
                    f"File size is {size_mb:.1f} MB, which exceeds Telegram's 50 MB Bot API limit "
                    "and MTProto uploader could not start."
                ),
            )
        await _upload_single_bot_api(
            bot,
            chat_id,
            file_path,
            caption=base_caption,
            reply_to_message_id=reply_to_message_id,
        )
        return

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    parts = await split_large_video(file_path, max_bytes=max_bytes)

    try:
        total_parts = len(parts)
        for idx, part in enumerate(parts, 1):
            caption = (
                f"{base_caption}\n<i>Part {idx}/{total_parts}</i>"
                if total_parts > 1
                else base_caption
            )
            await _upload_single_mtproto(
                chat_id,
                part,
                caption=caption,
                part_index=idx,
                total_parts=total_parts,
                reply_to_message_id=reply_to_message_id,
                progress_cb=progress_cb,
            )
    finally:
        for part in parts:
            if part != file_path:
                await cleanup_file(part)
