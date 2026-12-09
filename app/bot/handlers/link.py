# ============================================================
# Stream Bot — Link Handler
# Catches raw URLs sent by users, runs the extraction pipeline,
# and replies with the results.
# ============================================================

from __future__ import annotations

import html
import logging
import re
from typing import Optional

from telegram import MessageEntity, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes, MessageHandler, filters

from app.bot.handlers.start import _register_or_update_user
from app.bot.ui.keyboards import extraction_result_keyboard
from app.bot.ui.messages import (
    extraction_error,
    extraction_success_direct,
    extraction_success_forum,
    processing_link,
)
from app.core.exceptions import user_message_for
from app.extractors import pipeline
from app.utils.url import validate_url
from app.utils.validators import is_probably_spam

logger = logging.getLogger(__name__)


def _extract_url_from_message(message) -> Optional[str]:
    """Extract the first http(s) URL from Telegram message entities or text."""
    text = message.text or ""
    if message.entities:
        for entity in message.entities:
            if entity.type == MessageEntity.TEXT_LINK and entity.url:
                return entity.url.strip()
            if entity.type == MessageEntity.URL:
                candidate = text[entity.offset : entity.offset + entity.length].strip()
                if not candidate.startswith(("http://", "https://")):
                    candidate = "https://" + candidate
                return candidate

    match = re.search(r"https?://\S+", text)
    if match:
        return match.group(0).strip()
    return text.strip()


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle a raw URL message from the user.
    """
    message = update.message
    if not message or not message.text:
        return

    await _register_or_update_user(update)

    raw_url = _extract_url_from_message(message) or ""

    # Quick check to avoid processing junk
    if is_probably_spam(raw_url):
        await message.reply_text(
            "❌ Please send a valid URL starting with http:// or https://",
            parse_mode=ParseMode.HTML,
        )
        return

    try:
        url = validate_url(raw_url)
    except Exception as exc:
        await message.reply_text(
            f"❌ {html.escape(user_message_for(exc))}",
            parse_mode=ParseMode.HTML,
        )
        return

    # 1. Send loading message
    loading_msg = await message.reply_text(
        text=processing_link(url),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )

    # 2. Run extraction
    try:
        result = await pipeline.extract(url)

        # 3. Handle result
        if result.success:
            if result.stream_url:
                # Direct stream link found
                text = extraction_success_direct(result.stream_url)
                keyboard = extraction_result_keyboard(result.stream_url)

                try:
                    await loading_msg.edit_text(
                        text=text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                        disable_web_page_preview=True,
                    )
                except TelegramError:
                    # Fallback if Telegram rejects the URL in InlineKeyboardButton
                    await loading_msg.edit_text(
                        text=text,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
            elif result.forum_links:
                # Forum multi-link found
                text = extraction_success_forum(result.forum_links)

                await loading_msg.edit_text(
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
        else:
            # Extraction failed
            error_msg = user_message_for(result.error or Exception("Unknown error"))
            text = extraction_error(url, error_msg)

            await loading_msg.edit_text(
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )

    except Exception as exc:
        logger.error("Link handler failed: %s", exc, exc_info=True)
        await loading_msg.edit_text(
            text=f"❌ <b>An unexpected error occurred.</b>\n<code>{html.escape(str(exc)[:100])}</code>",
            parse_mode=ParseMode.HTML,
        )


# ------------------------------------------------------------
# Registration
# ------------------------------------------------------------
def register_handlers(application) -> None:
    """Register the URL handler."""
    # Match any text that looks like a URL (but not commands starting with /)
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.Entity("url"),
            handle_url,
        )
    )
    
    # Also catch text that doesn't have a formal URL entity but looks like one
    # (Telegram sometimes misses entities if the user types weird spaces)
    # We can use a regex filter as a fallback.
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.Regex(r"https?://"),
            handle_url,
        )
    )