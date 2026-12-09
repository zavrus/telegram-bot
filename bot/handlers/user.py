from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ContentType, Message

from bot.catalog import BrandRegistry, Catalog
from bot.config import Settings
from bot.database import Database
from bot.handlers.cases import start_work_submission
from bot.handlers.catalog_docs import show_catalogs_menu, show_protocols_menu
from bot.handlers.order import start_order_flow
from bot.handlers.verify import handle_price_or_verify_entry
from bot.i18n import t
from bot.keyboards import build_main_menu_keyboard, build_welcome_inline_keyboard
from bot.services.schedule_service import ScheduleService
from bot.services.ticket_service import TicketService
from bot.services.verify_service import VerifyService
from bot.utils import (
    build_post_link,
    escape_html,
    format_intent_label,
    format_source_label,
    parse_start_payload,
    truncate_text,
)

logger = logging.getLogger(__name__)

# High-priority router for /start and /help so they always work even mid-FSM dialog
entry_router = Router(name="user_entry")
entry_router.message.filter(F.chat.type == ChatType.PRIVATE)
entry_router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

# Catch-all private message relay router (registered AFTER FSM routers)
router = Router(name="user")
router.message.filter(F.chat.type == ChatType.PRIVATE)

_USER_RELAYABLE_TYPES = {
    ContentType.TEXT,
    ContentType.PHOTO,
    ContentType.VIDEO,
    ContentType.ANIMATION,
    ContentType.DOCUMENT,
    ContentType.AUDIO,
    ContentType.VOICE,
    ContentType.VIDEO_NOTE,
    ContentType.STICKER,
    ContentType.LOCATION,
    ContentType.VENUE,
    ContentType.CONTACT,
    ContentType.POLL,
}


@entry_router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
    verify_service: VerifyService,
    brand_registry: BrandRegistry,
    catalog: Catalog,
) -> None:
    assert message.from_user is not None
    user = message.from_user
    await state.clear()

    parsed = parse_start_payload(command.args)
    src_post_id = parsed.post_id
    src_channel_id = parsed.channel_id
    post = None

    if src_post_id is not None:
        if src_channel_id is not None:
            post = await db.get_channel_post(src_channel_id, src_post_id)
        else:
            post = await db.get_channel_post_by_id(
                src_post_id, preferred_channel_id=settings.primary_channel_id
            )
            if post is not None:
                src_channel_id = post.channel_id
            else:
                src_channel_id = settings.primary_channel_id

    src_brand = (post.brand if post else None) or brand_registry.detect_brand_from_source(
        parsed.source
    )
    src_label = parsed.source or (t("source.channel") if src_post_id is not None else None)

    await db.ensure_user(
        user_id=user.id,
        full_name=user.full_name,
        username=user.username,
        source=src_label,
    )

    existing = await db.get_ticket_by_user(user.id)
    if existing and existing.is_banned:
        return

    if src_post_id is not None:
        await db.record_post_inquiry(
            channel_id=src_channel_id,
            post_id=src_post_id,
            user_id=user.id,
            intent=parsed.intent,
        )

    has_actionable_entry = (
        src_post_id is not None
        or parsed.intent is not None
        or parsed.source is not None
    )

    if has_actionable_entry:
        # Immediately create (or reopen/update) client Forum Topic & notify 🔔 Нові
        ticket, created_now, _ = await ticket_service.ensure_topic(
            bot,
            user,
            source_channel_id=src_channel_id,
            source_post_id=src_post_id,
            intent=parsed.intent,
            brand=src_brand,
            source=src_label,
        )
        if not created_now and ticket.topic_id is not None:
            if src_channel_id is not None and src_post_id is not None:
                post_url = build_post_link(
                    src_channel_id,
                    src_post_id,
                    post.channel_username if post else None,
                )
                note_lines = [
                    t(
                        "admin.from_post_notice",
                        url=post_url,
                        post_id=src_post_id,
                        intent=format_intent_label(parsed.intent),
                    )
                ]
                if post and post.preview_text:
                    note_lines.append(
                        f"<i>«{escape_html(truncate_text(post.preview_text, 120))}»</i>"
                    )
                try:
                    await bot.send_message(
                        chat_id=settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                        text="\n".join(note_lines),
                        disable_web_page_preview=True,
                    )
                    await ticket_service.refresh_card_and_topic(bot, ticket)
                except TelegramBadRequest as exc:
                    logger.debug(
                        "Could not post source-post update to topic %s: %s", ticket.topic_id, exc
                    )
            elif parsed.source:
                try:
                    await bot.send_message(
                        chat_id=settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                        text=t(
                            "admin.from_source_notice",
                            source=format_source_label(parsed.source),
                            intent=format_intent_label(parsed.intent),
                        ),
                    )
                    await ticket_service.refresh_card_and_topic(bot, ticket)
                except TelegramBadRequest as exc:
                    logger.debug(
                        "Could not post source update to topic %s: %s", ticket.topic_id, exc
                    )
    else:
        await db.upsert_user_profile(
            user_id=user.id,
            user_full_name=user.full_name,
            user_username=user.username,
            source_channel_id=src_channel_id,
            source_post_id=src_post_id,
            intent=parsed.intent,
            brand=src_brand,
            source=src_label,
        )

    menu_kb = build_main_menu_keyboard(
        orders_enabled=settings.orders_enabled,
        verify_enabled=settings.verify_enabled,
    )

    if parsed.intent == "order":
        await start_order_flow(
            message,
            state,
            bot,
            settings,
            db,
            catalog,
            ticket_service,
            post_id=src_post_id,
            channel_id=src_channel_id,
            brand=src_brand,
            source=src_label,
            post_excerpt=post.preview_text if post else None,
        )
        return

    if parsed.intent == "catalog":
        await show_catalogs_menu(
            message,
            state,
            bot,
            db,
            ticket_service,
            brand=src_brand,
        )
        return

    if parsed.intent == "protocol":
        await show_protocols_menu(
            message,
            state,
            bot,
            db,
            ticket_service,
            brand=src_brand,
        )
        return

    if parsed.intent == "price":
        await handle_price_or_verify_entry(
            message,
            state,
            bot,
            settings,
            db,
            verify_service,
            ticket_service,
            brand=src_brand,
        )
        return

    if parsed.intent == "work":
        await start_work_submission(
            message,
            state,
            bot,
            db,
            ticket_service,
            brand=src_brand,
        )
        return

    if parsed.intent in ("ask", "contact"):
        await message.answer(t("ask.prompt"), reply_markup=menu_kb)
        return

    greeting = t("start.welcome_from_post") if src_post_id is not None else t("start.welcome")
    if settings.direct_enabled:
        greeting = f"{greeting}\n\n<i>{t('start.direct_hint')}</i>"

    await message.answer(
        greeting,
        reply_markup=build_welcome_inline_keyboard(
            orders_enabled=settings.orders_enabled,
            verify_enabled=settings.verify_enabled,
        ),
    )


@entry_router.callback_query(
    F.message.chat.type == ChatType.PRIVATE,
    F.data.startswith("quick:"),
)
async def cb_welcome_quick_action(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    catalog: Catalog,
    ticket_service: TicketService,
    verify_service: VerifyService,
) -> None:
    await callback.answer()
    if callback.message is None:
        return
    assert callback.data is not None
    action = callback.data.split("quick:", 1)[1]
    # Build lightweight proxy with callback.from_user for entry helper functions
    msg = callback.message.model_copy(update={"from_user": callback.from_user})

    if action == "order":
        await start_order_flow(msg, state, bot, settings, db, catalog, ticket_service)
    elif action == "catalogs":
        await show_catalogs_menu(msg, state, bot, db, ticket_service)
    elif action == "protocols":
        await show_protocols_menu(msg, state, bot, db, ticket_service)
    elif action == "price":
        await handle_price_or_verify_entry(
            msg, state, bot, settings, db, verify_service, ticket_service
        )
    elif action == "work":
        await start_work_submission(msg, state, bot, db, ticket_service)
    elif action == "ask":
        await state.clear()
        existing = await db.get_ticket_by_user(callback.from_user.id)
        if existing and existing.is_banned:
            return
        await ticket_service.ensure_topic(bot, callback.from_user, intent="ask")
        await callback.message.answer(
            t("ask.prompt"),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )


@entry_router.message(Command("direct"))
async def cmd_user_direct(
    message: Message,
    bot: Bot,
    settings: Settings,
    ticket_service: TicketService,
) -> None:
    if not settings.direct_enabled:
        await message.answer(t("direct.disabled"))
        return
    assert message.from_user is not None
    ticket = await ticket_service.notify_user_direct_request(bot, message.from_user)
    if ticket is None:
        return
    await message.answer(t("direct.user_requested"))


@entry_router.message(Command("help"))
async def cmd_user_help(message: Message, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    await message.answer(
        t("help.user"),
        reply_markup=build_main_menu_keyboard(
            orders_enabled=settings.orders_enabled,
            verify_enabled=settings.verify_enabled,
        ),
    )


@entry_router.message(F.text.func(lambda text: text == t("menu.ask")))
async def handle_menu_ask(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    assert message.from_user is not None
    await state.clear()
    existing = await db.get_ticket_by_user(message.from_user.id)
    if existing and existing.is_banned:
        return
    await ticket_service.ensure_topic(bot, message.from_user, intent="ask")
    await message.answer(t("ask.prompt"))


@router.message(F.content_type.in_(_USER_RELAYABLE_TYPES))
async def handle_user_message(
    message: Message,
    bot: Bot,
    ticket_service: TicketService,
    schedule_service: ScheduleService,
) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return

    result = await ticket_service.relay_user_message(bot, message)
    if result.is_banned:
        return

    offhours_sent = await schedule_service.maybe_send_offhours_reply(bot, message.from_user.id)
    if result.opened_now and not offhours_sent:
        await message.answer(t("ask.received"))
