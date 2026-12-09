# ============================================================
# Stream Bot — Start & Help Handlers
# Handles /start, /help, and basic navigation callbacks.
# ============================================================

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.bot.ui.keyboards import (
    main_menu_keyboard,
    persistent_menu_keyboard,
)
from app.bot.ui.messages import help_message, start_message
from app.bot.ui.theme import Emoji
from app.core.timezone import to_utc, now_local
from app.db.models import User
from app.db.session import get_session
from sqlalchemy import select

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Database Helper
# ------------------------------------------------------------
async def _register_or_update_user(update: Update) -> None:
    """Ensure the user exists in the DB and update their last_seen_at."""
    tg_user = update.effective_user
    if not tg_user:
        return

    async with get_session() as session:
        # Check if user exists
        result = await session.execute(
            select(User).where(User.telegram_id == tg_user.id)
        )
        db_user = result.scalar_one_or_none()

        if db_user:
            # Update last seen and info
            db_user.last_seen_at = to_utc(now_local())
            db_user.username = tg_user.username
            db_user.first_name = tg_user.first_name
            db_user.is_blocked = False  # If they are interacting, they aren't blocked
        else:
            # Create new user
            new_user = User(
                telegram_id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                language_code=tg_user.language_code,
                last_seen_at=to_utc(now_local()),
            )
            session.add(new_user)
            logger.info("Registered new user: %s (%d)", tg_user.first_name, tg_user.id)
        
        await session.commit()


# ------------------------------------------------------------
# Handlers
# ------------------------------------------------------------
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command."""
    if not update.effective_user or not update.message:
        return

    await _register_or_update_user(update)

    await update.message.reply_text(
        text=start_message(update.effective_user.first_name or "User"),
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML",
    )
    
    # Optionally attach the persistent keyboard
    await update.message.reply_text(
        "Use the menu below for quick access.",
        reply_markup=persistent_menu_keyboard(),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help command."""
    if not update.message:
        return

    await update.message.reply_text(
        text=help_message(),
        parse_mode="HTML",
    )


async def send_link_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle persistent keyboard 'Send Link' button."""
    if not update.message:
        return
    await update.message.reply_text(
        "🔍 <b>Scan a Link</b>\n\n"
        "Please paste the URL you want me to extract.\n"
        "Just type it or paste it in the chat.",
        parse_mode="HTML",
    )


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle navigation from inline keyboards.
    Actions: menu:home, menu:help, menu:scan, menu:subs
    """
    query = update.callback_query
    if not query or not query.data:
        return

    action = query.data.split(":")[1] if ":" in query.data else ""

    if action == "subs":
        # Delegate to the subscription handler's menu (which calls query.answer())
        from app.bot.handlers.subscribe import show_my_subscriptions
        await show_my_subscriptions(update, context)
        return

    await query.answer()

    if action == "home":
        await query.edit_message_text(
            text="🏠 <b>Main Menu</b>\nSelect an option below:",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )

    elif action == "help":
        await query.edit_message_text(
            text=help_message(),
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )

    elif action == "scan":
        await query.edit_message_text(
            text=(
                "🔍 <b>Scan a Link</b>\n\n"
                "Please paste the URL you want me to extract.\n"
                "Just type it or paste it in the chat."
            ),
            parse_mode="HTML",
        )

    elif action == "cancel":
        await query.edit_message_text(
            text="🚫 Action cancelled.",
            reply_markup=main_menu_keyboard(),
        )


# ------------------------------------------------------------
# Registration
# ------------------------------------------------------------
def register_handlers(application) -> None:
    """Register all start/help/menu handlers."""
    from app.bot.handlers.subscribe import show_my_subscriptions

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))

    # Persistent ReplyKeyboard shortcuts
    application.add_handler(
        MessageHandler(filters.Regex(rf"^{Emoji.SEARCH} Send Link$"), send_link_prompt)
    )
    application.add_handler(
        MessageHandler(filters.Regex(rf"^{Emoji.SETTINGS} My Subscriptions$"), show_my_subscriptions)
    )
    application.add_handler(
        MessageHandler(filters.Regex(rf"^{Emoji.INFO} Help$"), help_command)
    )

    # Callback for menu navigation
    application.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu:"))