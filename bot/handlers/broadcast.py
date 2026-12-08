from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.services.broadcast_service import BroadcastService, build_broadcast_optout_keyboard
from bot.utils import escape_html

logger = logging.getLogger(__name__)

router = Router(name="broadcast")


class BroadcastStates(StatesGroup):
    choose_segment = State()
    choose_brand = State()
    enter_city = State()
    enter_content = State()
    confirm = State()


def _segment_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("broadcast.seg_all"), callback_data="bcw:seg:all")],
            [
                InlineKeyboardButton(
                    text=t("broadcast.seg_verified"), callback_data="bcw:seg:verified"
                )
            ],
            [
                InlineKeyboardButton(text=t("broadcast.seg_brand"), callback_data="bcw:seg:brand"),
                InlineKeyboardButton(text=t("broadcast.seg_city"), callback_data="bcw:seg:city"),
            ],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="bcw:cancel")],
        ]
    )


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn.cancel"), callback_data="bcw:cancel")]]
    )


def _is_admin_group_msg(message: Message, settings: Settings) -> bool:
    return (
        message.chat.id == settings.admin_group_id
        and message.from_user is not None
        and not message.from_user.is_bot
        and settings.is_admin_allowed(message.from_user.id)
    )


@router.message(Command("broadcast"))
async def cmd_broadcast(
    message: Message,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not _is_admin_group_msg(message, settings):
        return
    if not settings.broadcast_enabled:
        await message.reply(t("broadcast.disabled"))
        return

    await state.clear()
    await state.set_state(BroadcastStates.choose_segment)
    await message.reply(t("broadcast.choose_segment"), reply_markup=_segment_keyboard())


@router.callback_query(StateFilter(BroadcastStates), F.data == "bcw:cancel")
async def cb_broadcast_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        return
    await state.clear()
    await callback.answer()
    await callback.message.edit_text(t("broadcast.cancelled"), reply_markup=None)


async def _proceed_to_content(
    target: Message,
    state: FSMContext,
    db: Database,
    *,
    segment_label: str,
    brand: str | None = None,
    city: str | None = None,
    verified_only: bool = False,
    edit: bool = False,
) -> None:
    recipients = await db.query_broadcast_recipients(
        brand=brand, city=city, verified_only=verified_only
    )
    if not recipients:
        await state.clear()
        msg = t("broadcast.no_recipients", segment=escape_html(segment_label))
        if edit:
            await target.edit_text(msg, reply_markup=None)
        else:
            await target.reply(msg)
        return

    await state.update_data(
        segment_label=segment_label,
        brand=brand,
        city=city,
        verified_only=verified_only,
        recipient_count=len(recipients),
    )
    await state.set_state(BroadcastStates.enter_content)
    text = t("broadcast.ask_content", segment=escape_html(segment_label), count=len(recipients))
    if edit:
        await target.edit_text(text, reply_markup=_cancel_kb())
    else:
        await target.reply(text, reply_markup=_cancel_kb())


@router.callback_query(BroadcastStates.choose_segment, F.data.startswith("bcw:seg:"))
async def cb_broadcast_segment(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
    db: Database,
    catalog: Catalog,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return
    await callback.answer()
    assert callback.data is not None
    seg = callback.data.split("bcw:seg:", 1)[1]

    if seg == "all":
        await _proceed_to_content(
            callback.message, state, db, segment_label=t("broadcast.seg_all"), edit=True
        )
    elif seg == "verified":
        await _proceed_to_content(
            callback.message,
            state,
            db,
            segment_label=t("broadcast.seg_verified"),
            verified_only=True,
            edit=True,
        )
    elif seg == "brand":
        await state.set_state(BroadcastStates.choose_brand)
        rows = [
            [InlineKeyboardButton(text=b, callback_data=f"bcw:brand:{b}")]
            for b in catalog.list_brands()
        ]
        rows.append([InlineKeyboardButton(text=t("btn.cancel"), callback_data="bcw:cancel")])
        await callback.message.edit_text(
            t("broadcast.choose_brand"), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )
    elif seg == "city":
        await state.set_state(BroadcastStates.enter_city)
        await callback.message.edit_text(t("broadcast.enter_city"), reply_markup=_cancel_kb())


@router.callback_query(BroadcastStates.choose_brand, F.data.startswith("bcw:brand:"))
async def cb_broadcast_brand(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
    db: Database,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        return
    await callback.answer()
    assert callback.data is not None
    brand = callback.data.split("bcw:brand:", 1)[1]
    await _proceed_to_content(
        callback.message,
        state,
        db,
        segment_label=f"{t('broadcast.seg_brand')}: {brand}",
        brand=brand,
        edit=True,
    )


@router.message(BroadcastStates.enter_city)
async def msg_broadcast_city(
    message: Message,
    state: FSMContext,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_admin_group_msg(message, settings):
        return
    city = (message.text or "").strip()
    if len(city) < 2:
        await message.reply(t("broadcast.enter_city"), reply_markup=_cancel_kb())
        return
    await _proceed_to_content(
        message,
        state,
        db,
        segment_label=f"{t('broadcast.seg_city')}: {city}",
        city=city,
        edit=False,
    )


@router.message(BroadcastStates.enter_content)
async def msg_broadcast_content(
    message: Message,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not _is_admin_group_msg(message, settings):
        return

    photo_file_id: str | None = None
    content_html: str | None = None
    if message.photo:
        photo_file_id = message.photo[-1].file_id
        content_html = message.html_text if message.caption else None
    elif message.text:
        content_html = message.html_text

    if not photo_file_id and not content_html:
        await message.reply(t("broadcast.content_invalid"), reply_markup=_cancel_kb())
        return

    await state.update_data(photo_file_id=photo_file_id, content_html=content_html)
    await state.set_state(BroadcastStates.confirm)
    data = await state.get_data()

    # Show exact preview to admin
    optout_kb = build_broadcast_optout_keyboard()
    if photo_file_id:
        await message.answer_photo(photo=photo_file_id, caption=content_html, reply_markup=optout_kb)
    else:
        await message.answer(content_html or "", reply_markup=optout_kb)

    confirm_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("broadcast.btn_launch"), callback_data="bcw:launch")],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="bcw:cancel")],
        ]
    )
    await message.answer(
        t(
            "broadcast.preview_header",
            segment=escape_html(str(data.get("segment_label", "—"))),
            count=int(data.get("recipient_count", 0)),
        ),
        reply_markup=confirm_kb,
    )


@router.callback_query(BroadcastStates.confirm, F.data == "bcw:launch")
async def cb_broadcast_launch(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    broadcast_service: BroadcastService,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return

    data = await state.get_data()
    await state.clear()
    await callback.answer()

    recipients = await db.query_broadcast_recipients(
        brand=data.get("brand"),
        city=data.get("city"),
        verified_only=bool(data.get("verified_only", False)),
    )
    segment_label = str(data.get("segment_label", "—"))
    await callback.message.edit_text(
        t("broadcast.started", count=len(recipients)), reply_markup=None
    )

    report = await broadcast_service.send_broadcast(
        bot,
        recipients,
        text=data.get("content_html"),
        photo_file_id=data.get("photo_file_id"),
    )
    await callback.message.answer(
        t(
            "broadcast.report",
            segment=escape_html(segment_label),
            total=report.total,
            sent=report.sent,
            blocked=report.blocked,
            failed=report.failed,
        )
    )


# --- User opt-out / opt-in callbacks ---


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data == "bc:optout")
async def cb_user_optout(callback: CallbackQuery, db: Database) -> None:
    await db.set_broadcast_opt_out(callback.from_user.id, True)
    await callback.answer(t("broadcast.unsubscribed"), show_alert=True)
    if callback.message:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("broadcast.btn_optin"), callback_data="bc:optin")]
            ]
        )
        await callback.message.edit_reply_markup(reply_markup=kb)


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data == "bc:optin")
async def cb_user_optin(callback: CallbackQuery, db: Database) -> None:
    await db.set_broadcast_opt_out(callback.from_user.id, False)
    await callback.answer(t("broadcast.resubscribed"), show_alert=True)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=build_broadcast_optout_keyboard())
