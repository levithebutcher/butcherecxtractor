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
        
    logging.config.dictConfig(config)
    
    # Silence noisy loggers
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


async def async_main() -> None:
    """Async main execution function."""
    logger = logging.getLogger(__name__)
    logger.info("Starting Stream Bot...")

    try:
        settings = get_settings()
        
        # 1. Ensure runtime directories exist (data/, logs/, sessions/)
        ensure_directories()
        
        # 2. Build the Telegram Application
        app = build_application()
        
        # 3. Start Polling
        logger.info("Starting Telegram polling...")
        await app.initialize()
        await app.start()
        await app.updater.start_polling(
            drop_pending_updates=True,  # Ignore messages sent while bot was offline
            allowed_updates=["message", "callback_query"],
        )
        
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

        # 5. Graceful Shutdown
        logger.info("Shutting down gracefully...")
        await app.updater.stop()
        await app.stop()
        await app.shutdown()

    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
    except Exception as exc:
        logger.critical("Fatal error: %s", exc, exc_info=True)
        sys.exit(1)


def main() -> None:
    """Sync entrypoint for console script / systemd."""
    setup_logging()
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()