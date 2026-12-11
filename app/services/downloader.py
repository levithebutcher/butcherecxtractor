# ============================================================
# Stream Bot — Max-Speed Media Downloader & Video Utilities
# Supports 16-connection aria2c, 16-thread yt-dlp HLS/DASH,
# lossless ffmpeg remux/split, metadata probing, & thumbnails.
# ============================================================

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional
from urllib.parse import urlparse

import yt_dlp

from app.core.exceptions import ExtractionError, NetworkError
from app.services.proxy import get_proxy_config
from config.settings import get_settings

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, float, Optional[float], str], Awaitable[None]]

_DIRECT_FILE_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".flv", ".avi", ".m4v")
_ARIA2_PROGRESS_RE = re.compile(
    r"(\d+(?:\.\d+)?[KMGT]?i?B)/(\d+(?:\.\d+)?[KMGT]?i?B)\((\d+)%\).*?DL:(\d+(?:\.\d+)?[KMGT]?i?B)(?:.*?ETA:([^\s\]]+))?"
)


class _DownloadLogger:
    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug] "):
            logger.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        logger.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        logger.error("yt-dlp: %s", msg)


def _parse_size_to_bytes(val: str) -> int:
    val = val.strip().upper()
    units = [
        ("TIB", 1024**4), ("GIB", 1024**3), ("MIB", 1024**2), ("KIB", 1024),
        ("TB", 1000**4), ("GB", 1000**3), ("MB", 1000**2), ("KB", 1000),
        ("B", 1),
    ]
    for suffix, mult in units:
        if val.endswith(suffix):
            try:
                return int(float(val[: -len(suffix)]) * mult)
            except ValueError:
                return 0
    return 0


def _parse_eta_seconds(eta_str: Optional[str]) -> Optional[float]:
    if not eta_str:
        return None
    total = 0.0
    for amount, unit in re.findall(r"(\d+)([hms])", eta_str.lower()):
        n = int(amount)
        if unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        elif unit == "s":
            total += n
    return total if total > 0 else None


def _looks_like_direct_file(url: str) -> bool:
    try:
        path = urlparse(url).path.lower()
        return any(path.endswith(ext) for ext in _DIRECT_FILE_EXTS)
    except Exception:
        return False


def _emit_progress(
    loop: Optional[asyncio.AbstractEventLoop],
    cb: Optional[ProgressCallback],
    downloaded: int,
    total: int,
    speed: float,
    eta: Optional[float],
    stage: str,
) -> None:
    if loop is None or cb is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(cb(downloaded, total, speed, eta, stage), loop)
    except Exception:
        pass


def _download_with_aria2(
    url: str,
    dest_path: Path,
    *,
    headers: Optional[dict[str, str]] = None,
    loop: Optional[asyncio.AbstractEventLoop] = None,
    progress_cb: Optional[ProgressCallback] = None,
) -> Optional[Path]:
    """Download a direct HTTP(S) file using aria2c with 16 connections."""
    aria2_bin = shutil.which("aria2c")
    if not aria2_bin:
        return None

    settings = get_settings()
    proxy = get_proxy_config()
    conns = str(settings.aria2_connections)

    cmd = [
        aria2_bin,
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--file-allocation=none",
        "--continue=true",
        f"--max-connection-per-server={conns}",
        f"--split={conns}",
        "--min-split-size=1M",
        "--max-tries=5",
        "--retry-wait=2",
        f"--timeout={max(settings.request_timeout, 30)}",
        "--summary-interval=2",
        "--console-log-level=warn",
        "--dir", str(dest_path.parent),
        "--out", dest_path.name,
    ]

    merged_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    if headers:
        merged_headers.update(headers)
    for k, v in merged_headers.items():
        if v:
            cmd.extend(["--header", f"{k}: {v}"])

    if proxy.enabled and proxy.url:
        cmd.extend(["--all-proxy", proxy.url])

    cmd.append(url)

    logger.info("Starting aria2c (%s connections) for %s", conns, url)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        errors="replace",
    )

    last_emit = 0.0
    if proc.stdout:
        for line in proc.stdout:
            m = _ARIA2_PROGRESS_RE.search(line)
            if m:
                now = time.monotonic()
                if now - last_emit >= 1.5:
                    downloaded = _parse_size_to_bytes(m.group(1))
                    total = _parse_size_to_bytes(m.group(2))
                    speed = float(_parse_size_to_bytes(m.group(4)))
                    eta = _parse_eta_seconds(m.group(5))
                    _emit_progress(loop, progress_cb, downloaded, total, speed, eta, "downloading")
                    last_emit = now

    rc = proc.wait()
    if rc == 0 and dest_path.exists() and dest_path.stat().st_size > 0:
        return dest_path

    if dest_path.exists():
        try:
            dest_path.unlink()
        except OSError:
            pass
    logger.warning("aria2c failed (rc=%s), falling back to yt-dlp", rc)
    return None


def _download_sync(
    url: str,
    output_template: str,
    *,
    headers: Optional[dict[str, str]] = None,
    loop: Optional[asyncio.AbstractEventLoop] = None,
    progress_cb: Optional[ProgressCallback] = None,
) -> str:
    """
    Blocking download function.
    Uses aria2c for direct HTTP files when available, and yt-dlp with
    16-thread fragment downloading + lossless ffmpeg remux for HLS/DASH.
    """
    settings = get_settings()
    proxy = get_proxy_config()

    # Fast path: direct file URL via aria2c
    if _looks_like_direct_file(url):
        ext = os.path.splitext(urlparse(url).path)[1] or ".mp4"
        direct_target = Path(output_template.replace(".%(ext)s", ext))
        aria_result = _download_with_aria2(
            url,
            direct_target,
            headers=headers,
            loop=loop,
            progress_cb=progress_cb,
        )
        if aria_result is not None:
            return str(aria_result)

    last_emit = {"ts": 0.0}

    def _hook(d: dict) -> None:
        status = d.get("status")
        now = time.monotonic()
        if status == "downloading":
            if now - last_emit["ts"] < 1.5:
                return
            last_emit["ts"] = now
            downloaded = int(d.get("downloaded_bytes") or 0)
            total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            speed = float(d.get("speed") or 0.0)
            eta = d.get("eta")
            _emit_progress(
                loop,
                progress_cb,
                downloaded,
                total,
                speed,
                float(eta) if eta is not None else None,
                "downloading",
            )
        elif status == "finished":
            total = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
            _emit_progress(loop, progress_cb, total, total, 0.0, 0.0, "merging")

    http_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    if headers:
        http_headers.update({k: v for k, v in headers.items() if v})

    opts: dict = {
        "outtmpl": output_template,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "logger": _DownloadLogger(),
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "socket_timeout": max(settings.request_timeout, 30),
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": settings.ytdlp_concurrent_fragments,
        "http_chunk_size": 10 * 1024 * 1024,
        "buffersize": 1024 * 1024,
        "http_headers": http_headers,
        "progress_hooks": [_hook],
        "postprocessor_args": {"merger": ["-c", "copy"]},
    }

    # For direct HTTP streams inside yt-dlp, also leverage aria2c if installed
    if shutil.which("aria2c"):
        conns = str(settings.aria2_connections)
        opts["external_downloader"] = {"http": "aria2c", "https": "aria2c"}
        opts["external_downloader_args"] = {
            "aria2c": [
                "-x", conns,
                "-s", conns,
                "-k", "1M",
                "--file-allocation=none",
                "--console-log-level=warn",
            ]
        }

    if proxy.enabled and proxy.url:
        opts["proxy"] = proxy.url

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            prepared = ydl.prepare_filename(info) if info else None
    except Exception as exc:
        raise NetworkError(
            f"Download failed: {exc}",
            context={"url": url},
        )

    base = output_template.replace(".%(ext)s", "")
    candidates = []
    if prepared:
        candidates.append(prepared)
        candidates.append(os.path.splitext(prepared)[0] + ".mp4")
    for ext in (".mp4", ".mkv", ".webm", ".ts", ".mov", ".flv"):
        candidates.append(base + ext)

    for candidate in candidates:
        if os.path.exists(candidate) and os.path.getsize(candidate) > 0:
            return candidate

    raise ExtractionError(f"Downloaded file not found for template {output_template}")


# ------------------------------------------------------------
# Public Download API
# ------------------------------------------------------------
async def download_stream(
    url: str,
    *,
    custom_filename: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
    progress_cb: Optional[ProgressCallback] = None,
) -> Path:
    """
    Download a stream URL to `data/downloads/` at maximum speed.
    Returns the Path to the downloaded file.
    """
    settings = get_settings()
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)

    filename = custom_filename or f"media_{uuid.uuid4().hex}"
    if "." in filename:
        filename = filename.rsplit(".", 1)[0]

    output_template = str(settings.downloads_dir / f"{filename}.%(ext)s")
    loop = asyncio.get_running_loop()

    logger.info("Starting max-speed download for %s", url)

    result_path = await asyncio.to_thread(
        _download_sync,
        url,
        output_template,
        headers=headers,
        loop=loop,
        progress_cb=progress_cb,
    )
    logger.info("Download finished: %s", result_path)

    return Path(result_path)


# ------------------------------------------------------------
# Video Metadata, Thumbnail & Splitting Helpers
# ------------------------------------------------------------
def _probe_video_sync(file_path: Path) -> tuple[int, int, int]:
    """Return (duration_sec, width, height) using ffprobe, or (0, 0, 0)."""
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin or not file_path.exists():
        return (0, 0, 0)

    cmd = [
        ffprobe_bin,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json",
        str(file_path),
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=15)
        data = json.loads(out.decode("utf-8", errors="replace"))
        streams = data.get("streams") or []
        width = int(streams[0].get("width") or 0) if streams else 0
        height = int(streams[0].get("height") or 0) if streams else 0
        dur_raw = (data.get("format") or {}).get("duration")
        duration = int(float(dur_raw)) if dur_raw else 0
        return (duration, width, height)
    except Exception as exc:
        logger.debug("ffprobe failed for %s: %s", file_path, exc)
        return (0, 0, 0)


async def probe_video_metadata(file_path: Path) -> tuple[int, int, int]:
    return await asyncio.to_thread(_probe_video_sync, file_path)


def _generate_thumbnail_sync(file_path: Path, duration: int = 0) -> Optional[Path]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin or not file_path.exists():
        return None

    thumb_path = file_path.with_suffix(".thumb.jpg")
    seek_sec = max(1, min(10, duration // 5)) if duration > 0 else 2
    cmd = [
        ffmpeg_bin,
        "-y",
        "-ss", str(seek_sec),
        "-i", str(file_path),
        "-vframes", "1",
        "-vf", "scale='min(320,iw)':-2",
        "-q:v", "4",
        str(thumb_path),
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=True)
        if thumb_path.exists() and thumb_path.stat().st_size > 0:
            return thumb_path
    except Exception as exc:
        logger.debug("Thumbnail generation failed for %s: %s", file_path, exc)
        if thumb_path.exists():
            try:
                thumb_path.unlink()
            except OSError:
                pass
    return None


async def generate_thumbnail(file_path: Path, duration: int = 0) -> Optional[Path]:
    return await asyncio.to_thread(_generate_thumbnail_sync, file_path, duration)


def _split_large_video_sync(file_path: Path, max_bytes: int) -> list[Path]:
    """Losslessly split a video > max_bytes into parts <= max_bytes via ffmpeg."""
    size = file_path.stat().st_size
    if size <= max_bytes:
        return [file_path]

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return [file_path]

    duration, _, _ = _probe_video_sync(file_path)
    num_parts = max(2, math.ceil(size / max_bytes))

    parts: list[Path] = []
    if duration > num_parts:
        seg_time = max(10, duration // num_parts)
        pattern = str(file_path.parent / f"{file_path.stem}_part%03d{file_path.suffix}")
        cmd = [
            ffmpeg_bin,
            "-y",
            "-i", str(file_path),
            "-c", "copy",
            "-map", "0",
            "-f", "segment",
            "-segment_time", str(seg_time),
            "-reset_timestamps", "1",
            pattern,
        ]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600, check=True)
            parts = sorted(file_path.parent.glob(f"{file_path.stem}_part*{file_path.suffix}"))
            parts = [p for p in parts if p.stat().st_size > 0]
        except Exception as exc:
            logger.warning("ffmpeg segment split failed: %s", exc)
            parts = []

    return parts if parts else [file_path]


async def split_large_video(file_path: Path, max_bytes: int) -> list[Path]:
    return await asyncio.to_thread(_split_large_video_sync, file_path, max_bytes)


# ------------------------------------------------------------
# Cleanup Helpers
# ------------------------------------------------------------
async def cleanup_file(file_path: Optional[Path]) -> None:
    """Safely delete a downloaded/temporary file."""
    if not file_path:
        return
    try:
        if file_path.exists():
            await asyncio.to_thread(file_path.unlink)
            logger.debug("Deleted temporary file: %s", file_path)
    except Exception as exc:
        logger.warning("Failed to delete file %s: %s", file_path, exc)


async def cleanup_old_files(max_age_hours: int = 24) -> None:
    """Delete files in `data/downloads/` older than N hours."""
    settings = get_settings()
    if not settings.downloads_dir.exists():
        return

    now = time.time()
    max_age_seconds = max_age_hours * 3600

    for file_path in settings.downloads_dir.iterdir():
        if file_path.is_file():
            file_age = now - file_path.stat().st_mtime
            if file_age > max_age_seconds:
                await cleanup_file(file_path)