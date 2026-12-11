# ============================================================
# Stream Bot — User-Facing Messages
# All static text templates live here. Keeps handlers clean.
# ============================================================

from __future__ import annotations

import html

from app.bot.ui.theme import Emoji, UI, format_bold, format_code_block, header


# ------------------------------------------------------------
# Start / Help
# ------------------------------------------------------------
def start_message(first_name: str) -> str:
    safe_name = html.escape(first_name or "User")
    return (
        f"{Emoji.VIDEO} {format_bold(f'Welcome, {safe_name}!')}\n"
        f"{UI.DIVIDER}\n"
        f"I am a Media Extraction Bot. Send me a link to any video or post, "
        f"and I will try to find the direct stream/download link for you.\n\n"
        f"{Emoji.SEARCH} <b>How to use:</b>\n"
        f"1. Just paste a URL and send it.\n"
        f"2. Wait a few seconds while I scan the page.\n"
        f"3. I will return the direct link or a list of available links.\n\n"
        f"{Emoji.INFO} Use /help to see all commands."
    )


def help_message() -> str:
    return (
        f"{Emoji.INFO} {format_bold('Help & Commands')}\n"
        f"{UI.DIVIDER}\n"
        f"<b>User Commands:</b>\n"
        f"• /start - Start the bot\n"
        f"• /help - Show this message\n"
        f"• /subscribe - Subscribe to daily updates for a site\n"
        f"• /unsubscribe - Stop receiving updates\n"
        f"• /mysubs - List your active subscriptions\n\n"
        f"{Emoji.ADMIN} <b>Admin Commands:</b>\n"
        f"• /addsite - Add a new site to monitor\n"
        f"• /removesite - Remove a monitored site\n"
        f"• /listsites - List all monitored sites\n"
        f"• /stats - View bot statistics\n"
        f"• /broadcast - Send a message to all users"
    )


# ------------------------------------------------------------
# Link Processing
# ------------------------------------------------------------
def processing_link(url: str) -> str:
    return (
        f"{Emoji.LOADING} <b>Extracting...</b>\n"
        f"Please wait while I scan the page.\n\n"
        f"{Emoji.LINK} <code>{html.escape(url)}</code>"
    )


def extraction_success_direct(stream_url: str) -> str:
    return (
        f"{Emoji.SUCCESS} {format_bold('Stream Link Found!')}\n"
        f"{UI.DIVIDER}\n"
        f"{format_code_block(html.escape(stream_url))}\n\n"
        f"<i>Tap <b>Download in Telegram</b> below to fetch &amp; watch directly in chat.</i>"
    )


def extraction_success_forum(links: list[dict]) -> str:
    text = (
        f"{Emoji.SUCCESS} {format_bold(f'Found {len(links)} Links')}\n"
        f"{UI.DIVIDER}\n"
    )

    for i, link in enumerate(links, 1):
        title = link.get("text") or "Media Link"
        if len(title) > 50:
            title = title[:47] + "..."

        safe_title = html.escape(title)
        safe_url = html.escape(link["url"], quote=True)
        entry = f"{i}. <a href='{safe_url}'>{safe_title}</a>\n"

        if len(text) + len(entry) > 3800:
            text += "\n<i>(List truncated to fit Telegram limits)</i>"
            break
        text += entry

    return text


def extraction_error(url: str, error: str) -> str:
    return (
        f"{Emoji.ERROR} {format_bold('Extraction Failed')}\n"
        f"{UI.DIVIDER}\n"
        f"{Emoji.LINK} <code>{html.escape(url)}</code>\n\n"
        f"{Emoji.WARNING} <b>Reason:</b>\n"
        f"{html.escape(error)}"
    )


# ------------------------------------------------------------
# Subscriptions
# ------------------------------------------------------------
def ask_for_subscribe_url() -> str:
    return (
        f"{Emoji.INFO} <b>Subscribe to Updates</b>\n"
        f"{UI.DIVIDER}\n"
        f"Please send me the URL of the website you want to monitor.\n\n"
        f"<i>Example: https://example.com/news</i>"
    )


def subscribe_success(domain: str) -> str:
    return (
        f"{Emoji.SUCCESS} <b>Subscribed!</b>\n"
        f"{UI.DIVIDER}\n"
        f"You will now receive daily updates from:\n"
        f"{Emoji.LINK} <b>{html.escape(domain)}</b>"
    )


def subscribe_fail(reason: str) -> str:
    return (
        f"{Emoji.ERROR} <b>Subscription Failed</b>\n"
        f"{UI.DIVIDER}\n"
        f"{html.escape(reason)}"
    )


def my_subscriptions_list(sites: list[str]) -> str:
    if not sites:
        return f"{Emoji.INFO} You are not subscribed to any sites."

    text = f"{Emoji.SETTINGS} {format_bold('Your Subscriptions')}\n{UI.DIVIDER}\n"
    for i, domain in enumerate(sites, 1):
        text += f"{i}. {html.escape(domain)}\n"
    return text


# ------------------------------------------------------------
# Admin
# ------------------------------------------------------------
def admin_required() -> str:
    return f"{Emoji.CANCEL} <b>Access Denied.</b>\nThis command is for admins only."


def admin_stats(stats: dict) -> str:
    return (
        f"{Emoji.STATS} {format_bold('Bot Statistics')}\n"
        f"{UI.DIVIDER}\n"
        f"{Emoji.USERS} <b>Total Users:</b> {stats.get('users', 0)}\n"
        f"{Emoji.DATABASE} <b>Seen URLs:</b> {stats.get('seen_urls', 0)}\n"
        f"{Emoji.LINK} <b>Monitored Sites:</b> {stats.get('sites', 0)}\n"
        f"{Emoji.POST} <b>Posts Today:</b> {stats.get('posts_today', 0)}\n"
        f"{Emoji.TIME} <b>Uptime:</b> {stats.get('uptime', 'Unknown')}"
    )