# ============================================================
# Stream Bot — Main Entrypoint
# Loads config, sets up logging, and starts the bot.
# ============================================================

from __future__ import annotations

import asyncio
import logging
import logging.config
import sys
from pathlib import Path

import yaml

# Ensure the project root is in sys.path (for running via `python -m app.main`)
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config.settings import ensure_directories, get_settings
from app.bot.application import build_application


def setup_logging() -> None:
    """Load logging configuration from YAML."""
    # Ensure logs directory exists before dictConfig opens RotatingFileHandler files
    logs_dir = BASE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    config_path = BASE_DIR / "config" / "logging.yaml"

    if not config_path.exists():
        # Fallback if YAML is missing
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        )
        logging.warning("logging.yaml not found, using basic config.")
        return

    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    # Resolve relative log handler filenames against BASE_DIR and ensure parent dirs exist
    for handler_cfg in (config.get("handlers") or {}).values():
        filename = handler_cfg.get("filename")
        if filename:
            log_path = Path(filename)
            if not log_path.is_absolute():
                log_path = BASE_DIR / log_path
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler_cfg["filename"] = str(log_path)

    logging.config.dictConfig(config)

    # Silence noisy loggers
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


async def async_main() -> None:
    """Async main execution function."""
    logger = logging.getLogger(__name__)
    logger.info("Starting Stream Bot...")

    app = None
    polling_started = False
    app_started = False

    try:
        get_settings()

        # 1. Ensure runtime directories exist (data/, logs/, sessions/)
        ensure_directories()

        # 2. Build the Telegram Application
        app = build_application()

        # 3. Start Polling
        logger.info("Starting Telegram polling...")
        await app.initialize()
        await app.start()
        app_started = True
        await app.updater.start_polling(
            drop_pending_updates=True,  # Ignore messages sent while bot was offline
            allowed_updates=["message", "callback_query"],
        )
        polling_started = True

        # 4. Keep the main thread alive until a stop signal
        stop_signal = asyncio.Event()

        def _handle_signal():
            logger.info("Stop signal received.")
            stop_signal.set()

        # Register signal handlers for graceful shutdown (SIGINT, SIGTERM)
        loop = asyncio.get_running_loop()
        import signal
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _handle_signal)
            except NotImplementedError:
                # Windows doesn't support add_signal_handler in some contexts
                pass

        await stop_signal.wait()

    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
    except Exception as exc:
        logger.critical("Fatal error: %s", exc, exc_info=True)
        sys.exit(1)
    finally:
        # 5. Graceful Shutdown
        if app is not None:
            logger.info("Shutting down gracefully...")
            try:
                if polling_started and app.updater and app.updater.running:
                    await app.updater.stop()
            except Exception as exc:
                logger.warning("Error stopping updater: %s", exc)
            try:
                if app_started:
                    await app.stop()
            except Exception as exc:
                logger.warning("Error stopping app: %s", exc)
            try:
                await app.shutdown()
            except Exception as exc:
                logger.warning("Error shutting down app: %s", exc)


def main() -> None:
    """Sync entrypoint for console script / systemd."""
    setup_logging()
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()