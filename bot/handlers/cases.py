from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from bot.config import Settings
from bot.database import CaseSubmission, Database
from bot.i18n import t
from bot.keyboards import build_main_menu_keyboard
from bot.services.ticket_service import TicketService
from bot.services.topics_service import ServiceTopicsManager
from bot.utils import build_topic_link, escape_html, format_person_label

logger = logging.getLogger(__name__)

# High-priority menu router so /work interrupts any active FSM
menu_router = Router(name="cases_menu")
menu_router.message.filter(F.chat.type == ChatType.PRIVATE)

# Private client FSM & callbacks
router = Router(name="cases")
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

# Admin group bonus assignment callbacks & reply handler
admin_router = Router(name="cases_admin")

# Maps (admin_group_id, prompt_msg_id) -> target client user_id awaiting bonus text
_pending_bonus_prompts: dict[tuple[int, int], int] = {}

_WORK_BRANDS: tuple[str, ...] = ("Vector", "TBTC", "Pressensa", "Korus")


class CaseStates(StatesGroup):
    choose_brand = State()
    upload_photo = State()
    choose_consent = State()


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn.cancel"), callback_data="casew:cancel")]]
    )


def _brand_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text=_WORK_BRANDS[0], callback_data=f"casew:brand:{_WORK_BRANDS[0]}"),
            InlineKeyboardButton(text=_WORK_BRANDS[1], callback_data=f"casew:brand:{_WORK_BRANDS[1]}"),
        ],
        [
            InlineKeyboardButton(text=_WORK_BRANDS[2], callback_data=f"casew:brand:{_WORK_BRANDS[2]}"),
            InlineKeyboardButton(text=_WORK_BRANDS[3], callback_data=f"casew:brand:{_WORK_BRANDS[3]}"),
        ],
        [InlineKeyboardButton(text=t("cases.work_brand_other"), callback_data="casew:brand:other")],
        [InlineKeyboardButton(text=t("btn.cancel"), callback_data="casew:cancel")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _consent_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("cases.btn_consent_yes"), callback_data="casew:consent:yes")],
            [InlineKeyboardButton(text=t("cases.btn_consent_no"), callback_data="casew:consent:no")],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="casew:cancel")],
        ]
    )


def _build_case_admin_kb(user_id: int, topic_url: str | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=t("cases.btn_assign_bonus"),
                callback_data=f"caseb:ask:{user_id}",
            )
        ]
    ]
    if topic_url:
        rows.append([InlineKeyboardButton(text=t("btn.open_topic"), url=topic_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_case_media(
    bot: Bot,
    *,
    chat_id: int,
    message_thread_id: int | None,
    file_id: str,
    media_type: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None,
) -> Message:
    if media_type == "photo":
        return await bot.send_photo(
            chat_id=chat_id,
            message_thread_id=message_thread_id,
            photo=file_id,
            caption=caption[:1024],
            reply_markup=reply_markup,
        )
    if media_type == "video":
        return await bot.send_video(
            chat_id=chat_id,
            message_thread_id=message_thread_id,
            video=file_id,
            caption=caption[:1024],
            reply_markup=reply_markup,
        )
    return await bot.send_document(
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        document=file_id,
        caption=caption[:1024],
        reply_markup=reply_markup,
    )


async def publish_case_submission(
    *,
    bot: Bot,
    db: Database,
    settings: Settings,
    topics_service: ServiceTopicsManager,
    user: User,
    order_id: str | None,
    brand: str | None,
    product: str | None,
    photo_file_id: str,
    is_photo: bool = True,
    media_type: str | None = None,
    caption: str | None,
    publish_consent: bool,
) -> CaseSubmission:
    """Persist before/after case and post it to the cases/system topic with bonus & consent controls."""
    resolved_media = media_type or ("photo" if is_photo else "document")
    cases_topic_id = await topics_service.get_topic_id(bot, "cases")
    ticket = await db.get_ticket_by_user(user.id)
    topic_url = (
        build_topic_link(settings.admin_group_id, ticket.topic_id)
        if ticket and ticket.topic_id is not None
        else None
    )

    consent_badge = (
        t("cases.consent_yes_badge") if publish_consent else t("cases.consent_no_badge")
    )
    client_label = format_person_label(user.full_name, user.username, user.id)
    card_text = (
        f"{t('cases.card_title')}\n\n"
        + t(
            "cases.card_body",
            client=client_label,
            product=escape_html(product or "—"),
            brand=escape_html(brand) if brand else t("brand.unknown"),
            order_id=escape_html(order_id or "—"),
            consent=consent_badge,
        )
    )
    if caption:
        card_text += t("cases.card_caption", caption=escape_html(caption))

    kb = _build_case_admin_kb(user.id, topic_url)

    topic_msg_id: int | None = None
    if cases_topic_id is not None:
        try:
            sent = await _send_case_media(
                bot,
                chat_id=settings.admin_group_id,
                message_thread_id=cases_topic_id,
                file_id=photo_file_id,
                media_type=resolved_media,
                caption=card_text,
                reply_markup=kb,
            )
            topic_msg_id = sent.message_id
        except TelegramBadRequest as exc:
            logger.warning("Could not publish case to cases topic: %s", exc)

    # Also drop a copy inside the client's own topic (if different) for direct manager context
    if ticket and ticket.topic_id is not None and ticket.topic_id != cases_topic_id:
        try:
            await _send_case_media(
                bot,
                chat_id=settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                file_id=photo_file_id,
                media_type=resolved_media,
                caption=card_text,
                reply_markup=_build_case_admin_kb(user.id, topic_url=None),
            )
        except TelegramBadRequest as exc:
            logger.debug("Could not mirror case to client topic %s: %s", ticket.topic_id, exc)

    return await db.create_case(
        order_id=order_id,
        user_id=user.id,
        brand=brand,
        product=product,
        photo_file_id=photo_file_id,
        caption=caption,
        publish_consent=publish_consent,
        topic_msg_id=topic_msg_id,
    )


async def start_work_submission(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
    *,
    brand: str | None = None,
) -> None:
    """Entry point for voluntary before/after work submission for an admin-defined bonus/discount."""
    assert message.from_user is not None
    await state.clear()
    existing = await db.get_ticket_by_user(message.from_user.id)
    if existing and existing.is_banned:
        return

    await ticket_service.ensure_topic(bot, message.from_user, intent="work", brand=brand)

    if brand:
        await state.set_state(CaseStates.upload_photo)
        await state.set_data(
            {
                "order_id": None,
                "brand": brand,
                "product": brand,
                "is_bonus_work": True,
            }
        )
        await message.answer(t("cases.ask_photo"), reply_markup=_cancel_kb())
        return

    await state.set_state(CaseStates.choose_brand)
    await state.set_data({"order_id": None, "is_bonus_work": True})
    await message.answer(t("cases.work_intro"), reply_markup=_brand_kb())


@menu_router.message(Command("work", "bonus"))
async def cmd_share_work(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    await start_work_submission(message, state, bot, db, ticket_service)


@router.callback_query(CaseStates.choose_brand, F.data.startswith("casew:brand:"))
async def cb_work_choose_brand(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    assert callback.data is not None
    raw = callback.data.split("casew:brand:", 1)[1]
    brand = None if raw == "other" else raw
    await state.update_data(brand=brand, product=brand)
    await state.set_state(CaseStates.upload_photo)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(t("cases.ask_photo"), reply_markup=_cancel_kb())


@router.callback_query(F.data.startswith("case:start:"))
async def cb_start_case_submission(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await callback.answer()
    assert callback.data is not None
    order_id = callback.data.split("case:start:", 1)[1]
    order = await db.get_order(order_id)

    await state.clear()
    await state.set_state(CaseStates.upload_photo)
    await state.set_data(
        {
            "order_id": order.id if order else order_id,
            "brand": order.brand if order else None,
            "product": order.product if order else None,
            "is_bonus_work": False,
        }
    )
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(t("cases.ask_photo"), reply_markup=_cancel_kb())


@router.callback_query(F.data.startswith("case:decline:"))
async def cb_decline_case(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)


@router.callback_query(StateFilter(CaseStates), F.data == "casew:cancel")
async def cb_case_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    await state.clear()
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            t("cases.cancelled"),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )


@router.message(CaseStates.upload_photo)
async def msg_case_photo(message: Message, state: FSMContext) -> None:
    file_id: str | None = None
    media_type = "photo"
    if message.photo:
        file_id = message.photo[-1].file_id
        media_type = "photo"
    elif message.video:
        file_id = message.video.file_id
        media_type = "video"
    elif message.document:
        file_id = message.document.file_id
        media_type = "document"

    if not file_id:
        await message.answer(t("cases.photo_invalid"), reply_markup=_cancel_kb())
        return

    caption = (message.caption or "").strip() or None
    await state.update_data(
        photo_file_id=file_id,
        is_photo=(media_type == "photo"),
        media_type=media_type,
        caption=caption,
    )
    await state.set_state(CaseStates.choose_consent)
    await message.answer(t("cases.ask_consent"), reply_markup=_consent_kb())


@router.callback_query(CaseStates.choose_consent, F.data.startswith("casew:consent:"))
async def cb_case_consent(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    settings: Settings,
    topics_service: ServiceTopicsManager,
    ticket_service: TicketService,
) -> None:
    await callback.answer()
    assert callback.data is not None
    consent = callback.data.endswith(":yes")
    data = await state.get_data()
    photo_file_id = data.get("photo_file_id")
    if not photo_file_id:
        await state.clear()
        return

    is_bonus_work = bool(data.get("is_bonus_work"))
    if is_bonus_work:
        await ticket_service.ensure_topic(
            bot,
            callback.from_user,
            intent="work",
            brand=data.get("brand"),
        )

    await publish_case_submission(
        bot=bot,
        db=db,
        settings=settings,
        topics_service=topics_service,
        user=callback.from_user,
        order_id=data.get("order_id"),
        brand=data.get("brand"),
        product=data.get("product"),
        photo_file_id=str(photo_file_id),
        is_photo=bool(data.get("is_photo", True)),
        media_type=str(data.get("media_type") or ("photo" if data.get("is_photo", True) else "document")),
        caption=data.get("caption"),
        publish_consent=consent,
    )
    await state.clear()

    if is_bonus_work:
        reply_key = "cases.work_saved_public" if consent else "cases.work_saved_internal"
    else:
        reply_key = "cases.saved_public" if consent else "cases.saved_internal"

    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            t(reply_key),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )


# --- Admin bonus assignment for submitted work ---


@admin_router.callback_query(F.data.startswith("caseb:ask:"))
async def cb_admin_ask_bonus(
    callback: CallbackQuery,
    settings: Settings,
    db: Database,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return

    assert callback.data is not None
    try:
        target_user_id = int(callback.data.split("caseb:ask:", 1)[1])
    except ValueError:
        await callback.answer(t("admin.unknown_action"), show_alert=True)
        return

    await callback.answer()
    profile = await db.get_user(target_user_id)
    name = (
        format_person_label(profile.full_name, profile.username, profile.user_id)
        if profile
        else f"<code>{target_user_id}</code>"
    )
    prompt = await callback.message.reply(t("cases.ask_bonus_reply", name=name))
    _pending_bonus_prompts[(settings.admin_group_id, prompt.message_id)] = target_user_id


@admin_router.message(F.reply_to_message)
async def handle_bonus_reply(
    message: Message,
    bot: Bot,
    settings: Settings,
) -> None:
    if message.chat.id != settings.admin_group_id or message.reply_to_message is None:
        raise SkipHandler()
    key = (message.chat.id, message.reply_to_message.message_id)
    if key not in _pending_bonus_prompts:
        raise SkipHandler()
    if message.from_user is None or message.from_user.is_bot:
        return
    if not settings.is_admin_allowed(message.from_user.id):
        return

    bonus_text = (message.text or "").strip()
    if not bonus_text:
        return

    target_user_id = _pending_bonus_prompts.pop(key)
    try:
        await bot.send_message(
            chat_id=target_user_id,
            text=t("cases.bonus_user_notice", bonus=escape_html(bonus_text)),
        )
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning("Could not deliver bonus notice to user %s: %s", target_user_id, exc)
        await message.reply(t("cases.bonus_send_failed"))
        return

    admin_label = format_person_label(
        message.from_user.full_name,
        message.from_user.username,
        message.from_user.id,
    )
    await message.reply(
        t("cases.bonus_sent_admin", bonus=escape_html(bonus_text), admin=admin_label)
    )
