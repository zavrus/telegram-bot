from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from bot.config import Settings
from bot.database import CaseSubmission, Database
from bot.i18n import t
from bot.keyboards import build_main_menu_keyboard
from bot.services.topics_service import ServiceTopicsManager
from bot.utils import build_topic_link, escape_html, format_person_label

logger = logging.getLogger(__name__)

router = Router(name="cases")
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)


class CaseStates(StatesGroup):
    upload_photo = State()
    choose_consent = State()


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn.cancel"), callback_data="casew:cancel")]]
    )


def _consent_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("cases.btn_consent_yes"), callback_data="casew:consent:yes")],
            [InlineKeyboardButton(text=t("cases.btn_consent_no"), callback_data="casew:consent:no")],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="casew:cancel")],
        ]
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
    is_photo: bool,
    caption: str | None,
    publish_consent: bool,
) -> CaseSubmission:
    """Persist before/after case and post it to the 📸 Кейси topic with mandatory consent badge."""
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

    kb = (
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=t("btn.open_topic"), url=topic_url)]]
        )
        if topic_url
        else None
    )

    topic_msg_id: int | None = None
    if cases_topic_id is not None:
        try:
            if is_photo:
                sent = await bot.send_photo(
                    chat_id=settings.admin_group_id,
                    message_thread_id=cases_topic_id,
                    photo=photo_file_id,
                    caption=card_text[:1024],
                    reply_markup=kb,
                )
            else:
                sent = await bot.send_document(
                    chat_id=settings.admin_group_id,
                    message_thread_id=cases_topic_id,
                    document=photo_file_id,
                    caption=card_text[:1024],
                    reply_markup=kb,
                )
            topic_msg_id = sent.message_id
        except TelegramBadRequest as exc:
            logger.warning("Could not publish case to 📸 Кейси topic: %s", exc)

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
    is_photo = True
    if message.photo:
        file_id = message.photo[-1].file_id
        is_photo = True
    elif message.document:
        file_id = message.document.file_id
        is_photo = False

    if not file_id:
        await message.answer(t("cases.photo_invalid"), reply_markup=_cancel_kb())
        return

    caption = (message.caption or "").strip() or None
    await state.update_data(
        photo_file_id=file_id,
        is_photo=is_photo,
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
) -> None:
    await callback.answer()
    assert callback.data is not None
    consent = callback.data.endswith(":yes")
    data = await state.get_data()
    photo_file_id = data.get("photo_file_id")
    if not photo_file_id:
        await state.clear()
        return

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
        caption=data.get("caption"),
        publish_consent=consent,
    )
    await state.clear()

    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            t("cases.saved_public") if consent else t("cases.saved_internal"),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )
