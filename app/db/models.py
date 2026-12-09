# ============================================================
# Stream Bot — SQLAlchemy Models
# Async SQLAlchemy 2.0 style (Mapped / mapped_column).
# ============================================================

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)


# ------------------------------------------------------------
# Base
# ------------------------------------------------------------
class Base(DeclarativeBase):
    """Common base for all models."""

    pass


# ------------------------------------------------------------
# Users
# ------------------------------------------------------------
class User(Base):
    """
    A Telegram user who has interacted with the bot.
    Created on first /start or first link submission.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(
        BigInteger, unique=True, index=True, nullable=False
    )
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    language_code: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)

    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} tg={self.telegram_id} @{self.username}>"


# ------------------------------------------------------------
# Sites (monitored websites)
# ------------------------------------------------------------
class Site(Base):
    """
    A website that the bot monitors for new posts.
    Added by admins via /addsite.
    """

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    domain: Mapped[str] = mapped_column(String(255), index=True, nullable=False)

    # Optional explicit RSS URL. If null, bot tries to auto-discover.
    rss_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)

    # How often to check this site (minutes). Null = use global default.
    check_interval_minutes: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )

    # Whether this site is actively monitored
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Last successful check timestamp (used for "since last check" logic)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Consecutive failures — used for backoff / auto-pause
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="site", cascade="all, delete-orphan"
    )
    posts: Mapped[list["Post"]] = relationship(
        back_populates="site", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("url", name="uq_sites_url"),
    )

    def __repr__(self) -> str:
        return f"<Site id={self.id} domain={self.domain}>"


# ------------------------------------------------------------
# Subscriptions (user <-> site)
# ------------------------------------------------------------
class Subscription(Base):
    """
    Links a user to a site they want updates from.
    """

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    site_id: Mapped[int] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="subscriptions")
    site: Mapped["Site"] = relationship(back_populates="subscriptions")

    __table_args__ = (
        UniqueConstraint("user_id", "site_id", name="uq_subscription_user_site"),
    )

    def __repr__(self) -> str:
        return f"<Subscription user={self.user_id} site={self.site_id}>"


# ------------------------------------------------------------
# Posts (each discovered post)
# ------------------------------------------------------------
class Post(Base):
    """
    A single post / article / thread discovered on a monitored site.
    """

    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # URL of the post and its normalized hash (for dedup)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    url_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True
    )

    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    thumbnail_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)

    # Post's own published time (as parsed from the page/RSS)
    published_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # When the bot first discovered it
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Whether a notification was sent to subscribers
    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Relationships
    site: Mapped["Site"] = relationship(back_populates="posts")

    __table_args__ = (
        UniqueConstraint("site_id", "url_hash", name="uq_post_site_url"),
        Index("ix_posts_site_published", "site_id", "published_at"),
    )

    def __repr__(self) -> str:
        return f"<Post id={self.id} site={self.site_id} url_hash={self.url_hash[:8]}>"


# ------------------------------------------------------------
# Seen URLs (global dedup table)
# ------------------------------------------------------------
class SeenURL(Base):
    """
    Global deduplication table for URLs across sites.
    Hash of the normalized URL is the primary key.
    """

    __tablename__ = "seen_urls"

    url_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)

    # Which site this was first seen on (optional context)
    site_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"), nullable=True, index=True
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<SeenURL hash={self.url_hash[:8]}>"


# ------------------------------------------------------------
# Extraction cache (optional, for debugging / stats)
# ------------------------------------------------------------
class ExtractionLog(Base):
    """
    Records every extraction attempt for debugging and stats.
    """

    __tablename__ = "extraction_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    url: Mapped[str] = mapped_column(String(2048), nullable=False, index=True)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # Which layer succeeded ("layer1_ytdlp", "layer1_5_bs4", etc.)
    # Null if all layers failed
    succeeded_layer: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # Stream URL found, if any
    stream_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)

    # Whether the result was cached and reused
    from_cache: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Number of links found (for forum pages)
    links_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    def __repr__(self) -> str:
        return (
            f"<ExtractionLog id={self.id} layer={self.succeeded_layer} "
            f"hash={self.url_hash[:8]}>"
        )