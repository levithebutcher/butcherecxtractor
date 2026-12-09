# ============================================================
# Stream Bot — Async Database Session Management
# Engine, session factory, and helper context managers.
# ============================================================

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool

from app.db.models import Base
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Engine (lazy singleton)
# ------------------------------------------------------------
_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def get_engine() -> AsyncEngine:
    """
    Return (and lazily create) the global async engine.

    For SQLite we use StaticPool so that the same connection is reused
    across async tasks. This avoids "database is locked" errors that
    happen with multiple connections to the same SQLite file.
    """
    global _engine
    if _engine is not None:
        return _engine

    settings = get_settings()
    url = settings.database_url

    # Resolve relative SQLite paths (e.g. sqlite+aiosqlite:///data/bot.db) against BASE_DIR
    if url.startswith("sqlite+aiosqlite:///") and not url.startswith("sqlite+aiosqlite:////"):
        rel_part = url[len("sqlite+aiosqlite:///"):]
        if rel_part != ":memory:" and not (len(rel_part) >= 2 and rel_part[1] == ":"):
            db_path = (settings.base_dir / rel_part).resolve()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    kwargs: dict = {
        "echo": False,
        "future": True,
    }

    if _is_sqlite(url):
        # SQLite: one shared connection, no pool timeouts
        kwargs["poolclass"] = StaticPool
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        # Postgres / MySQL (if ever switched)
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 10
        kwargs["pool_recycle"] = 1800  # 30 minutes

    _engine = create_async_engine(url, **kwargs)
    logger.info("Database engine created: %s", url.split("@")[-1])
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return (and lazily create) the global session factory."""
    global _session_factory
    if _session_factory is not None:
        return _session_factory

    _session_factory = async_sessionmaker(
        bind=get_engine(),
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _session_factory


# ------------------------------------------------------------
# Session context manager
# ------------------------------------------------------------
@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Async context manager for a database session.

    Usage:
        async with get_session() as session:
            result = await session.execute(select(User))
            ...
        # commit / rollback handled automatically

    On exception, the transaction is rolled back and the exception
    propagates. On success, commit is called.
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# ------------------------------------------------------------
# Init / teardown
# ------------------------------------------------------------
async def init_db() -> None:
    """
    Create all tables if they don't exist.
    Call once at startup (app/main.py).
    """
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Database initialized (tables ensured).")


async def close_db() -> None:
    """
    Dispose the engine. Call at shutdown.
    """
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        logger.info("Database engine disposed.")
    _engine = None
    _session_factory = None


# ------------------------------------------------------------
# Convenience helpers (thin wrappers, optional)
# ------------------------------------------------------------
async def execute_scalar(query):
    """Run a query and return the first scalar result (or None)."""
    async with get_session() as session:
        result = await session.execute(query)
        return result.scalar_one_or_none()


async def healthcheck() -> bool:
    """
    Simple DB healthcheck used by admin /stats.
    Returns True if a trivial query succeeds.
    """
    from sqlalchemy import text

    try:
        async with get_session() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.error("DB healthcheck failed: %s", exc)
        return False