# ============================================================
# Stream Bot — Custom Exception Hierarchy
# All custom exceptions live here so callers can catch precisely.
# ============================================================

from __future__ import annotations

from typing import Any, Optional


# ------------------------------------------------------------
# Base
# ------------------------------------------------------------
class BotError(Exception):
    """
    Base class for all application-level exceptions.
    Carries an optional user-facing message separate from the
    technical/debug message.
    """

    def __init__(
        self,
        message: str,
        *,
        user_message: Optional[str] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.user_message = user_message or message
        self.context = context or {}

    def __str__(self) -> str:
        if self.context:
            return f"{self.message} | context={self.context}"
        return self.message


# ------------------------------------------------------------
# Input / Validation
# ------------------------------------------------------------
class InvalidInputError(BotError):
    """User gave bad input (malformed URL, unsupported scheme, etc.)."""


class UnsupportedURLError(InvalidInputError):
    """URL is valid but the scheme/host is not something we handle."""


# ------------------------------------------------------------
# Extraction
# ------------------------------------------------------------
class ExtractionError(BotError):
    """Base class for extraction pipeline failures."""


class LayerUnavailableError(ExtractionError):
    """
    A specific extraction layer could not run at all
    (e.g. Playwright not installed, browser failed to launch).
    This is different from 'layer ran but found nothing'.
    """


class NoStreamFoundError(ExtractionError):
    """
    All layers ran but none produced a stream URL.
    This is the most common 'soft' failure and should be shown
    to the user with a helpful message.
    """


class AntiBotBlockedError(ExtractionError):
    """
    A layer was actively blocked by anti-bot protection
    (Cloudflare challenge, 403, CAPTCHA).
    Caller may escalate to the next layer.
    """


class HoneypotDetectedError(ExtractionError):
    """
    Layer 5 detected a honeypot / infinite-maze pattern.
    Crawling for this domain should stop immediately.
    """


class ForumParseError(ExtractionError):
    """Forum page structure could not be understood."""


# ------------------------------------------------------------
# Network
# ------------------------------------------------------------
class NetworkError(BotError):
    """Base class for network-related failures."""


class TimeoutError_(NetworkError):
    """Request timed out."""


class ProxyError(NetworkError):
    """Proxy connection or authentication failed."""


# ------------------------------------------------------------
# Database
# ------------------------------------------------------------
class DatabaseError(BotError):
    """Base class for DB-related failures."""


class RecordNotFoundError(DatabaseError):
    """Requested record does not exist."""


class DuplicateRecordError(DatabaseError):
    """Tried to insert a record that violates uniqueness."""


# ------------------------------------------------------------
# Scheduler / Feed
# ------------------------------------------------------------
class FeedError(BotError):
    """Base class for feed monitoring failures."""


class RSSParseError(FeedError):
    """RSS feed could not be parsed."""


class NoRSSFoundError(FeedError):
    """No RSS feed could be discovered on the page."""


class ScrapeError(FeedError):
    """HTML scraping of daily posts failed."""


# ------------------------------------------------------------
# Telegram / UI
# ------------------------------------------------------------
class TelegramError(BotError):
    """Base class for Telegram-related failures."""


class MessageTooLongError(TelegramError):
    """Message exceeds Telegram's 4096-character limit."""


class RateLimitedError(TelegramError):
    """Telegram API rate limit hit."""


# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------
class ConfigError(BotError):
    """Invalid or missing configuration."""


# ------------------------------------------------------------
# Helpers
# ------------------------------------------------------------
def user_message_for(exc: Exception) -> str:
    """
    Best-effort mapping of any exception to a user-facing message.
    Never leaks stack traces or internal paths to end users.
    """
    if isinstance(exc, (TimeoutError, TimeoutError_)):
        if isinstance(exc, BotError) and exc.user_message != exc.message and exc.user_message:
            return exc.user_message
        return "Request timed out. Please try again in a moment."

    if isinstance(exc, ProxyError):
        if exc.user_message != exc.message and exc.user_message:
            return exc.user_message
        return "Network error while fetching the page. Please try again."

    if isinstance(exc, NoStreamFoundError):
        if exc.user_message != exc.message and exc.user_message:
            return exc.user_message
        return (
            "No stream link could be found on this page. "
            "The site may require login or use protected content."
        )

    if isinstance(exc, AntiBotBlockedError):
        if exc.user_message != exc.message and exc.user_message:
            return exc.user_message
        return (
            "The site is blocking automated access. "
            "Please try again later."
        )

    if isinstance(exc, BotError) and exc.user_message:
        return exc.user_message

    # Generic fallback — do not expose internals
    return "Something went wrong while processing this link. Please try again."