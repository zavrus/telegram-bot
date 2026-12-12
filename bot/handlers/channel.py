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
from bot.utils import build_album_footer_html, detect_post_button_mode, escape_html, truncate_text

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
    chat_id: int,
    message_id: int,
    plain_caption: str,
    existing_html: str,
    bot_username: str,
    settings: Settings,
    mode: str,
    include_order: bool,
    include_ask: bool,
    include_price: bool,
) -> bool:
    if mode == "none" or not settings.album_caption_fallback:
        return False

    footer = build_album_footer_html(
        bot_username=bot_username,
        post_id=message_id,
        mode=mode,  # type: ignore[arg-type]
        include_order=include_order,
        include_ask=include_ask,
        include_price=include_price,
    )
    if footer is None:
        return False

    footer_html, footer_plain_len = footer
    if f"t.me/{bot_username.lower()}" in existing_html.lower():
        return False

    extra_len = footer_plain_len + (2 if plain_caption else 0)
    if len(plain_caption) + extra_len > 1024:
        logger.warning(
            "Skipping album caption links on %s/%s: caption too long (%d chars).",
            chat_id,
            message_id,
            len(plain_caption),
        )
        return False

    new_caption = f"{existing_html}\n\n{footer_html}" if plain_caption else footer_html
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=new_caption,
            parse_mode="HTML",
        )
        return True
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning(
            "Failed to edit album caption on %s/%s: %s",
            chat_id,
            message_id,
            exc,
        )
        return False


async def sign_external_channel_post(
    *,
    bot: Bot,
    settings: Settings,
    db: Database,
    bot_username: str,
    brand_registry: BrandRegistry,
    channel_id: int,
    message_id: int,
    text: str = "",
    text_is_html: bool = False,
    channel_username: str | None = None,
    channel_title: str | None = None,
    media_group_id: str | None = None,
    album_message_ids: list[int] | None = None,
    reserve_service: ReserveCopyService | None = None,
) -> dict[str, object]:
    """
    Process a channel post published externally (e.g. via n8n Telegram node):
    detects brand & hashtag mode, duplicates to Reserve (if enabled), persists post in DB,
    and attaches intent buttons (or clickable album caption links).
    """
    if not settings.is_monitored_channel(channel_id):
        return {
            "ok": False,
            "error": "channel_not_monitored",
            "channel_id": channel_id,
            "message_id": message_id,
        }

    raw_text = (text or "").strip()
    preview = truncate_text(raw_text, 160) if raw_text else None
    mode = detect_post_button_mode(raw_text)
    brand = brand_registry.detect_brand(raw_text)
    include_order = settings.post_btn_order and settings.orders_enabled
    include_ask = settings.post_btn_ask
    include_price = settings.post_btn_price and settings.verify_enabled

    is_album = bool(media_group_id) or bool(album_message_ids and len(album_message_ids) > 1)
    reserve_copied = False
    buttons_applied = False

    if is_album:
        ids_to_copy = sorted(set(album_message_ids or [message_id]))
        primary_id = ids_to_copy[0]

        if reserve_service is not None and reserve_service.is_enabled_for(channel_id):
            if len(ids_to_copy) > 1:
                try:
                    await bot.copy_messages(
                        chat_id=settings.reserve_channel_id,  # type: ignore[arg-type]
                        from_chat_id=channel_id,
                        message_ids=ids_to_copy,
                    )
                    reserve_copied = True
                except (TelegramBadRequest, TelegramForbiddenError) as exc:
                    logger.warning("Failed to copy external album %s to Reserve: %s", ids_to_copy, exc)
            else:
                reserve_copied = await reserve_service.copy_single_post(
                    bot, source_channel_id=channel_id, message_id=primary_id
                )

        await db.save_channel_post(
            channel_id=channel_id,
            message_id=primary_id,
            channel_username=channel_username,
            channel_title=channel_title,
            preview_text=preview,
            media_group_id=media_group_id or f"ext_{primary_id}",
            has_buttons=(settings.auto_sign_channel_posts and mode != "none"),
            brand=brand,
        )

        if settings.auto_sign_channel_posts and mode != "none":
            existing_html = raw_text if text_is_html else escape_html(raw_text)
            buttons_applied = await _apply_album_caption_links(
                bot=bot,
                chat_id=channel_id,
                message_id=primary_id,
                plain_caption=raw_text,
                existing_html=existing_html,
                bot_username=bot_username,
                settings=settings,
                mode=mode,
                include_order=include_order,
                include_ask=include_ask,
                include_price=include_price,
            )

        return {
            "ok": True,
            "channel_id": channel_id,
            "message_id": primary_id,
            "is_album": True,
            "brand": brand,
            "mode": mode,
            "buttons_applied": buttons_applied,
            "reserve_copied": reserve_copied,
        }

    # Single-message external post
    if reserve_service is not None and reserve_service.is_enabled_for(channel_id):
        reserve_copied = await reserve_service.copy_single_post(
            bot,
            source_channel_id=channel_id,
            message_id=message_id,
        )

    await db.save_channel_post(
        channel_id=channel_id,
        message_id=message_id,
        channel_username=channel_username,
        channel_title=channel_title,
        preview_text=preview,
        media_group_id=None,
        has_buttons=(settings.auto_sign_channel_posts and mode != "none"),
        brand=brand,
    )

    if settings.auto_sign_channel_posts and mode != "none":
        markup = build_channel_intent_keyboard(
            bot_username=bot_username,
            post_id=message_id,
            mode=mode,
            include_order=include_order,
            include_ask=include_ask,
            include_price=include_price,
        )
        if markup is not None:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=channel_id,
                    message_id=message_id,
                    reply_markup=markup,
                )
                buttons_applied = True
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.warning(
                    "Failed to attach intent buttons to external post %s/%s: %s",
                    channel_id,
                    message_id,
                    exc,
                )

    return {
        "ok": True,
        "channel_id": channel_id,
        "message_id": message_id,
        "is_album": False,
        "brand": brand,
        "mode": mode,
        "buttons_applied": buttons_applied,
        "reserve_copied": reserve_copied,
    }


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
                plain_cap = message.caption or ""
                existing_html = message.html_text if plain_cap else ""
                await _apply_album_caption_links(
                    bot=bot,
                    chat_id=message.chat.id,
                    message_id=message.message_id,
                    plain_caption=plain_cap,
                    existing_html=existing_html,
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
