# ============================================================
# Stream Bot — Layer 2: Browser Network Sniffing
# Uses Playwright to load the page, waits for network activity,
# and intercepts media requests (.m3u8, .mp4, .mpd).
# ============================================================

from __future__ import annotations

import logging
import time
from typing import Optional
from urllib.parse import urlparse

from playwright.async_api import (
    BrowserContext,
    Page,
    Request,
    Response,
    async_playwright,
    TimeoutError as PlaywrightTimeoutError,
)

from app.core.exceptions import AntiBotBlockedError, ExtractionError
from app.services.proxy import get_proxy_config
from app.utils.url import looks_like_stream_url
from config.settings import get_settings

logger = logging.getLogger(__name__)

# Media resource types we care about
_MEDIA_RESOURCE_TYPES = {"media", "xhr", "fetch"}

# URLs matching these patterns are almost certainly ads / trackers
_BLOCK_PATTERNS = (
    "google-analytics",
    "googletagmanager",
    "doubleclick",
    "facebook.net",
    "hotjar",
    "mixpanel",
    "segment.io",
    "sentry.io",
)


def _should_block(url: str) -> bool:
    url_lower = url.lower()
    return any(p in url_lower for p in _BLOCK_PATTERNS)


class _NetworkSniffer:
    """
    Captures candidate stream URLs from network responses and
    also from request URLs (some players use GET requests directly).
    """

    def __init__(self) -> None:
        self.candidates: list[str] = []
        self._seen: set[str] = set()

    def add(self, url: str) -> None:
        if not url or url in self._seen:
            return
        self._seen.add(url)
        self.candidates.append(url)
        logger.debug("Sniffed candidate: %s", url)

    async def on_request(self, request: Request) -> None:
        try:
            if _should_block(request.url):
                return
            if looks_like_stream_url(request.url):
                self.add(request.url)
        except Exception:
            pass

    async def on_response(self, response: Response) -> None:
        try:
            if _should_block(response.url):
                return

            content_type = (response.headers.get("content-type") or "").lower()

            # Manifest files are often served as application/vnd.apple.mpegurl
            if any(
                ct in content_type
                for ct in ("mpegurl", "dash+xml", "video/")
            ):
                self.add(response.url)
                return

            if "application/octet-stream" in content_type and looks_like_stream_url(response.url):
                self.add(response.url)
                return

            if looks_like_stream_url(response.url):
                self.add(response.url)
        except Exception:
            pass


async def _create_context(playwright) -> tuple[object, BrowserContext]:
    """
    Launch a headless Chromium and build a context with:
    - proxy
    - timezone emulation
    - locale
    - viewport
    """
    settings = get_settings()
    proxy = get_proxy_config()

    launch_args: dict = {
        "headless": True,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
        ],
    }

    if proxy.enabled and proxy.host:
        server = f"{proxy.scheme}://{proxy.host}"
        if proxy.port is not None:
            server = f"{server}:{proxy.port}"
        proxy_cfg: dict = {"server": server}
        if proxy.username:
            proxy_cfg["username"] = proxy.username
            if proxy.password:
                proxy_cfg["password"] = proxy.password
        launch_args["proxy"] = proxy_cfg

    browser = await playwright.chromium.launch(**launch_args)

    context = await browser.new_context(
        timezone_id=settings.tz or "Asia/Kolkata",
        locale="en-IN",
        viewport={"width": 1366, "height": 768},
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    )

    # Light stealth: hide obvious automation markers
    await context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )
    return browser, context


def _is_cloudflare_challenge(html: str, status: int) -> bool:
    if status in (403, 503):
        html_lower = html.lower()
        if any(
            marker in html_lower
            for marker in (
                "cloudflare",
                "just a moment",
                "checking your browser",
                "cf-challenge",
                "turnstile",
            )
        ):
            return True
    return False


async def extract(url: str, wait_ms: int = 8000) -> list[str]:
    """
    Load the URL in a headless browser, intercept network traffic,
    and return all candidate stream URLs found.

    Raises AntiBotBlockedError if Cloudflare challenge is detected.
    Raises ExtractionError on other fatal failures.
    """
    settings = get_settings()
    start = time.monotonic()
    logger.debug("Layer2 (browser) starting for %s", url)

    sniffer = _NetworkSniffer()

    async with async_playwright() as playwright:
        browser = None
        try:
            browser, context = await _create_context(playwright)
            page: Page = await context.new_page()

            page.on("request", sniffer.on_request)
            page.on("response", sniffer.on_response)

            # Block heavy media from actually downloading
            await page.route(
                "**/*",
                lambda route: (
                    route.abort()
                    if route.request.resource_type in ("image", "font", "stylesheet")
                    else route.continue_()
                ),
            )

            try:
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=wait_ms,
                )
            except PlaywrightTimeoutError:
                logger.debug("Layer2 (browser) navigation timeout, continuing anyway")

            # Give JS player time to fire network requests
            await page.wait_for_timeout(wait_ms // 2)

            # If Cloudflare challenge appeared, escalate
            try:
                content = await page.content()
                status = response.status if response else 0
                if _is_cloudflare_challenge(content, status):
                    raise AntiBotBlockedError(
                        "Cloudflare challenge detected by Layer2",
                        context={"url": url, "status": status},
                    )
            except AntiBotBlockedError:
                raise
            except Exception:
                pass

            # Nudge the page to start playback if there's a play button
            try:
                await page.evaluate(
                    "() => { const v = document.querySelector('video'); if (v) { v.muted = true; v.play().catch(()=>{}); } }"
                )
                await page.wait_for_timeout(3000)
            except Exception:
                pass

            await context.close()
        except AntiBotBlockedError:
            raise
        except Exception as exc:
            raise ExtractionError(
                f"Layer2 (browser) failed: {exc}",
                context={"url": url},
            )
        finally:
            if browser is not None:
                await browser.close()

    elapsed = int((time.monotonic() - start) * 1000)

    if sniffer.candidates:
        logger.info(
            "Layer2 (browser) found %d link(s) in %dms",
            len(sniffer.candidates),
            elapsed,
        )
    else:
        logger.debug("Layer2 (browser) found nothing in %dms", elapsed)

    return sniffer.candidates