# ============================================================
# Stream Bot — Extraction Pipeline Orchestrator
# The brain that tries each layer in order and falls back on failure.
# ============================================================

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from app.core.exceptions import (
    AntiBotBlockedError,
    ExtractionError,
    HoneypotDetectedError,
    NoStreamFoundError,
    user_message_for,
)
from app.extractors import (
    layer1_ytdlp,
    layer1_5_bs4,
    layer2_browser,
    layer3_antibot,
    layer4_behaviour,
    layer5_honeypot,
    layer_forum_links,
)
from app.utils.retry import safe_call
from app.utils.url import looks_like_stream_url, normalize_url
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Data structures
# ------------------------------------------------------------
@dataclass
class ExtractionResult:
    """The final output of the pipeline."""
    url: str
    stream_url: Optional[str] = None
    forum_links: list[dict] = field(default_factory=list)
    succeeded_layer: Optional[str] = None
    duration_ms: int = 0
    error: Optional[Exception] = None

    @property
    def success(self) -> bool:
        return bool(self.stream_url or self.forum_links)


# ------------------------------------------------------------
# Pipeline
# ------------------------------------------------------------
async def extract(url: str) -> ExtractionResult:
    """
    Run the full layered extraction pipeline.
    Stops early if a layer succeeds.
    """
    start = time.monotonic()
    settings = get_settings()
    result = ExtractionResult(url=url)

    def _log_time(layer_name: str, success: bool) -> int:
        elapsed = int((time.monotonic() - start) * 1000)
        logger.debug(
            "Pipeline [%s] finished in %dms (success=%s)", layer_name, elapsed, success
        )
        return elapsed

    # --------------------------------------------------------
    # Layer 1: yt-dlp (fast path)
    # --------------------------------------------------------
    logger.info("Pipeline: Starting Layer 1 (yt-dlp) for %s", url)
    try:
        stream = await layer1_ytdlp.extract(url)
        if stream:
            result.stream_url = stream
            result.succeeded_layer = "layer1_ytdlp"
            result.duration_ms = _log_time("Layer 1", True)
            return result
    except AntiBotBlockedError:
        logger.info("Pipeline: Layer 1 blocked, escalating to Layer 2/3")
    except Exception as exc:
        logger.debug("Pipeline: Layer 1 failed: %s", exc)
    _log_time("Layer 1", False)

    # --------------------------------------------------------
    # Layer 1.5: BeautifulSoup Static Pre-check
    # --------------------------------------------------------
    logger.info("Pipeline: Starting Layer 1.5 (bs4) for %s", url)
    try:
        links = await layer1_5_bs4.extract(url)
        if links:
            # bs4 often finds multiple links; just take the best one
            best_link = links[0]
            # Check if it's a direct stream link, or if it's an iframe we need to process
            if looks_like_stream_url(best_link):
                result.stream_url = best_link
                result.succeeded_layer = "layer1_5_bs4"
                result.duration_ms = _log_time("Layer 1.5", True)
                return result
            else:
                # If it's an iframe/player link, we might need to pass it to later layers
                logger.debug("Pipeline: bs4 found non-direct link: %s", best_link)
    except AntiBotBlockedError:
        logger.info("Pipeline: Layer 1.5 blocked, escalating to Layer 2")
    except Exception as exc:
        logger.debug("Pipeline: Layer 1.5 failed: %s", exc)
    _log_time("Layer 1.5", False)

    # --------------------------------------------------------
    # Forum Multi-Link Check
    # --------------------------------------------------------
    # Before loading heavy browser, see if this is a forum page with multiple links.
    logger.info("Pipeline: Checking for forum multi-links for %s", url)
    try:
        forum_links = await layer_forum_links.extract_links(url)
        if forum_links:
            result.forum_links = forum_links
            result.succeeded_layer = "layer_forum_links"
            result.duration_ms = _log_time("Forum", True)
            return result
    except Exception as exc:
        logger.debug("Pipeline: Forum extractor failed: %s", exc)
    _log_time("Forum", False)

    # --------------------------------------------------------
    # Layer 2: Browser Network Sniffing
    # --------------------------------------------------------
    logger.info("Pipeline: Starting Layer 2 (browser) for %s", url)
    try:
        streams = await layer2_browser.extract(url)
        if streams:
            # Verify we didn't just find ads
            layer5_honeypot.verify_streams(url, streams)
            result.stream_url = streams[0]
            result.succeeded_layer = "layer2_browser"
            result.duration_ms = _log_time("Layer 2", True)
            return result
    except AntiBotBlockedError:
        logger.info("Pipeline: Layer 2 blocked by Cloudflare, escalating to Layer 3")
    except HoneypotDetectedError as exc:
        logger.warning("Pipeline: Layer 5 caught honeypot during Layer 2!")
        result.error = exc
        result.duration_ms = _log_time("Layer 2", False)
        return result
    except Exception as exc:
        logger.debug("Pipeline: Layer 2 failed: %s", exc)
    _log_time("Layer 2", False)

    # --------------------------------------------------------
    # Layer 3: Anti-bot Escalation (curl_cffi / FlareSolverr)
    # --------------------------------------------------------
    logger.info("Pipeline: Starting Layer 3 (antibot) for %s", url)
    try:
        streams = await layer3_antibot.extract(url)
        if streams:
            layer5_honeypot.verify_streams(url, streams)
            result.stream_url = streams[0]
            result.succeeded_layer = "layer3_antibot"
            result.duration_ms = _log_time("Layer 3", True)
            return result
    except AntiBotBlockedError:
        logger.info("Pipeline: Layer 3 blocked, escalating to Layer 4 (behavioral)")
    except HoneypotDetectedError as exc:
        logger.warning("Pipeline: Layer 5 caught honeypot during Layer 3!")
        result.error = exc
        result.duration_ms = _log_time("Layer 3", False)
        return result
    except Exception as exc:
        logger.debug("Pipeline: Layer 3 failed: %s", exc)
    _log_time("Layer 3", False)

    # --------------------------------------------------------
    # Layer 4: Behaviour Simulation
    # --------------------------------------------------------
    logger.info("Pipeline: Starting Layer 4 (behaviour) for %s", url)
    try:
        streams = await layer4_behaviour.extract(url)
        if streams:
            layer5_honeypot.verify_streams(url, streams)
            result.stream_url = streams[0]
            result.succeeded_layer = "layer4_behaviour"
            result.duration_ms = _log_time("Layer 4", True)
            return result
    except HoneypotDetectedError as exc:
        logger.warning("Pipeline: Layer 5 caught honeypot during Layer 4!")
        result.error = exc
        result.duration_ms = _log_time("Layer 4", False)
        return result
    except Exception as exc:
        logger.debug("Pipeline: Layer 4 failed: %s", exc)
    _log_time("Layer 4", False)

    # --------------------------------------------------------
    # All layers failed
    # --------------------------------------------------------
    result.error = NoStreamFoundError(
        "All extraction layers failed to find a stream link.",
        user_message=user_message_for(NoStreamFoundError("")),
    )
    result.duration_ms = int((time.monotonic() - start) * 1000)
    logger.warning(
        "Pipeline: All layers failed for %s in %dms", url, result.duration_ms
    )

    return result