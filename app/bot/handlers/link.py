# ============================================================
# Stream Bot — Link Handler
# Catches raw URLs sent by users, runs the extraction pipeline,
# and replies with the results.
# ============================================================

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, MessageHandler, filters

from app.bot.ui.keyboards import extraction_result_keyboard
from app.bot.ui.messages import (
    extraction_error,
    extraction_success_direct,
    extraction_success_forum,
    processing_link,
)
from app.core.exceptions import user_message_for
from app.extractors import pipeline
from app.utils.validators import is_probably_spam
from config.settings import get_settings

logger = logging.getLogger(__name__)


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle a raw URL message from the user.
    """
    message = update.message
    if not message or not message.text:
        return

    url = message.text.strip()
    
    # Quick check to avoid processing junk
    if is_probably_spam(url):
        await message.reply_text(
            "❌ Please send a valid URL starting with http:// or https://",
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
        # We run the pipeline directly here
        result = await pipeline.extract(url)
        
        # 3. Handle result
        if result.success:
            if result.stream_url:
                # Direct stream link found
                text = extraction_success_direct(result.stream_url)
                keyboard = extraction_result_keyboard(result.stream_url)
                
                await loading_msg.edit_text(
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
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
            text=f"❌ <b>An unexpected error occurred.</b>\n<code>{str(exc)[:100]}</code>",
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