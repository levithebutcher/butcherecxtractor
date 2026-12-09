# ============================================================
# Stream Bot — Layer 3: Anti-Bot Escalation
# Uses curl_cffi (TLS impersonation) and optionally FlareSolverr
# to bypass Cloudflare / strict anti-bot protections.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.core.exceptions import AntiBotBlockedError, ExtractionError
from app.services.proxy import fetch_text_curl_cffi, get_proxy_config
from app.utils.retry import safe_call
from app.utils.url import absolutize, looks_like_stream_url
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# FlareSolverr client
# ------------------------------------------------------------
async def _solve_with_flaresolverr(url: str) -> Optional[str]:
    """
    Send the URL to FlareSolverr and get the fully rendered HTML.
    Returns None if FlareSolverr is not configured or fails.
    """
    settings = get_settings()
    if not settings.flaresolverr_url:
        return None

    payload = {
        "cmd": "request.get",
        "url": url,
        "maxTimeout": max(settings.request_timeout * 1000, 30000),
    }

    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout + 30) as client:
            resp = await client.post(
                f"{settings.flaresolverr_url.rstrip('/')}/v1",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

            if data.get("status") == "ok":
                return data.get("solution", {}).get("response")
            logger.warning("FlareSolverr returned non-ok status: %s", data.get("message"))
            return None
    except Exception as exc:
        logger.warning("FlareSolverr call failed: %s", exc)
        return None


# ------------------------------------------------------------
# URL extraction from HTML (lightweight — we're not parsing DOM here)
# ------------------------------------------------------------
def _extract_streams_from_html(html: str, base_url: str) -> list[str]:
    if not html:
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(candidate: Optional[str]) -> None:
        if not candidate:
            return
        absolute = absolutize(base_url, candidate)
        if absolute and absolute not in seen:
            seen.add(absolute)
            found.append(absolute)

    soup = BeautifulSoup(html, "lxml")

    for tag in soup.find_all(["video", "source"]):
        _add(tag.get("src"))
    for iframe in soup.find_all("iframe"):
        src = iframe.get("src") or iframe.get("data-src")
        if src and (looks_like_stream_url(src) or "embed" in src.lower() or "player" in src.lower()):
            _add(src)
    for a in soup.find_all("a", href=True):
        if looks_like_stream_url(a["href"]):
            _add(a["href"])

    # Regex over raw HTML for embedded URLs in JS
    import re
    pattern = re.compile(
        r'(?:https?:)?//[^\s"\'<>()\\;,}\]]+?\.(?:m3u8|mp4|mpd|mkv|webm)(?:\?[^\s"\'<>()\\;,}\]]*)?',
        re.IGNORECASE,
    )
    for match in pattern.finditer(html):
        cand = match.group(0)
        if cand.startswith("//"):
            cand = "https:" + cand
        _add(cand)

    return found


# ------------------------------------------------------------
# TLS impersonation fetch (curl_cffi)
# ------------------------------------------------------------
def _fetch_with_impersonation(url: str) -> list[str]:
    """
    Blocking fetch using curl_cffi with Chrome TLS fingerprint.
    Raises AntiBotBlockedError on 403/503 or challenge markers.
    """
    settings = get_settings()

    try:
        status, html = fetch_text_curl_cffi(
            url,
            impersonate="chrome",
            timeout=settings.request_timeout,
        )
    except Exception as exc:
        raise ExtractionError(
            f"Layer3 curl_cffi failed: {exc}",
            context={"url": url},
        )

    if status in (403, 503) or (
        html and "just a moment" in html.lower()
    ) or (html and "cloudflare" in html.lower() and "challenge" in html.lower()):
        raise AntiBotBlockedError(
            f"Layer3 blocked (status={status})",
            context={"url": url, "status": status},
        )

    if status >= 400:
        raise ExtractionError(
            f"Layer3 HTTP {status}",
            context={"url": url, "status": status},
        )

    return _extract_streams_from_html(html or "", url)


# ------------------------------------------------------------
# Main entry
# ------------------------------------------------------------
async def extract(url: str) -> list[str]:
    start = time.monotonic()
    logger.debug("Layer3 (antibot) starting for %s", url)

    # Step 1: Try FlareSolverr (if configured)
    settings = get_settings()
    if settings.flaresolverr_url:
        logger.debug("Layer3 trying FlareSolverr for %s", url)
        html = await _solve_with_flaresolverr(url)
        if html:
            streams = _extract_streams_from_html(html, url)
            if streams:
                elapsed = int((time.monotonic() - start) * 1000)
                logger.info(
                    "Layer3 (FlareSolverr) found %d link(s) in %dms",
                    len(streams),
                    elapsed,
                )
                return streams
            logger.debug("Layer3 FlareSolverr rendered page but no streams found")

    # Step 2: Try curl_cffi TLS impersonation
    logger.debug("Layer3 trying curl_cffi for %s", url)
    result, err = await safe_call(
        asyncio.to_thread,
        _fetch_with_impersonation,
        url,
        log_errors=False,
    )

    elapsed = int((time.monotonic() - start) * 1000)

    if err is not None:
        if isinstance(err, AntiBotBlockedError):
            logger.warning("Layer3 (curl_cffi) blocked in %dms", elapsed)
            raise err
        if isinstance(err, ExtractionError):
            raise err
        logger.debug("Layer3 (curl_cffi) failed in %dms: %s", elapsed, err)
        return []

    if result:
        logger.info("Layer3 (curl_cffi) found %d link(s) in %dms", len(result), elapsed)
    else:
        logger.debug("Layer3 (curl_cffi) found nothing in %dms", elapsed)

    return result or []