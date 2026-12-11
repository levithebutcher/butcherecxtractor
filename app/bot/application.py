# ============================================================
# Stream Bot — Telegram Application Builder
# Assembles the bot, registers handlers, and sets up lifecycle hooks.
# ============================================================

from __future__ import annotations

import logging

from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    ContextTypes,
)

from app.bot.handlers import admin, download, link, start, subscribe
from app.core.timezone import now_local
from app.db.session import close_db, init_db
from app.feeds.scheduler import start_scheduler, stop_scheduler
from app.services.downloader import cleanup_old_files
from app.services.uploader import start_uploader, stop_uploader
from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Lifecycle Hooks (post_init & post_stop)
# ------------------------------------------------------------
async def post_init(application: Application) -> None:
    """
    Runs once when the bot starts up, before polling begins.
    """
    logger.info("Bot starting up...")
    
    # 1. Initialize Database (create tables if missing)
    await init_db()

    # 2. Clean up stale temp downloads and start MTProto 2 GB uploader
    await cleanup_old_files(max_age_hours=6)
    await start_uploader()

    # 3. Start the background scheduler (5-hour intervals)
    await start_scheduler(bot=application.bot)
    
    # 3. Set bot commands menu (the blue button in Telegram)
    commands = [
        ("start", "Start the bot"),
        ("help", "Show help message"),
        ("subscribe", "Subscribe to daily updates"),
        ("mysubs", "Manage your subscriptions"),
    ]
    
    # Admin commands
    settings = get_settings()
    # (Optional: Telegram allows setting different commands for admins,
    # but to keep it simple, we'll just set the standard ones. 
    # Admins can type /stats manually).
    
    await application.bot.set_my_commands(commands)
    
    logger.info("Bot initialization complete.")


async def post_stop(application: Application) -> None:
    """
    Runs once when the bot shuts down.
    """
    logger.info("Bot shutting down...")
    
    # 1. Stop scheduler
    await stop_scheduler()

    # 2. Stop MTProto uploader
    await stop_uploader()

    # 3. Close database connection
    await close_db()
    
    logger.info("Bot shutdown complete.")


# ------------------------------------------------------------
# Application Builder
# ------------------------------------------------------------
def build_application() -> Application:
    """
    Build and configure the Telegram Application object.
    """
    settings = get_settings()

    logger.info("Building Telegram application...")

    app = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(300)
        .post_init(post_init)
        .post_stop(post_stop)
        .concurrent_updates(True)  # Handle multiple user requests at once
        .build()
    )

    # --------------------------------------------------------
    # Register Handlers
    # --------------------------------------------------------
    # Order matters! The first matching handler wins.
    
    # 1. User Commands & UI Navigation
    start.register_handlers(app)
    
    # 2. Subscriptions (Conversations)
    subscribe.register_handlers(app)
    
    # 3. Admin Commands
    admin.register_handlers(app)

    # 4. Download Button Callbacks
    download.register_handlers(app)

    # 5. Link Handler (Must be last, catches raw URLs)
    link.register_handlers(app)

    # --------------------------------------------------------
    # Global Error Handler
    # --------------------------------------------------------
    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Log the error and send a polite message to the user."""
        logger.error("Exception while handling an update:", exc_info=context.error)
        
        # If the update came from a message, try to reply
        if hasattr(update, "effective_chat") and update.effective_chat:
            try:
                await context.bot.send_message(
                    chat_id=update.effective_chat.id,
                    text="⚠️ An internal error occurred. Please try again later."
                )
            except Exception:
                pass

    app.add_error_handler(error_handler)

    logger.info("Telegram application built successfully.")
    return app