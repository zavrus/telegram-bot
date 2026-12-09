from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.keyboards import build_main_menu_keyboard
from bot.services.ticket_service import TicketService
from bot.services.verify_service import (
    VerifyAction,
    VerifyService,
    build_price_chooser_keyboard,
    map_brand_to_price_group,
)
from bot.utils import escape_html, format_person_label

logger = logging.getLogger(__name__)

router = Router(name="verify")

_PENDING_VERIFY_MORE_PREFIX = "pending_verify_more:"


def _pending_more_key(prompt_msg_id: int) -> str:
    return f"{_PENDING_VERIFY_MORE_PREFIX}{prompt_msg_id}"


class VerifyStates(StatesGroup):
    choose_role = State()
    enter_city = State()
    upload_document = State()


def _role_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("verify.role_doctor"), callback_data="verw:role:doctor")],
            [
                InlineKeyboardButton(
                    text=t("verify.role_cosmetologist"), callback_data="verw:role:cosmetologist"
                )
            ],
            [InlineKeyboardButton(text=t("verify.role_clinic"), callback_data="verw:role:clinic")],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="verw:cancel")],
        ]
    )


def _step_nav_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t("btn.back"), callback_data="verw:back"),
                InlineKeyboardButton(text=t("btn.cancel"), callback_data="verw:cancel"),
            ]
        ]
    )


async def handle_price_or_verify_entry(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
    ticket_service: TicketService,
    *,
    brand: str | None = None,
) -> None:
    """Entry point for /price, '📋 Ціни для фахівців', and ?start=price_<post_id>."""
    if not settings.verify_enabled:
        await message.answer(t("verify.disabled"))
        return

    assert message.from_user is not None
    user_id = message.from_user.id
    existing = await db.get_ticket_by_user(user_id)
    if existing and existing.is_banned:
        return

    await ticket_service.ensure_topic(
        bot,
        message.from_user,
        intent="price",
        brand=brand,
    )
    profile = await db.get_user(user_id)

    if profile and profile.verify_status == "approved":
        await state.clear()
        await message.answer(
            t("verify.price_choose"),
            reply_markup=build_price_chooser_keyboard(),
        )
        # If user arrived specifically from a Pressensa or Korus/Vector/TBTC post, send that price immediately too
        target_group = map_brand_to_price_group(brand)
        if target_group is not None:
            await verify_service.send_price_list(bot, user_id, group=target_group)
        return

    if profile and profile.verify_status == "pending":
        await message.answer(t("verify.already_pending"))
        return

    await state.clear()
    await state.set_state(VerifyStates.choose_role)
    await state.set_data({"brand": brand})
    await message.answer(t("verify.intro"), reply_markup=_role_keyboard())


@router.callback_query(
    F.message.chat.type == ChatType.PRIVATE,
    F.data.startswith("price:get:"),
)
async def cb_get_verified_price(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
) -> None:
    """Strictly verified-only price delivery callback (korus / pressensa / both)."""
    assert callback.data is not None
    group = callback.data.split("price:get:", 1)[1]
    user_id = callback.from_user.id

    if not await verify_service.is_verified(user_id):
        await callback.answer()
        if callback.message:
            profile = await db.get_user(user_id)
            if profile and profile.verify_status == "pending":
                await callback.message.answer(t("verify.already_pending"))
            elif settings.verify_enabled:
                await state.clear()
                await state.set_state(VerifyStates.choose_role)
                await callback.message.answer(t("verify.intro"), reply_markup=_role_keyboard())
        return

    await callback.answer(t("verify.price_sent_toast"))
    await verify_service.send_price_list(bot, user_id, group=group)


@router.message(F.chat.type == ChatType.PRIVATE, Command("price"))
async def cmd_price(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
    ticket_service: TicketService,
) -> None:
    await handle_price_or_verify_entry(
        message, state, bot, settings, db, verify_service, ticket_service
    )


@router.message(
    F.chat.type == ChatType.PRIVATE,
    F.text.func(lambda text: text == t("menu.price")),
)
async def menu_price(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
    ticket_service: TicketService,
) -> None:
    await handle_price_or_verify_entry(
        message, state, bot, settings, db, verify_service, ticket_service
    )


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data == "ver:start")
async def cb_start_verify_after_order(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        if not settings.verify_enabled:
            await callback.message.answer(t("verify.disabled"))
            return
        profile = await db.get_user(callback.from_user.id)
        if profile and profile.verify_status == "approved":
            await verify_service.send_price_list(bot, callback.from_user.id)
            return
        if profile and profile.verify_status == "pending":
            await callback.message.answer(t("verify.already_pending"))
            return
        await state.clear()
        await state.set_state(VerifyStates.choose_role)
        await callback.message.answer(t("verify.intro"), reply_markup=_role_keyboard())


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data == "ver:later")
async def cb_verify_later(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)


# --- Verification wizard steps ---


@router.callback_query(
    F.message.chat.type == ChatType.PRIVATE,
    StateFilter(VerifyStates),
    F.data == "verw:cancel",
)
async def cb_verify_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    await state.clear()
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            t("verify.cancelled"),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )


@router.callback_query(
    F.message.chat.type == ChatType.PRIVATE,
    StateFilter(VerifyStates),
    F.data == "verw:back",
)
async def cb_verify_back(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    current = await state.get_state()
    if callback.message is None:
        return
    if current == VerifyStates.enter_city.state:
        await state.set_state(VerifyStates.choose_role)
        await callback.message.edit_text(t("verify.intro"), reply_markup=_role_keyboard())
    elif current == VerifyStates.upload_document.state:
        await state.set_state(VerifyStates.enter_city)
        await callback.message.edit_text(t("verify.city"), reply_markup=_step_nav_keyboard())


@router.callback_query(
    F.message.chat.type == ChatType.PRIVATE,
    VerifyStates.choose_role,
    F.data.startswith("verw:role:"),
)
async def cb_verify_role(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    assert callback.data is not None
    role = callback.data.split("verw:role:", 1)[1]
    await state.update_data(role=role)
    await state.set_state(VerifyStates.enter_city)
    if callback.message:
        await callback.message.edit_text(t("verify.city"), reply_markup=_step_nav_keyboard())


@router.message(F.chat.type == ChatType.PRIVATE, VerifyStates.enter_city)
async def msg_verify_city(message: Message, state: FSMContext) -> None:
    city = (message.text or "").strip()
    if len(city) < 2:
        await message.answer(t("verify.city_invalid"), reply_markup=_step_nav_keyboard())
        return
    await state.update_data(city=city)
    await state.set_state(VerifyStates.upload_document)
    await message.answer(t("verify.document"), reply_markup=_step_nav_keyboard())


@router.message(F.chat.type == ChatType.PRIVATE, VerifyStates.upload_document)
async def msg_verify_document(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    verify_service: VerifyService,
) -> None:
    assert message.from_user is not None
    file_id: str | None = None
    is_photo = True

    if message.photo:
        file_id = message.photo[-1].file_id
        is_photo = True
    elif message.document:
        file_id = message.document.file_id
        is_photo = False

    if not file_id:
        await message.answer(t("verify.document_invalid"), reply_markup=_step_nav_keyboard())
        return

    data = await state.get_data()
    role = str(data.get("role", "doctor"))
    city = str(data.get("city", "—"))

    await verify_service.submit_verification(
        bot,
        message.from_user,
        role=role,
        city=city,
        doc_file_id=file_id,
        doc_is_photo=is_photo,
    )
    await state.clear()
    await message.answer(
        t("verify.pending"),
        reply_markup=build_main_menu_keyboard(
            orders_enabled=settings.orders_enabled,
            verify_enabled=settings.verify_enabled,
        ),
    )


# --- Admin verification decisions (Approve / Reject / Ask More) ---


async def _annotate_verify_card(callback: CallbackQuery, suffix: str) -> None:
    msg = callback.message
    if msg is None:
        return
    try:
        if msg.caption is not None:
            await msg.edit_caption(caption=f"{msg.caption}{suffix}", reply_markup=None)
        elif msg.text is not None:
            await msg.edit_text(text=f"{msg.text}{suffix}", reply_markup=None)
    except TelegramBadRequest:
        pass


@router.callback_query(VerifyAction.filter())
async def handle_verify_admin_callback(
    callback: CallbackQuery,
    callback_data: VerifyAction,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return

    admin = callback.from_user
    admin_label = format_person_label(admin.full_name, admin.username, admin.id)
    target_user_id = callback_data.user_id

    if callback_data.action == "approve":
        await verify_service.approve(bot, target_user_id, admin)
        await _annotate_verify_card(callback, t("verify.card_status_approved", admin=admin_label))
        await callback.answer(t("verify.approved_toast"))
    elif callback_data.action == "reject":
        await verify_service.reject(bot, target_user_id, admin)
        await _annotate_verify_card(callback, t("verify.card_status_rejected", admin=admin_label))
        await callback.answer(t("verify.rejected_toast"))
    elif callback_data.action == "more":
        profile = await db.get_user(target_user_id)
        name = escape_html(profile.full_name) if profile else str(target_user_id)
        prompt = await bot.send_message(
            chat_id=settings.admin_group_id,
            message_thread_id=callback.message.message_thread_id,
            text=t("verify.ask_more_note", name=name),
            reply_markup=ForceReply(selective=True),
        )
        await db.set_setting(_pending_more_key(prompt.message_id), str(target_user_id))
        await callback.answer()


@router.message(
    F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}),
    F.reply_to_message.is_not(None),
)
async def handle_verify_more_reply(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    verify_service: VerifyService,
) -> None:
    if (
        message.chat.id != settings.admin_group_id
        or message.from_user is None
        or message.from_user.is_bot
        or not settings.is_admin_allowed(message.from_user.id)
        or message.reply_to_message is None
    ):
        raise SkipHandler()

    key = _pending_more_key(message.reply_to_message.message_id)
    target_uid_str = await db.get_setting(key)
    if not target_uid_str:
        raise SkipHandler()

    note = (message.text or "").strip()
    if not note:
        return

    await verify_service.request_more_info(bot, int(target_uid_str), note)
    await db.delete_setting(key)
    await message.reply(f"✅ {t('verify.more_sent_toast')}")


# --- Admin /setprice <brand|all> ---


@router.message(Command("setprice"))
async def cmd_setprice(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    if message.chat.id != settings.admin_group_id:
        return
    if message.from_user is None or message.from_user.is_bot:
        return
    if not settings.is_admin_allowed(message.from_user.id):
        return

    brand_arg = (command.args or "").strip()
    if not brand_arg:
        existing_prices = {p.brand.lower(): p for p in await db.list_prices()}
        status_lines = [t("verify.price_set_usage"), t("verify.price_set_status_header")]
        for key, label_key in (
            ("korus", "verify.price_label_korus"),
            ("pressensa", "verify.price_label_pressensa"),
        ):
            st = t("catalog_docs.status_loaded") if key in existing_prices else t("catalog_docs.status_missing")
            status_lines.append(f"• <code>{key}</code> — {t(label_key)} ({st})")
        await message.reply("\n".join(status_lines))
        return

    raw_key = brand_arg.split()[0].strip().lower()
    brand = "pressensa" if raw_key == "pressensa" else ("korus" if raw_key == "korus" else brand_arg.split()[0])
    default_caption = (
        t("verify.price_label_pressensa")
        if brand == "pressensa"
        else (t("verify.price_label_korus") if brand == "korus" else f"📋 Прайс {brand}")
    )
    file_id: str | None = None
    caption: str | None = None

    if message.document:
        file_id = message.document.file_id
        caption = default_caption
    elif message.reply_to_message:
        reply = message.reply_to_message
        if reply.document:
            file_id = reply.document.file_id
            caption = reply.caption or default_caption
        elif reply.text:
            caption = reply.text
    else:
        rest = brand_arg[len(brand_arg.split()[0]) :].strip()
        if rest:
            caption = rest

    if not file_id and not caption:
        await message.reply(t("verify.price_set_usage"))
        return

    await db.set_price(
        brand=brand,
        file_id=file_id,
        caption=caption,
        updated_by=message.from_user.id,
    )
    display_label = (
        t("verify.price_label_pressensa")
        if brand == "pressensa"
        else (t("verify.price_label_korus") if brand == "korus" else brand)
    )
    await message.reply(t("verify.price_set_ok", brand=escape_html(display_label)))
