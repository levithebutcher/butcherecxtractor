# ============================================================
# Stream Bot — Layer 4: Behaviour Simulation
# Human-like browser interactions to pass behavioural checks
# and solve simple Turnstile challenges (click-based).
# ============================================================

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Optional

from playwright.async_api import (
    BrowserContext,
    Page,
    async_playwright,
    TimeoutError as PlaywrightTimeoutError,
)

from app.core.exceptions import AntiBotBlockedError, ExtractionError
from app.extractors.layer2_browser import _NetworkSniffer, _should_block
from app.services.proxy import get_proxy_config
from app.utils.url import looks_like_stream_url
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Human-like helpers
# ------------------------------------------------------------
async def _random_delay(min_ms: int = 500, max_ms: int = 1500) -> None:
    await asyncio.sleep(random.uniform(min_ms, max_ms) / 1000.0)


async def _human_scroll(page: Page, steps: int = 4) -> None:
    for _ in range(steps):
        delta = random.randint(200, 500)
        await page.mouse.wheel(0, delta)
        await _random_delay(300, 800)


async def _human_mouse_move(page: Page) -> None:
    """
    Move the mouse in small, slightly random steps (Bézier-like).
    """
    try:
        viewport = page.viewport_size or {"width": 1366, "height": 768}
        w, h = viewport["width"], viewport["height"]
        start_x, start_y = random.randint(100, w // 2), random.randint(100, h // 2)

        await page.mouse.move(start_x, start_y)

        for _ in range(random.randint(5, 10)):
            x = max(0, min(w, start_x + random.randint(-200, 200)))
            y = max(0, min(h, start_y + random.randint(-200, 200)))
            await page.mouse.move(x, y, steps=random.randint(5, 15))
            start_x, start_y = x, y
            await _random_delay(50, 200)
    except Exception:
        pass


async def _try_click_turnstile(page: Page) -> bool:
    """
    Try to click the Cloudflare Turnstile checkbox inside its iframe.
    Returns True if clicked, False otherwise.
    """
    try:
        # Turnstile usually lives in an iframe with a specific src
        frames = page.frames
        for frame in frames:
            if "challenges.cloudflare.com" in (frame.url or ""):
                # The checkbox is usually inside an input/label
                try:
                    box = frame.locator("input[type='checkbox']").first
                    if await box.is_visible(timeout=1000):
                        await box.click(delay=random.randint(50, 150))
                        logger.debug("Turnstile checkbox clicked")
                        return True
                except Exception:
                    pass

                # Fallback: click near the center-left of the iframe
                try:
                    element = await frame.frame_element()
                    bbox = await element.bounding_box()
                    if bbox:
                        await page.mouse.click(
                            bbox["x"] + 30, bbox["y"] + bbox["height"] / 2
                        )
                        logger.debug("Turnstile area clicked")
                        return True
                except Exception:
                    pass
    except Exception:
        pass
    return False


# ------------------------------------------------------------
# Context builder
# ------------------------------------------------------------
async def _create_context(playwright) -> tuple[object, BrowserContext]:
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
        device_scale_factor=1,
        has_touch=False,
        is_mobile=False,
    )

    # Aggressive stealth: patch common automation leaks
    await context.add_init_script(
        """
        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
        Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
        window.chrome = { runtime: {} };
        """
    )

    return browser, context


def _is_cloudflare_challenge(html: str, status: int) -> bool:
    if status in (403, 503):
        html_lower = html.lower()
        return any(
            m in html_lower
            for m in ("cloudflare", "just a moment", "cf-challenge", "turnstile")
        )
    return False


# ------------------------------------------------------------
# Main entry
# ------------------------------------------------------------
async def extract(url: str, wait_ms: int = 12000) -> list[str]:
    """
    Load the page in a humanised browser session and return any
    stream URLs captured during the session.
    """
    start = time.monotonic()
    logger.debug("Layer4 (behaviour) starting for %s", url)

    sniffer = _NetworkSniffer()

    async with async_playwright() as playwright:
        browser = None
        try:
            browser, context = await _create_context(playwright)
            page: Page = await context.new_page()

            page.on("request", sniffer.on_request)
            page.on("response", sniffer.on_response)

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
                logger.debug("Layer4 navigation timeout, continuing")

            # Human-like activity while the page loads
            await _random_delay(1000, 2000)
            await _human_mouse_move(page)
            await _random_delay(500, 1000)

            # Check if a challenge is present
            try:
                content = await page.content()
                status = response.status if response else 0
                if _is_cloudflare_challenge(content, status):
                    logger.info("Layer4 detected Cloudflare challenge, attempting to solve")
                    clicked = await _try_click_turnstile(page)
                    if clicked:
                        await _random_delay(2000, 4000)
                    # Wait a bit more for the challenge to clear
                    try:
                        await page.wait_for_function(
                            "() => !document.body.innerText.includes('Just a moment')",
                            timeout=8000,
                        )
                    except Exception:
                        pass
            except Exception:
                pass

            # Try to nudge any video element to start
            try:
                await page.evaluate(
                    "() => { const v = document.querySelector('video'); if (v) { v.muted = true; v.play().catch(()=>{}); } }"
                )
            except Exception:
                pass

            await _human_scroll(page, steps=random.randint(2, 4))
            await _random_delay(2000, 4000)

            # One more nudge after scroll
            try:
                await page.evaluate(
                    "() => { const v = document.querySelector('video'); if (v) { v.play().catch(()=>{}); } }"
                )
            except Exception:
                pass

            await page.wait_for_timeout(3000)
            await context.close()

        except AntiBotBlockedError:
            raise
        except Exception as exc:
            raise ExtractionError(
                f"Layer4 (behaviour) failed: {exc}",
                context={"url": url},
            )
        finally:
            if browser is not None:
                await browser.close()

    elapsed = int((time.monotonic() - start) * 1000)

    if sniffer.candidates:
        logger.info(
            "Layer4 (behaviour) found %d link(s) in %dms",
            len(sniffer.candidates),
            elapsed,
        )
    else:
        logger.debug("Layer4 (behaviour) found nothing in %dms", elapsed)

    return sniffer.candidates