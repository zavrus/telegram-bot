from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, ForceReply, Message

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.services.order_service import OrderService, OrderStatusAction, can_transition_order
from bot.utils import escape_html, normalize_ttn

logger = logging.getLogger(__name__)

router = Router(name="order_admin")

_PENDING_TTN_PREFIX = "pending_ttn:"


def _pending_ttn_key(prompt_message_id: int) -> str:
    return f"{_PENDING_TTN_PREFIX}{prompt_message_id}"


@router.callback_query(OrderStatusAction.filter(F.action != "client_cancel"))
async def handle_order_status_callback(
    callback: CallbackQuery,
    callback_data: OrderStatusAction,
    bot: Bot,
    settings: Settings,
    db: Database,
    order_service: OrderService,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return

    action = callback_data.action
    order_id = callback_data.order_id

    if action == "ship":
        order = await db.get_order(order_id)
        if order is None:
            await callback.answer(t("order.not_found"), show_alert=True)
            return
        if not can_transition_order(order.status, "shipped"):
            await callback.answer(t("order.invalid_transition", id=order.id), show_alert=True)
            return

        prompt_msg = await bot.send_message(
            chat_id=settings.admin_group_id,
            message_thread_id=callback.message.message_thread_id,
            text=t("order.ask_ttn_for_order", id=escape_html(order.id)),
            reply_markup=ForceReply(selective=True, input_field_placeholder=t("order.ask_ttn")),
        )
        await db.set_setting(_pending_ttn_key(prompt_msg.message_id), order.id)
        await callback.answer()
        return

    target_map = {
        "confirm": "confirmed",
        "deliver": "delivered",
        "cancel": "cancelled",
    }
    target_status = target_map.get(action)
    if target_status is None:
        await callback.answer(t("admin.unknown_action"))
        return

    ok, feedback, _ = await order_service.transition_order_status(
        bot,
        order_id,
        target_status=target_status,  # type: ignore[arg-type]
        admin_id=callback.from_user.id,
    )
    await callback.answer(feedback, show_alert=not ok)


@router.message(
    F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}),
    F.reply_to_message.is_not(None),
)
async def handle_ttn_reply(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    order_service: OrderService,
) -> None:
    """Capture admin reply to a TTN prompt without letting it leak to the user as chat text."""
    if (
        message.chat.id != settings.admin_group_id
        or message.from_user is None
        or message.from_user.is_bot
        or not settings.is_admin_allowed(message.from_user.id)
        or message.reply_to_message is None
    ):
        raise SkipHandler()

    prompt_key = _pending_ttn_key(message.reply_to_message.message_id)
    order_id = await db.get_setting(prompt_key)
    if not order_id:
        raise SkipHandler()

    clean_ttn = normalize_ttn(message.text)
    if clean_ttn is None:
        await message.reply(t("order.ttn_invalid"))
        return

    ok, feedback, _ = await order_service.transition_order_status(
        bot,
        order_id,
        target_status="shipped",
        admin_id=message.from_user.id,
        ttn=clean_ttn,
    )
    if ok:
        await db.delete_setting(prompt_key)
        await message.reply(f"✅ {escape_html(feedback)} (ТТН: <code>{escape_html(clean_ttn)}</code>)")
    else:
        await message.reply(f"⚠️ {escape_html(feedback)}")
