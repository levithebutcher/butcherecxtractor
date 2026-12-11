# ============================================================
# Stream Bot — UI Keyboards
# Inline and reply keyboards with premium styling.
# ============================================================

from __future__ import annotations

from typing import Optional

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.bot.ui.theme import Emoji
from app.utils.validators import CallbackData


# ------------------------------------------------------------
# Main Menus
# ------------------------------------------------------------
def main_menu_keyboard() -> InlineKeyboardMarkup:
    """The primary dashboard keyboard."""
    keyboard = [
        [
            InlineKeyboardButton(f"{Emoji.SEARCH} Scan Link", callback_data="menu:scan"),
            InlineKeyboardButton(f"{Emoji.SETTINGS} Subscriptions", callback_data="menu:subs"),
        ],
        [
            InlineKeyboardButton(f"{Emoji.INFO} Help", callback_data="menu:help"),
        ]
    ]
    return InlineKeyboardMarkup(keyboard)


def cancel_keyboard() -> InlineKeyboardMarkup:
    """Standard cancel button for multi-step processes."""
    keyboard = [
        [InlineKeyboardButton(f"{Emoji.CANCEL} Cancel", callback_data="menu:cancel")]
    ]
    return InlineKeyboardMarkup(keyboard)


# ------------------------------------------------------------
# Action Keyboards (Post-Extraction)
# ------------------------------------------------------------
def extraction_result_keyboard(download_token: str) -> InlineKeyboardMarkup:
    """Keyboard shown after a direct stream is found."""
    keyboard = [
        [
            InlineKeyboardButton(
                f"{Emoji.DOWNLOAD} Download in Telegram",
                callback_data=f"dl:{download_token}",
            ),
        ],
        [
            InlineKeyboardButton(f"{Emoji.REFRESH} Scan Again", callback_data="menu:scan"),
            InlineKeyboardButton(f"{Emoji.BACK} Main Menu", callback_data="menu:home"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def refresh_only_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton(f"{Emoji.REFRESH} Refresh List", callback_data="menu:refresh")]
    ]
    return InlineKeyboardMarkup(keyboard)


# ------------------------------------------------------------
# Subscription Management
# ------------------------------------------------------------
def subscription_list_keyboard(sites: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    """
    Keyboard for managing subscriptions.
    Uses site_id in callback data to stay within Telegram's 64-byte limit
    and unambiguously identify sites.
    Callback format: 'sub:unsub:<site_id>'
    """
    keyboard = []
    for site_id, domain in sites:
        keyboard.append([
            InlineKeyboardButton(
                f"{Emoji.CANCEL} Unsub {domain[:40]}",
                callback_data=CallbackData(action="sub", args=["unsub", str(site_id)]).serialize()
            )
        ])

    keyboard.append([InlineKeyboardButton(f"{Emoji.BACK} Back", callback_data="menu:home")])
    return InlineKeyboardMarkup(keyboard)


def unsubscribe_confirm_keyboard(site_id: int) -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton(
                f"{Emoji.SUCCESS} Yes, Unsubscribe",
                callback_data=CallbackData(action="sub", args=["confirm_unsub", str(site_id)]).serialize()
            )
        ],
        [
            InlineKeyboardButton(f"{Emoji.CANCEL} No, Go Back", callback_data="menu:subs")
        ]
    ]
    return InlineKeyboardMarkup(keyboard)


# ------------------------------------------------------------
# Admin Keyboards
# ------------------------------------------------------------
def admin_panel_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton(f"{Emoji.STATS} Stats", callback_data="admin:stats"),
            InlineKeyboardButton(f"{Emoji.DATABASE} Sites", callback_data="admin:listsites"),
        ],
        [
            InlineKeyboardButton(f"{Emoji.BACK} Close", callback_data="admin:close"),
        ]
    ]
    return InlineKeyboardMarkup(keyboard)


def admin_sites_select_keyboard(sites: list[tuple[int, str, bool]]) -> InlineKeyboardMarkup:
    """List sites as buttons so admin can select one to pause/resume/delete."""
    keyboard = []
    for site_id, domain, is_active in sites:
        icon = "🟢" if is_active else "🔴"
        keyboard.append([
            InlineKeyboardButton(
                f"{icon} #{site_id} {domain[:40]}",
                callback_data=CallbackData(action="admin", args=["select_site", str(site_id)]).serialize(),
            )
        ])
    keyboard.append([InlineKeyboardButton(f"{Emoji.BACK} Back", callback_data="admin:listsites")])
    return InlineKeyboardMarkup(keyboard)


def admin_site_management_keyboard(site_id: int, is_active: bool) -> InlineKeyboardMarkup:
    """
    Keyboard for toggling/removing a specific site.
    """
    toggle_text = f"{Emoji.WARNING} Pause" if is_active else f"{Emoji.SUCCESS} Resume"
    
    keyboard = [
        [
            InlineKeyboardButton(
                toggle_text,
                callback_data=CallbackData(action="admin", args=["toggle_site", str(site_id)]).serialize()
            )
        ],
        [
            InlineKeyboardButton(
                f"{Emoji.ERROR} Delete",
                callback_data=CallbackData(action="admin", args=["del_site", str(site_id)]).serialize()
            )
        ],
        [
            InlineKeyboardButton(f"{Emoji.BACK} Back to Sites", callback_data="admin:listsites")
        ]
    ]
    return InlineKeyboardMarkup(keyboard)


# ------------------------------------------------------------
# Quick Reply (Persistent Keyboard)
# ------------------------------------------------------------
def persistent_menu_keyboard() -> ReplyKeyboardMarkup:
    """
    A persistent keyboard attached to the bottom of the screen.
    Used on /start to give quick access.
    """
    keyboard = [
        [KeyboardButton(f"{Emoji.SEARCH} Send Link")],
        [KeyboardButton(f"{Emoji.SETTINGS} My Subscriptions"), KeyboardButton(f"{Emoji.INFO} Help")]
    ]
    return ReplyKeyboardMarkup(
        keyboard,
        resize_keyboard=True,
        input_field_placeholder="Paste a link here..."
    )