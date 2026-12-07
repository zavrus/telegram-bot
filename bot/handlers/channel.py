from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ContentType, Message

from bot.config import Settings
from bot.database import Database
from bot.keyboards import build_channel_contact_keyboard
from bot.utils import build_bot_deep_link, escape_html, truncate_text

logger = logging.getLogger(__name__)

router = Router(name="channel")

_SIGNABLE_CONTENT_TYPES = {
    ContentType.TEXT,
    ContentType.PHOTO,
    ContentType.VIDEO,
    ContentType.ANIMATION,
    ContentType.DOCUMENT,
    ContentType.AUDIO,
    ContentType.VOICE,
    ContentType.VIDEO_NOTE,
    ContentType.STICKER,
    ContentType.POLL,
}

# Bounded in-memory deduplication for media groups arriving concurrently
_media_group_locks: dict[str, asyncio.Lock] = {}
_seen_media_groups: OrderedDict[str, None] = OrderedDict()
_MAX_SEEN_MEDIA_GROUPS = 500


def _get_media_group_lock(key: str) -> asyncio.Lock:
    lock = _media_group_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _media_group_locks[key] = lock
        if len(_media_group_locks) > _MAX_SEEN_MEDIA_GROUPS:
            oldest = next(iter(_media_group_locks))
            _media_group_locks.pop(oldest, None)
    return lock


def _mark_media_group_seen(key: str) -> None:
    _seen_media_groups[key] = None
    _seen_media_groups.move_to_end(key)
    while len(_seen_media_groups) > _MAX_SEEN_MEDIA_GROUPS:
        _seen_media_groups.popitem(last=False)


@router.channel_post()
async def handle_channel_post(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    bot_username: str,
) -> None:
    if not settings.auto_sign_channel_posts:
        return

    if not settings.is_monitored_channel(message.chat.id):
        return

    if message.content_type not in _SIGNABLE_CONTENT_TYPES:
        return

    raw_text = message.text or message.caption or ""
    preview = truncate_text(raw_text, 160) if raw_text else None

    # Handle media groups (albums) separately because Telegram rejects inline buttons on albums
    if message.media_group_id:
        mg_key = f"{message.chat.id}:{message.media_group_id}"
        lock = _get_media_group_lock(mg_key)
        async with lock:
            if mg_key in _seen_media_groups or await db.is_media_group_processed(
                message.chat.id, message.media_group_id
            ):
                return

            await db.save_channel_post(
                channel_id=message.chat.id,
                message_id=message.message_id,
                channel_username=message.chat.username,
                channel_title=message.chat.title,
                preview_text=preview,
                media_group_id=message.media_group_id,
            )
            _mark_media_group_seen(mg_key)

            if not settings.album_caption_fallback:
                return

            deep_link = build_bot_deep_link(bot_username, message.chat.id, message.message_id)
            plain_caption = message.caption or ""
            existing_html = message.html_text if plain_caption else ""
            if f"t.me/{bot_username.lower()}" in existing_html.lower():
                return

            footer_plain_len = len(settings.channel_button_text) + (2 if plain_caption else 0)
            if len(plain_caption) + footer_plain_len > 1024:
                logger.warning(
                    "Skipping album caption signature on %s/%s: caption too long (%d chars).",
                    message.chat.id,
                    message.message_id,
                    len(plain_caption),
                )
                return

            link_html = f'<a href="{deep_link}">{escape_html(settings.channel_button_text)}</a>'
            new_caption = f"{existing_html}\n\n{link_html}" if plain_caption else link_html

            try:
                await bot.edit_message_caption(
                    chat_id=message.chat.id,
                    message_id=message.message_id,
                    caption=new_caption,
                    parse_mode="HTML",
                )
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.warning(
                    "Failed to edit album caption on %s/%s: %s",
                    message.chat.id,
                    message.message_id,
                    exc,
                )
        return

    # Standard single-message channel post: attach inline contact button
    await db.save_channel_post(
        channel_id=message.chat.id,
        message_id=message.message_id,
        channel_username=message.chat.username,
        channel_title=message.chat.title,
        preview_text=preview,
        media_group_id=None,
    )

    markup = build_channel_contact_keyboard(
        bot_username=bot_username,
        channel_id=message.chat.id,
        message_id=message.message_id,
        button_text=settings.channel_button_text,
        existing_markup=message.reply_markup,
    )
    if markup is None:
        return

    try:
        await bot.edit_message_reply_markup(
            chat_id=message.chat.id,
            message_id=message.message_id,
            reply_markup=markup,
        )
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning(
            "Failed to attach contact button to channel post %s/%s: %s",
            message.chat.id,
            message.message_id,
            exc,
        )
