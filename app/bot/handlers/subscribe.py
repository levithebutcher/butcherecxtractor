# ============================================================
# Stream Bot — Subscription Handlers
# Handles /subscribe, /unsubscribe, /mysubs and their callbacks.
# ============================================================

from __future__ import annotations

import logging
from urllib.parse import urlparse

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app.bot.ui.keyboards import (
    cancel_keyboard,
    main_menu_keyboard,
    subscription_list_keyboard,
    unsubscribe_confirm_keyboard,
)
from app.bot.ui.messages import (
    ask_for_subscribe_url,
    my_subscriptions_list,
    subscribe_fail,
    subscribe_success,
)
from app.db.models import Site, Subscription, User
from app.db.session import get_session
from app.feeds.scheduler import add_site_job
from app.utils.url import get_registered_domain, validate_url
from app.utils.validators import CallbackData

logger = logging.getLogger(__name__)

# Conversation states
WAITING_FOR_URL = 1


# ------------------------------------------------------------
# Helper: Get or create site
# ------------------------------------------------------------
async def _get_or_create_site(url: str) -> Site:
    domain = get_registered_domain(url)
    async with get_session() as session:
        result = await session.execute(select(Site).where(Site.url == url))
        site = result.scalar_one_or_none()
        
        if not site:
            site = Site(url=url, domain=domain, is_active=True)
            session.add(site)
            await session.commit()
            await session.refresh(site)
            logger.info("Created new site: %s", domain)
            
    return site


# ------------------------------------------------------------
# Commands
# ------------------------------------------------------------
async def subscribe_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """/subscribe - Start the subscription flow."""
    if not update.message:
        return ConversationHandler.END
        
    await update.message.reply_text(
        text=ask_for_subscribe_url(),
        reply_markup=cancel_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    return WAITING_FOR_URL


async def receive_url_for_sub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Receive the URL and create the subscription."""
    if not update.message or not update.message.text or not update.effective_user:
        return ConversationHandler.END

    raw_url = update.message.text.strip()
    
    try:
        url = validate_url(raw_url)
    except Exception as e:
        await update.message.reply_text(
            text=subscribe_fail(str(e)),
            reply_markup=cancel_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return WAITING_FOR_URL  # Ask again

    tg_id = update.effective_user.id
    
    try:
        site = await _get_or_create_site(url)
        
        async with get_session() as session:
            # Get user
            user_result = await session.execute(select(User).where(User.telegram_id == tg_id))
            user = user_result.scalar_one()
            
            # Check if already subscribed
            sub_result = await session.execute(
                select(Subscription).where(
                    Subscription.user_id == user.id,
                    Subscription.site_id == site.id
                )
            )
            if sub_result.scalar_one_or_none():
                await update.message.reply_text(
                    text=subscribe_fail(f"You are already subscribed to {site.domain}."),
                    reply_markup=main_menu_keyboard(),
                    parse_mode=ParseMode.HTML,
                )
                return ConversationHandler.END

            # Create subscription
            new_sub = Subscription(user_id=user.id, site_id=site.id)
            session.add(new_sub)
            await session.commit()
            
        # Ensure scheduler job exists (in case it's a newly added site)
        add_site_job(site)

        await update.message.reply_text(
            text=subscribe_success(site.domain),
            reply_markup=main_menu_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        
    except Exception as e:
        logger.error("Subscription error: %s", e)
        await update.message.reply_text(
            text=subscribe_fail("Failed to save subscription. Please try again later."),
            reply_markup=main_menu_keyboard(),
            parse_mode=ParseMode.HTML,
        )

    return ConversationHandler.END


# ------------------------------------------------------------
# My Subscriptions
# ------------------------------------------------------------
async def show_my_subscriptions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the user's active subscriptions (called by command or callback)."""
    query = update.callback_query
    if query:
        await query.answer()
        tg_id = query.from_user.id
    else:
        tg_id = update.effective_user.id

    async with get_session() as session:
        user_result = await session.execute(select(User).where(User.telegram_id == tg_id))
        user = user_result.scalar_one_or_none()
        
        if not user:
            return

        sub_result = await session.execute(
            select(Site.domain)
            .join(Subscription)
            .where(Subscription.user_id == user.id)
        )
        domains = list(sub_result.scalars().all())

    text = my_subscriptions_list(domains)
    
    if domains:
        keyboard = subscription_list_keyboard(domains)
    else:
        keyboard = main_menu_keyboard()

    if query:
        await query.edit_message_text(
            text=text,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(
            text=text,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )


# ------------------------------------------------------------
# Callbacks (Unsubscribe flow)
# ------------------------------------------------------------
async def sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle callbacks from the subscription keyboard."""
    query = update.callback_query
    if not query:
        return
    await query.answer()

    try:
        cb = CallbackData.parse(query.data)
    except ValueError:
        return

    if cb.action != "sub":
        return

    action = cb.args[0] if cb.args else ""
    domain = cb.args[1] if len(cb.args) > 1 else ""

    if action == "unsub":
        # Ask for confirmation
        await query.edit_message_text(
            text=f"Are you sure you want to unsubscribe from <b>{domain}</b>?",
            reply_markup=unsubscribe_confirm_keyboard(domain),
            parse_mode=ParseMode.HTML,
        )
        
    elif action == "confirm_unsub":
        tg_id = query.from_user.id
        
        async with get_session() as session:
            # Find user
            user_result = await session.execute(select(User).where(User.telegram_id == tg_id))
            user = user_result.scalar_one_or_none()
            
            # Find site
            site_result = await session.execute(select(Site).where(Site.domain == domain))
            site = site_result.scalar_one_or_none()
            
            if user and site:
                await session.execute(
                    delete(Subscription).where(
                        Subscription.user_id == user.id,
                        Subscription.site_id == site.id
                    )
                )
                await session.commit()
                
        await query.edit_message_text(
            text=f"✅ You have unsubscribed from <b>{domain}</b>.",
            reply_markup=main_menu_keyboard(),
            parse_mode=ParseMode.HTML,
        )


# ------------------------------------------------------------
# Cancel
# ------------------------------------------------------------
async def cancel_conversation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancel the conversation."""
    query = update.callback_query
    if query:
        await query.answer()
        await query.edit_message_text(
            text="🚫 Subscription cancelled.",
            reply_markup=main_menu_keyboard(),
        )
    elif update.message:
        await update.message.reply_text(
            text="🚫 Subscription cancelled.",
            reply_markup=main_menu_keyboard(),
        )
    return ConversationHandler.END


# ------------------------------------------------------------
# Registration
# ------------------------------------------------------------
def register_handlers(application) -> None:
    # Conversation for adding subscription
    sub_conv = ConversationHandler(
        entry_points=[CommandHandler("subscribe", subscribe_command)],
        states={
            WAITING_FOR_URL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_url_for_sub)
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conversation),
            CallbackQueryHandler(cancel_conversation, pattern=r"^menu:cancel$"),
        ],
    )
    application.add_handler(sub_conv)

    # View subscriptions
    application.add_handler(CommandHandler("mysubs", show_my_subscriptions))
    application.add_handler(CommandHandler("unsubscribe", show_my_subscriptions))
    
    # Subscription callbacks
    application.add_handler(CallbackQueryHandler(sub_callback, pattern=r"^sub:"))