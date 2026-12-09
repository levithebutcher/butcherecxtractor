# ============================================================
# Stream Bot — Main Entrypoint
# Loads config, sets up logging, and starts the bot.
# ============================================================

from __future__ import annotations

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


def main() -> None:
    """Sync entrypoint for console script / systemd."""
    setup_logging()
    logger = logging.getLogger(__name__)
    logger.info("Starting Stream Bot...")

    try:
        # 1. Validate configuration & ensure runtime directories exist (data/, logs/, sessions/)
        get_settings()
        ensure_directories()

        # 2. Build the Telegram Application
        app = build_application()

        # 3. Start polling (runs post_init, polling loop, and post_stop on shutdown)
        logger.info("Starting Telegram polling...")
        app.run_polling(
            drop_pending_updates=True,
            allowed_updates=["message", "callback_query"],
            bootstrap_retries=3,
        )

    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
    except Exception as exc:
        logger.critical("Fatal error: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()