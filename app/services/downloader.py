# ============================================================
# Stream Bot — Media Downloader
# Optional utility to download stream links or merge m3u8 files.
# NOTE: Based on your requirement, the bot mainly returns links.
# This module is provided as a fallback / admin tool.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from pathlib import Path
from typing import Optional

import yt_dlp

from app.core.exceptions import ExtractionError, NetworkError
from app.services.proxy import get_proxy_config
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# yt-dlp logger
# ------------------------------------------------------------
class _DownloadLogger:
    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug] "):
            logger.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        logger.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        logger.error("yt-dlp: %s", msg)


# ------------------------------------------------------------
# Core download logic
# ------------------------------------------------------------
def _download_sync(url: str, output_path: str) -> str:
    """
    Blocking download function.
    Uses yt-dlp with ffmpeg to merge HLS/DASH streams if necessary.
    """
    settings = get_settings()
    proxy = get_proxy_config()

    opts = {
        "outtmpl": output_path,
        "quiet": True,
        "no_warnings": True,
        "logger": _DownloadLogger(),
        "format": "bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "socket_timeout": settings.request_timeout,
        "retries": 3,
        # ffmpeg is used automatically for m3u8/mpd merging
    }

    if proxy.enabled:
        opts["proxy"] = proxy.url

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as exc:
        raise NetworkError(
            f"Download failed: {exc}",
            context={"url": url},
        )

    # yt-dlp might add extension automatically.
    # Check if the file exists with the given name, or find the closest match.
    if os.path.exists(output_path):
        return output_path

    base = os.path.splitext(output_path)[0]
    for ext in (".mp4", ".mkv", ".webm", ".ts"):
        if os.path.exists(base + ext):
            return base + ext

    raise ExtractionError(f"Downloaded file not found at {output_path}")


# ------------------------------------------------------------
# Public API
# ------------------------------------------------------------
async def download_stream(
    url: str,
    *,
    custom_filename: Optional[str] = None,
) -> Path:
    """
    Download a stream URL to the local `data/downloads/` directory.
    Returns the Path to the downloaded file.
    """
    settings = get_settings()
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)

    filename = custom_filename or f"media_{uuid.uuid4().hex}"
    # Ensure it has no extension so yt-dlp can pick the right one
    if "." in filename:
        filename = filename.rsplit(".", 1)[0]

    output_template = str(settings.downloads_dir / f"{filename}.%(ext)s")
    
    logger.info("Starting download for %s", url)
    
    result_path = await asyncio.to_thread(_download_sync, url, output_template)
    logger.info("Download finished: %s", result_path)
    
    return Path(result_path)


async def cleanup_file(file_path: Path) -> None:
    """Safely delete a downloaded file."""
    try:
        if file_path.exists():
            await asyncio.to_thread(file_path.unlink)
            logger.debug("Deleted temporary file: %s", file_path)
    except Exception as exc:
        logger.warning("Failed to delete file %s: %s", file_path, exc)


async def cleanup_old_files(max_age_hours: int = 24) -> None:
    """
    Delete files in the downloads directory older than N hours.
    Useful to run as a background task so VPS disk doesn't fill up.
    """
    settings = get_settings()
    if not settings.downloads_dir.exists():
        return

    import time
    now = time.time()
    max_age_seconds = max_age_hours * 3600

    for file_path in settings.downloads_dir.iterdir():
        if file_path.is_file():
            file_age = now - file_path.stat().st_mtime
            if file_age > max_age_seconds:
                await cleanup_file(file_path)