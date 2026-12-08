from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ContentType, Message

from bot.catalog import BrandRegistry
from bot.config import Settings
from bot.database import Database
from bot.keyboards import build_channel_intent_keyboard
from bot.services.reserve_service import ReserveCopyService
from bot.utils import build_album_footer_html, detect_post_button_mode, truncate_text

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


async def _apply_album_caption_links(
    *,
    bot: Bot,
    message: Message,
    bot_username: str,
    settings: Settings,
    mode: str,
    include_order: bool,
    include_ask: bool,
    include_price: bool,
) -> None:
    if mode == "none" or not settings.album_caption_fallback:
        return

    footer = build_album_footer_html(
        bot_username=bot_username,
        post_id=message.message_id,
        mode=mode,  # type: ignore[arg-type]
        include_order=include_order,
        include_ask=include_ask,
        include_price=include_price,
    )
    if footer is None:
        return

    footer_html, footer_plain_len = footer
    plain_caption = message.caption or ""
    existing_html = message.html_text if plain_caption else ""
    if f"t.me/{bot_username.lower()}" in existing_html.lower():
        return

    extra_len = footer_plain_len + (2 if plain_caption else 0)
    if len(plain_caption) + extra_len > 1024:
        logger.warning(
            "Skipping album caption links on %s/%s: caption too long (%d chars).",
            message.chat.id,
            message.message_id,
            len(plain_caption),
        )
        return

    new_caption = f"{existing_html}\n\n{footer_html}" if plain_caption else footer_html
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


@router.channel_post()
async def handle_channel_post(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    bot_username: str,
    brand_registry: BrandRegistry,
    reserve_service: ReserveCopyService | None = None,
) -> None:
    if not settings.is_monitored_channel(message.chat.id):
        return

    if message.content_type not in _SIGNABLE_CONTENT_TYPES:
        return

    raw_text = message.text or message.caption or ""
    preview = truncate_text(raw_text, 160) if raw_text else None
    mode = detect_post_button_mode(raw_text)
    brand = brand_registry.detect_brand(raw_text)
    include_order = settings.post_btn_order and settings.orders_enabled
    include_ask = settings.post_btn_ask
    include_price = settings.post_btn_price and settings.verify_enabled

    if message.media_group_id:
        mg_key = f"{message.chat.id}:{message.media_group_id}"
        lock = _get_media_group_lock(mg_key)
        is_first_item = False
        async with lock:
            already_seen = mg_key in _seen_media_groups or await db.is_media_group_processed(
                message.chat.id, message.media_group_id
            )
            if not already_seen:
                is_first_item = True
                await db.save_channel_post(
                    channel_id=message.chat.id,
                    message_id=message.message_id,
                    channel_username=message.chat.username,
                    channel_title=message.chat.title,
                    preview_text=preview,
                    media_group_id=message.media_group_id,
                    has_buttons=(settings.auto_sign_channel_posts and mode != "none"),
                    brand=brand,
                )
                _mark_media_group_seen(mg_key)

        async def _sign_album() -> None:
            if settings.auto_sign_channel_posts:
                await _apply_album_caption_links(
                    bot=bot,
                    message=message,
                    bot_username=bot_username,
                    settings=settings,
                    mode=mode,
                    include_order=include_order,
                    include_ask=include_ask,
                    include_price=include_price,
                )

        # If Reserve copy is enabled, collect ALL album items first, copy cleanly via copy_messages,
        # and THEN append clickable links to the primary post's caption.
        if reserve_service is not None and reserve_service.is_enabled_for(message.chat.id):
            await reserve_service.enqueue_album_item(
                bot,
                source_channel_id=message.chat.id,
                media_group_id=message.media_group_id,
                message_id=message.message_id,
                on_after_copy=_sign_album if is_first_item else None,
            )
            return

        if is_first_item:
            await _sign_album()
        return

    # Single-message channel post:
    # 1. Duplicate to Reserve channel FIRST (clean copy, strictly without buttons!)
    if reserve_service is not None and reserve_service.is_enabled_for(message.chat.id):
        await reserve_service.copy_single_post(
            bot,
            source_channel_id=message.chat.id,
            message_id=message.message_id,
        )

    # 2. Save post metadata
    await db.save_channel_post(
        channel_id=message.chat.id,
        message_id=message.message_id,
        channel_username=message.chat.username,
        channel_title=message.chat.title,
        preview_text=preview,
        media_group_id=None,
        has_buttons=(settings.auto_sign_channel_posts and mode != "none"),
        brand=brand,
    )

    if not settings.auto_sign_channel_posts or mode == "none":
        return

    # 3. Attach intent buttons to the primary channel post
    markup = build_channel_intent_keyboard(
        bot_username=bot_username,
        post_id=message.message_id,
        mode=mode,
        include_order=include_order,
        include_ask=include_ask,
        include_price=include_price,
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
            "Failed to attach intent buttons to channel post %s/%s: %s",
            message.chat.id,
            message.message_id,
            exc,
        )
