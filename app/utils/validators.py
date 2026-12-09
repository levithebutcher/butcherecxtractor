# ============================================================
# Stream Bot — Input Validators
# Pydantic schemas for user input, plus helper validators
# for things like Telegram callback data, admin checks, etc.
# ============================================================

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

from app.utils.url import is_valid_url, validate_url


# ------------------------------------------------------------
# URL submission (user sends a link)
# ------------------------------------------------------------
class LinkSubmission(BaseModel):
    """Validated payload when a user sends a URL to the bot."""

    url: str = Field(..., min_length=10, max_length=2048)
    user_id: int = Field(..., gt=0)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        return validate_url(v)


# ------------------------------------------------------------
# Site subscription (admin adds a site for daily monitoring)
# ------------------------------------------------------------
class SiteSubmission(BaseModel):
    """Validated payload for adding a monitored site."""

    url: str = Field(..., min_length=10, max_length=2048)
    check_interval_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    rss_url: Optional[str] = Field(default=None, max_length=2048)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        return validate_url(v)

    @field_validator("rss_url")
    @classmethod
    def _validate_rss(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not is_valid_url(v):
            raise ValueError("rss_url must be a valid http(s) URL")
        return v


# ------------------------------------------------------------
# Callback data (inline keyboard buttons)
# ------------------------------------------------------------
class CallbackData(BaseModel):
    """
    Standard shape for inline keyboard callback data.
    Format on the wire: "<action>:<arg1>:<arg2>"

    Examples:
        "link:select:abc123"
        "sub:add:example.com"
        "menu:back"
    """

    action: str = Field(..., min_length=1, max_length=32)
    args: list[str] = Field(default_factory=list)

    @classmethod
    def parse(cls, raw: str) -> "CallbackData":
        if not raw:
            raise ValueError("Callback data is empty")
        parts = raw.split(":")
        action = parts[0].strip()
        if not action:
            raise ValueError("Callback action is empty")
        return cls(action=action, args=[p.strip() for p in parts[1:]])

    def serialize(self) -> str:
        if self.args:
            return ":".join([self.action, *self.args])
        return self.action


# ------------------------------------------------------------
# Admin / permission helpers
# ------------------------------------------------------------
def is_admin(user_id: int, admin_ids: list[int]) -> bool:
    """Check if the given Telegram user ID is in the admin list."""
    return user_id in set(admin_ids)


# ------------------------------------------------------------
# Misc helpers
# ------------------------------------------------------------
def clamp_message(text: str, limit: int = 4000) -> str:
    """
    Telegram message hard limit is 4096 chars.
    Truncate with an ellipsis so we never hit the API error.
    """
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def is_probably_spam(text: str) -> bool:
    """
    Very light sanity check for messages that are almost certainly not URLs.
    (Not a security feature — just UX: don't try to extract from 'hi'.)
    """
    if not text:
        return True
    t = text.strip().lower()
    if len(t) < 10:
        return True
    # If it doesn't contain http and doesn't look like a domain, skip
    if "http" not in t and "." not in t:
        return True
    return False