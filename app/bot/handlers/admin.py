# ============================================================
# Stream Bot — Admin Handlers
# Admin-only commands: /stats, /addsite, /removesite, /listsites, /broadcast
# ============================================================

from __future__ import annotations

import html
import logging

from sqlalchemy import func, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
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
    admin_sites_select_keyboard,
    cancel_keyboard,
    main_menu_keyboard,
)
from app.bot.ui.messages import (
    admin_required,
    admin_stats,
)
from app.core.timezone import now_local, to_utc
from app.db.models import Post, SeenURL, Site, User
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
    query = update.callback_query
    if not _check_admin(update):
        if query:
            await query.edit_message_text(admin_required(), parse_mode=ParseMode.HTML)
        elif update.message:
            await update.message.reply_text(admin_required(), parse_mode=ParseMode.HTML)
        return

    is_db_healthy = await healthcheck()
    if not is_db_healthy:
        if query:
            await query.edit_message_text("❌ Database is not responding.")
        elif update.message:
            await update.message.reply_text("❌ Database is not responding.")
        return

    # Gather stats
    async with get_session() as session:
        users_count = await session.scalar(select(func.count()).select_from(User))
        sites_count = await session.scalar(select(func.count()).select_from(Site))
        seen_count = await session.scalar(select(func.count()).select_from(SeenURL))

        # Posts today (in IST converted to UTC for DB comparison)
        today_start_local = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
        today_start_utc = to_utc(today_start_local)
        posts_today = await session.scalar(
            select(func.count()).select_from(Post).where(Post.discovered_at >= today_start_utc)
        )

    stats = {
        "users": users_count or 0,
        "sites": sites_count or 0,
        "seen_urls": seen_count or 0,
        "posts_today": posts_today or 0,
        "uptime": "Bot is running",
    }

    if query:
        await query.edit_message_text(
            text=admin_stats(stats),
            reply_markup=admin_panel_keyboard(),
            parse_mode=ParseMode.HTML,
        )
    elif update.message:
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
        if update.message:
            await update.message.reply_text(admin_required(), parse_mode=ParseMode.HTML)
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
        f"✅ Broadcast sent to {sent_count}/{len(user_ids)} users.",
        reply_markup=main_menu_keyboard(),
    )
    return ConversationHandler.END


# ------------------------------------------------------------
# /addsite
# ------------------------------------------------------------
async def addsite_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not _check_admin(update):
        if update.message:
            await update.message.reply_text(admin_required(), parse_mode=ParseMode.HTML)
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
        await update.message.reply_text(
            f"❌ Invalid URL: {html.escape(str(e))}",
            reply_markup=cancel_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return WAITING_FOR_SITE_URL

    async with get_session() as session:
        existing = await session.scalar(select(Site).where(Site.url == url))
        if existing:
            await update.message.reply_text(
                f"⚠️ Site <b>{html.escape(domain)}</b> is already in the database.",
                reply_markup=main_menu_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return ConversationHandler.END

        new_site = Site(url=url, domain=domain, is_active=True)
        session.add(new_site)
        await session.commit()
        await session.refresh(new_site)

    # Schedule it
    add_site_job(new_site)

    await update.message.reply_text(
        f"✅ Site <b>{html.escape(domain)}</b> added and scheduled for monitoring.",
        reply_markup=main_menu_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


# ------------------------------------------------------------
# /removesite
# ------------------------------------------------------------
async def removesite_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not _check_admin(update):
        if update.message:
            await update.message.reply_text(admin_required(), parse_mode=ParseMode.HTML)
        return

    args = context.args or []
    if not args:
        async with get_session() as session:
            result = await session.execute(select(Site).order_by(Site.id))
            sites = result.scalars().all()
        if not sites:
            await update.message.reply_text("No sites currently monitored.")
            return
        await update.message.reply_text(
            "🗑️ Select a site to manage or remove (or use <code>/removesite &lt;id&gt;</code>):",
            reply_markup=admin_sites_select_keyboard([(s.id, s.domain, s.is_active) for s in sites]),
            parse_mode=ParseMode.HTML,
        )
        return

    target = args[0].strip()
    async with get_session() as session:
        site = None
        if target.isdigit():
            site = await session.get(Site, int(target))
        else:
            result = await session.execute(select(Site).where(Site.domain == target.lower()))
            site = result.scalars().first()

        if not site:
            await update.message.reply_text(f"❌ Site not found: {html.escape(target)}")
            return

        site_id = site.id
        domain = site.domain
        await session.delete(site)
        await session.commit()

    remove_site_job(site_id)
    await update.message.reply_text(
        f"🗑️ Site <b>{html.escape(domain)}</b> (ID {site_id}) deleted.",
        parse_mode=ParseMode.HTML,
    )


# ------------------------------------------------------------
# /listsites & Manage
# ------------------------------------------------------------
async def listsites_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not _check_admin(update):
        if query:
            await query.edit_message_text(admin_required(), parse_mode=ParseMode.HTML)
        elif update.message:
            await update.message.reply_text(admin_required(), parse_mode=ParseMode.HTML)
        return

    async with get_session() as session:
        result = await session.execute(select(Site).order_by(Site.id))
        sites = result.scalars().all()

    if not sites:
        text = "No sites currently monitored."
        reply_markup = admin_panel_keyboard()
    else:
        text = "🌐 <b>Monitored Sites</b>\n\n"
        for s in sites:
            status = "🟢 Active" if s.is_active else "🔴 Paused"
            text += f"ID: {s.id} | {html.escape(s.domain)} ({status})\n"
        reply_markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("⚙️ Manage Sites", callback_data="admin:manage_sites")],
                [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin:stats")],
            ]
        )

    if query:
        await query.edit_message_text(
            text=text,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
        )
    elif update.message:
        await update.message.reply_text(
            text=text,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
        )


# ------------------------------------------------------------
# Admin Callbacks
# ------------------------------------------------------------
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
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

    elif action == "manage_sites":
        async with get_session() as session:
            result = await session.execute(select(Site).order_by(Site.id))
            sites = result.scalars().all()
        if not sites:
            await query.edit_message_text("No sites currently monitored.", reply_markup=admin_panel_keyboard())
            return
        await query.edit_message_text(
            "⚙️ <b>Select a Site to Manage</b>",
            reply_markup=admin_sites_select_keyboard([(s.id, s.domain, s.is_active) for s in sites]),
            parse_mode=ParseMode.HTML,
        )

    elif action == "select_site" and len(cb.args) > 1:
        try:
            site_id = int(cb.args[1])
        except ValueError:
            return
        async with get_session() as session:
            site = await session.get(Site, site_id)
        if not site:
            await query.edit_message_text("❌ Site not found.", reply_markup=admin_panel_keyboard())
            return
        status_text = "🟢 Active" if site.is_active else "🔴 Paused"
        err_line = f"\n⚠️ Last error: <code>{html.escape(site.last_error[:120])}</code>" if site.last_error else ""
        await query.edit_message_text(
            f"🌐 <b>{html.escape(site.domain)}</b> (ID {site.id})\n"
            f"URL: <code>{html.escape(site.url)}</code>\n"
            f"Status: {status_text}\n"
            f"Failures: {site.consecutive_failures}{err_line}",
            reply_markup=admin_site_management_keyboard(site.id, site.is_active),
            parse_mode=ParseMode.HTML,
        )

    elif action == "toggle_site" and len(cb.args) > 1:
        try:
            site_id = int(cb.args[1])
        except ValueError:
            return
        async with get_session() as session:
            site = await session.get(Site, site_id)
            if site:
                site.is_active = not site.is_active
                await session.commit()
                await session.refresh(site)
                if site.is_active:
                    add_site_job(site)
                else:
                    remove_site_job(site.id)
                status = "resumed" if site.is_active else "paused"
                await query.edit_message_text(
                    f"✅ Site <b>{html.escape(site.domain)}</b> {status}.",
                    reply_markup=admin_site_management_keyboard(site.id, site.is_active),
                    parse_mode=ParseMode.HTML,
                )

    elif action == "del_site" and len(cb.args) > 1:
        try:
            site_id = int(cb.args[1])
        except ValueError:
            return
        async with get_session() as session:
            site = await session.get(Site, site_id)
            if site:
                domain = site.domain
                await session.delete(site)
                await session.commit()
                remove_site_job(site_id)
                await query.edit_message_text(
                    f"🗑️ Site <b>{html.escape(domain)}</b> deleted.",
                    reply_markup=admin_panel_keyboard(),
                    parse_mode=ParseMode.HTML,
                )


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
    application.add_handler(CommandHandler("removesite", removesite_command))

    # /addsite Conversation
    add_site_conv = ConversationHandler(
        entry_points=[CommandHandler("addsite", addsite_start)],
        states={
            WAITING_FOR_SITE_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, addsite_receive)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_admin_action),
            CallbackQueryHandler(cancel_admin_action, pattern=r"^menu:cancel$"),
        ],
    )
    application.add_handler(add_site_conv)

    # /broadcast Conversation
    broadcast_conv = ConversationHandler(
        entry_points=[CommandHandler("broadcast", broadcast_start)],
        states={
            WAITING_FOR_BROADCAST_MSG: [MessageHandler(filters.TEXT & ~filters.COMMAND, broadcast_send)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_admin_action),
            CallbackQueryHandler(cancel_admin_action, pattern=r"^menu:cancel$"),
        ],
    )
    application.add_handler(broadcast_conv)

    # Callbacks
    application.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^admin:"))