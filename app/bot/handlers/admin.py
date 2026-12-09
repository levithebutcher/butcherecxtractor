# ============================================================
# Stream Bot — Admin Handlers
# Admin-only commands: /stats, /addsite, /removesite, /listsites, /broadcast
# ============================================================

from __future__ import annotations

import logging
import time
from datetime import datetime

from sqlalchemy import delete, func, select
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
    admin_panel_keyboard,
    admin_site_management_keyboard,
    cancel_keyboard,
    main_menu_keyboard,
)
from app.bot.ui.messages import (
    admin_required,
    admin_stats,
    subscribe_fail,
    subscribe_success,
)
from app.core.timezone import now_local
from app.db.models import Post, SeenURL, Site, Subscription, User
from app.db.session import get_session, healthcheck
from app.feeds.scheduler import add_site_job, remove_site_job
from app.services.notifier import broadcast_message
from app.utils.url import get_registered_domain, validate_url
from app.utils.validators import CallbackData, is_admin
from config.settings import get_settings

logger = logging.getLogger(__name__)

# Conversation states
WAITING_FOR_SITE_URL = 1
WAITING_FOR_BROADCAST_MSG = 2


# ------------------------------------------------------------
# Auth Check Helper
# ------------------------------------------------------------
def _check_admin(update: Update) -> bool:
    settings = get_settings()
    user_id = update.effective_user.id if update.effective_user else 0
    return is_admin(user_id, settings.admin_ids)


# ------------------------------------------------------------
# /stats
# ------------------------------------------------------------
async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not _check_admin(update):
        if update.message:
            await update.message.reply_text(admin_required())
        return

    is_db_healthy = await healthcheck()
    if not is_db_healthy:
        await update.message.reply_text("❌ Database is not responding.")
        return

    # Gather stats
    async with get_session() as session:
        users_count = await session.scalar(select(func.count()).select_from(User))
        sites_count = await session.scalar(select(func.count()).select_from(Site))
        seen_count = await session.scalar(select(func.count()).select_from(SeenURL))
        
        # Posts today
        today = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
        posts_today = await session.scalar(
            select(func.count()).select_from(Post).where(Post.discovered_at >= today)
        )

    stats = {
        "users": users_count or 0,
        "sites": sites_count or 0,
        "seen_urls": seen_count or 0,
        "posts_today": posts_today or 0,
        "uptime": "Bot is running",
    }

    await update.message.reply_text(
        text=admin_stats(stats),
        reply_markup=admin_panel_keyboard(),
        parse_mode=ParseMode.HTML,
    )


# ------------------------------------------------------------
# /broadcast
# ------------------------------------------------------------
async def broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not _check_admin(update):
        return ConversationHandler.END

    await update.message.reply_text(
        "📢 <b>Broadcast Mode</b>\n\nSend the message you want to broadcast to all users. (HTML supported)\n\n"
        "Type /cancel to abort.",
        reply_markup=cancel_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    return WAITING_FOR_BROADCAST_MSG


async def broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ConversationHandler.END

    msg_text = update.message.text
    await update.message.reply_text("⏳ Broadcasting... This may take a while.")

    # Get all active user IDs
    async with get_session() as session:
        result = await session.execute(select(User.telegram_id).where(User.is_blocked == False))
        user_ids = list(result.scalars().all())

    # Send broadcast
    sent_count = await broadcast_message(context.bot, user_ids, msg_text)

    await update.message.reply_text(
        f"✅ Broadcast sent to {sent_count} users.",
        reply_markup=main_menu_keyboard(),
    )
    return ConversationHandler.END


# ------------------------------------------------------------
# /addsite
# ------------------------------------------------------------
async def addsite_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not _check_admin(update):
        return ConversationHandler.END

    await update.message.reply_text(
        "🌐 <b>Add New Site</b>\n\n"
        "Please send the URL of the site you want to monitor.\n"
        "Type /cancel to abort.",
        reply_markup=cancel_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    return WAITING_FOR_SITE_URL


async def addsite_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return ConversationHandler.END

    raw_url = update.message.text.strip()
    try:
        url = validate_url(raw_url)
        domain = get_registered_domain(url)
    except Exception as e:
        await update.message.reply_text(f"❌ Invalid URL: {e}")
        return WAITING_FOR_SITE_URL

    async with get_session() as session:
        existing = await session.scalar(select(Site).where(Site.url == url))
        if existing:
            await update.message.reply_text(
                f"⚠️ Site {domain} is already in the database.",
                reply_markup=main_menu_keyboard(),
            )
            return ConversationHandler.END

        new_site = Site(url=url, domain=domain, is_active=True)
        session.add(new_site)
        await session.commit()
        await session.refresh(new_site)

    # Schedule it
    add_site_job(new_site)

    await update.message.reply_text(
        f"✅ Site <b>{domain}</b> added and scheduled for monitoring.",
        reply_markup=main_menu_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


# ------------------------------------------------------------
# /listsites & Manage
# ------------------------------------------------------------
async def listsites_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query:
        await query.answer()
        is_admin_user = is_admin(query.from_user.id, get_settings().admin_ids)
    else:
        is_admin_user = _check_admin(update)

    if not is_admin_user:
        if update.message:
            await update.message.reply_text(admin_required())
        return

    async with get_session() as session:
        result = await session.execute(select(Site).order_by(Site.id))
        sites = result.scalars().all()

    if not sites:
        text = "No sites currently monitored."
    else:
        text = "🌐 <b>Monitored Sites</b>\n\n"
        for s in sites:
            status = "🟢 Active" if s.is_active else "🔴 Paused"
            text += f"ID: {s.id} | {s.domain} ({status})\n"

    keyboard = [
        [__import__("telegram").InlineKeyboardButton("⚙️ Manage Sites", callback_data="admin:manage_sites")]
    ]

    if query:
        await query.edit_message_text(
            text=text,
            reply_markup=__import__("telegram").InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(
            text=text,
            reply_markup=__import__("telegram").InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.HTML,
        )


# ------------------------------------------------------------
# Admin Callbacks
# ------------------------------------------------------------
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    if not is_admin(query.from_user.id, get_settings().admin_ids):
        await query.edit_message_text("❌ Access Denied.")
        return

    try:
        cb = CallbackData.parse(query.data)
    except ValueError:
        return

    action = cb.args[0] if cb.args else ""

    if action == "stats":
        await stats_command(update, context)
    elif action == "listsites":
        await listsites_command(update, context)
    elif action == "close":
        await query.edit_message_text("Closed admin panel.", reply_markup=main_menu_keyboard())
    
    elif action == "toggle_site":
        site_id = int(cb.args[1])
        async with get_session() as session:
            site = await session.get(Site, site_id)
            if site:
                site.is_active = not site.is_active
                await session.commit()
                status = "resumed" if site.is_active else "paused"
                await query.edit_message_text(
                    f"✅ Site {site.domain} {status}.",
                    reply_markup=admin_site_management_keyboard(site.id, site.is_active)
                )
                
    elif action == "del_site":
        site_id = int(cb.args[1])
        async with get_session() as session:
            site = await session.get(Site, site_id)
            if site:
                domain = site.domain
                await session.delete(site)
                await session.commit()
                remove_site_job(site_id)
                await query.edit_message_text(f"🗑️ Site {domain} deleted.")


# ------------------------------------------------------------
# Cancel
# ------------------------------------------------------------
async def cancel_admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query:
        await query.answer()
        await query.edit_message_text("🚫 Admin action cancelled.", reply_markup=main_menu_keyboard())
    elif update.message:
        await update.message.reply_text("🚫 Admin action cancelled.", reply_markup=main_menu_keyboard())
    return ConversationHandler.END


# ------------------------------------------------------------
# Registration
# ------------------------------------------------------------
def register_handlers(application) -> None:
    # Commands
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("listsites", listsites_command))
    
    # /addsite Conversation
    add_site_conv = ConversationHandler(
        entry_points=[CommandHandler("addsite", addsite_start)],
        states={
            WAITING_FOR_SITE_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, addsite_receive)],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_action)],
    )
    application.add_handler(add_site_conv)

    # /broadcast Conversation
    broadcast_conv = ConversationHandler(
        entry_points=[CommandHandler("broadcast", broadcast_start)],
        states={
            WAITING_FOR_BROADCAST_MSG: [MessageHandler(filters.TEXT & ~filters.COMMAND, broadcast_send)],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_action)],
    )
    application.add_handler(broadcast_conv)
    
    # Callbacks
    application.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^admin:"))