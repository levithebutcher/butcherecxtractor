# ============================================================
# Stream Bot — UI Theme & Constants
# Centralizes emojis, formatting strings, and UI colors
# to ensure a consistent, premium look across all messages.
# ============================================================

from __future__ import annotations


# ------------------------------------------------------------
# Emojis (for consistent visual language)
# ------------------------------------------------------------
class Emoji:
    # Status
    SUCCESS = "✅"
    ERROR = "❌"
    WARNING = "⚠️"
    INFO = "ℹ️"
    LOADING = "⏳"
    SEARCH = "🔍"
    
    # Actions
    LINK = "🔗"
    DOWNLOAD = "📥"
    PLAY = "▶️"
    COPY = "📋"
    
    # Media / Content
    VIDEO = "🎬"
    PHOTO = "🖼️"
    FILE = "📁"
    MUSIC = "🎵"
    POST = "📝"
    
    # Admin / Stats
    ADMIN = "🛡️"
    STATS = "📊"
    USERS = "👥"
    SETTINGS = "⚙️"
    DATABASE = "🗄️"
    TIME = "🕒"
    PING = "🏓"
    
    # Navigation
    BACK = "⬅️"
    NEXT = "➡️"
    CANCEL = "🚫"
    REFRESH = "🔄"


# ------------------------------------------------------------
# UI Constants
# ------------------------------------------------------------
class UI:
    # Divider used in messages
    DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
    SUB_DIVIDER = "────────────────────"
    
    # Standard spacing
    NEW_LINE = "\n"
    DOUBLE_NEW_LINE = "\n\n"


# ------------------------------------------------------------
# Pre-built Message Blocks
# ------------------------------------------------------------
def header(title: str, emoji: str = "") -> str:
    """Standard message header."""
    prefix = f"{emoji} " if emoji else ""
    return f"<b>{prefix}{title}</b>\n{UI.DIVIDER}"


def footer(text: str = "") -> str:
    """Standard message footer."""
    if text:
        return f"\n{UI.SUB_DIVIDER}\n<i>{text}</i>"
    return f"\n{UI.DIVIDER}"


def format_link(title: str, url: str) -> str:
    """Format a clickable link with an emoji."""
    return f"{Emoji.LINK} <a href='{url}'>{title}</a>"


def format_code_block(text: str) -> str:
    """Format text as inline code (for easy copying)."""
    return f"<code>{text}</code>"


def format_bold(text: str) -> str:
    return f"<b>{text}</b>"


def format_italic(text: str) -> str:
    return f"<i>{text}</i>"