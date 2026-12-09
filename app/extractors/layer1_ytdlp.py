# ============================================================
# Stream Bot — Layer 1: yt-dlp Fast Path
# ============================================================

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional
from urllib.parse import urlparse

import yt_dlp

from app.core.exceptions import AntiBotBlockedError, ExtractionError
from app.services.proxy import get_proxy_config
from app.utils.retry import safe_call
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Custom yt-dlp logger
# ------------------------------------------------------------
class _YtdlpLogger:
    def debug(self, msg: str) -> None:
        if msg.startswith("[debug] "):
            return
        logger.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        logger.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        logger.error("yt-dlp: %s", msg)


# ------------------------------------------------------------
# Base yt-dlp options
# ------------------------------------------------------------
def _build_ydl_opts() -> dict:
    settings = get_settings()
    proxy = get_proxy_config()

    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "extract_flat": False,
        "socket_timeout": settings.request_timeout,
        "logger": _YtdlpLogger(),
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    }

    if proxy.enabled:
        opts["proxy"] = proxy.url

    return opts


# ------------------------------------------------------------
# URL classification helper
# ------------------------------------------------------------
_VIDEO_EXTENSIONS = (".mp4", ".m3u8", ".mpd", ".mkv", ".webm", ".ts", ".mov", ".flv")


def _looks_like_direct_media(url: str) -> bool:
    try:
        path = urlparse(url).path.lower()
        return any(path.endswith(ext) for ext in _VIDEO_EXTENSIONS)
    except Exception:
        return False


# ------------------------------------------------------------
# Core extraction
# ------------------------------------------------------------
def _best_format_url(formats: list[dict]) -> Optional[str]:
    valid_formats = [f for f in formats if f and f.get("url")]
    if not valid_formats:
        return None

    def _score(fmt: dict) -> tuple:
        proto = (fmt.get("protocol") or "").lower()
        ext = (fmt.get("ext") or "").lower()
        has_video = fmt.get("vcodec") not in (None, "none")
        has_audio = fmt.get("acodec") not in (None, "none")

        if proto.startswith("m3u8") or ext == "m3u8":
            base = 100
        elif proto.startswith("dash") or ext == "mpd":
            base = 90
        elif ext == "mp4":
            base = 80
        else:
            base = 50

        if has_video and has_audio:
            base += 10
        elif has_video:
            base += 5

        height = fmt.get("height") or 0
        return (base, height)

    best = max(valid_formats, key=_score)
    return best.get("url")


def _extract_sync(url: str) -> Optional[str]:
    opts = _build_ydl_opts()

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc).lower()
        if "403" in msg or "forbidden" in msg or "cloudflare" in msg:
            raise AntiBotBlockedError(
                f"yt-dlp blocked by anti-bot: {exc}",
                context={"url": url},
            )
        raise ExtractionError(
            f"yt-dlp failed: {exc}",
            context={"url": url},
        )
    except Exception as exc:
        raise ExtractionError(
            f"yt-dlp unexpected error: {exc}",
            context={"url": url},
        )

    if not info:
        return None

    if "entries" in info:
        entries = info.get("entries") or []
        for entry in entries:
            if not entry:
                continue
            direct = entry.get("url")
            if direct and _looks_like_direct_media(direct):
                return direct
            fmt_url = _best_format_url(entry.get("formats") or [])
            if fmt_url:
                return fmt_url
        return None

    direct_url = info.get("url")
    ext = (info.get("ext") or "").lower()
    if direct_url and (
        _looks_like_direct_media(direct_url)
        or f".{ext}" in _VIDEO_EXTENSIONS
    ):
        return direct_url

    formats = info.get("formats") or []
    fmt_url = _best_format_url(formats)
    if fmt_url:
        return fmt_url

    return None


async def extract(url: str) -> Optional[str]:
    start = time.monotonic()
    logger.debug("Layer1 (yt-dlp) starting for %s", url)

    result, err = await safe_call(
        asyncio.to_thread,
        _extract_sync,
        url,
        log_errors=False,
    )

    elapsed = int((time.monotonic() - start) * 1000)

    if err is not None:
        if isinstance(err, (AntiBotBlockedError, ExtractionError)):
            raise err
        logger.debug("Layer1 (yt-dlp) failed in %dms: %s", elapsed, err)
        return None

    if result:
        logger.info("Layer1 (yt-dlp) success in %dms", elapsed)
    else:
        logger.debug("Layer1 (yt-dlp) found nothing in %dms", elapsed)

    return result