# ============================================================
# Stream Bot — Central Configuration Loader
# All settings come from .env; nothing is hardcoded.
# ============================================================

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables / .env file.
    If a required field (like BOT_TOKEN) is missing, the app fails fast
    at startup with a clear error instead of running in a broken state.
    """

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------- Telegram ----------
    bot_token: str = Field(..., description="Telegram bot token from @BotFather")
    api_id: Optional[int] = Field(default=None, description="Telegram API ID from my.telegram.org")
    api_hash: Optional[str] = Field(default=None, description="Telegram API Hash from my.telegram.org")
    admin_ids: Annotated[list[int], NoDecode] = Field(
        default_factory=list, description="Admin user IDs"
    )

    # ---------- Database ----------
    database_url: str = Field(
        default="sqlite+aiosqlite:///data/bot.db",
        description="SQLAlchemy async database URL",
    )

    # ---------- Timezone ----------
    tz: str = Field(default="Asia/Kolkata", description="Timezone for all date logic")

    # ---------- Scheduler ----------
    default_check_interval_minutes: int = Field(default=300, ge=1)
    jitter_max_seconds: int = Field(default=900, ge=0)

    # ---------- Proxy ----------
    proxy_url: Optional[str] = Field(default=None)

    # ---------- Anti-bot ----------
    flaresolverr_url: Optional[str] = Field(default=None)
    captcha_api_key: Optional[str] = Field(default=None)

    # ---------- Limits ----------
    max_posts_per_run: int = Field(default=50, ge=1)
    crawl_depth_limit: int = Field(default=2, ge=0)
    request_timeout: int = Field(default=15, ge=1)

    # ---------- Download / Upload Performance ----------
    download_concurrency: int = Field(default=2, ge=1, le=8)
    aria2_connections: int = Field(default=16, ge=1, le=32)
    ytdlp_concurrent_fragments: int = Field(default=16, ge=1, le=32)
    mtproto_upload_workers: int = Field(default=4, ge=1, le=16)
    max_upload_size_mb: int = Field(default=1950, ge=50, le=2000)

    # ---------- Logging ----------
    log_level: str = Field(default="INFO")
    log_dir: str = Field(default="logs")

    # ---------- Derived paths ----------
    @property
    def base_dir(self) -> Path:
        return BASE_DIR

    @property
    def data_dir(self) -> Path:
        return BASE_DIR / "data"

    @property
    def logs_dir(self) -> Path:
        return BASE_DIR / self.log_dir

    @property
    def sessions_dir(self) -> Path:
        return BASE_DIR / "sessions"

    @property
    def downloads_dir(self) -> Path:
        return BASE_DIR / "data" / "downloads"

    # ---------- Validators ----------
    @field_validator("admin_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, v):
        """
        Accept a list, int, JSON list string, or comma-separated string from .env.
        Example: ADMIN_IDS=123,456,789 or ADMIN_IDS=8942914752
        """
        if v is None:
            return []
        if isinstance(v, int) and not isinstance(v, bool):
            return [v]
        if isinstance(v, str):
            raw = v.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                return [int(x) for x in parsed]
            return [int(x.strip()) for x in raw.split(",") if x.strip()]
        return v

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        v_upper = v.upper()
        if v_upper not in allowed:
            raise ValueError(f"log_level must be one of {allowed}")
        return v_upper

    @field_validator("api_id", mode="before")
    @classmethod
    def parse_api_id(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return int(v)

    @field_validator("api_hash", mode="before")
    @classmethod
    def parse_api_hash(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return str(v).strip()

    @field_validator("bot_token")
    @classmethod
    def validate_bot_token(cls, v: str) -> str:
        if not v or v.strip() == "" or v == "your_bot_token_here":
            raise ValueError(
                "BOT_TOKEN is not set. Copy .env.example to .env and fill it in."
            )
        return v.strip()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Cached settings instance. Import this everywhere:
        from config.settings import get_settings
        settings = get_settings()
    """
    return Settings()


def ensure_directories() -> None:
    """
    Create runtime directories if they don't exist.
    Call once at startup (in app/main.py).
    """
    s = get_settings()
    for d in (s.data_dir, s.logs_dir, s.sessions_dir, s.downloads_dir):
        d.mkdir(parents=True, exist_ok=True)