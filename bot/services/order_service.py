from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, User

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database, Order, OrderStatus
from bot.i18n import t
from bot.services.ticket_service import TicketService
from bot.utils import (
    build_topic_link,
    build_tracking_url,
    detect_phone_country,
    escape_html,
    format_person_label,
    is_foreign_phone_for_region,
)

if TYPE_CHECKING:
    from bot.services.export_service import ExportService
    from bot.services.topics_service import ServiceTopicsManager

logger = logging.getLogger(__name__)


class OrderStatusAction(CallbackData, prefix="ord"):
    action: str  # confirm, ship, deliver, cancel, client_cancel
    order_id: str


_ORDER_STATUS_KEYS: dict[str, str] = {
    "new": "order.status_new",
    "confirmed": "order.status_confirmed",
    "shipped": "order.status_shipped",
    "delivered": "order.status_delivered",
    "cancelled": "order.status_cancelled",
}

_PAYMENT_KEYS: dict[str, str] = {
    "cod": "order.pay_cod",
    "invoice": "order.pay_invoice",
}

VALID_ORDER_TRANSITIONS: dict[str, set[str]] = {
    "new": {"confirmed", "cancelled"},
    "confirmed": {"shipped", "cancelled"},
    "shipped": {"delivered"},
    "delivered": set(),
    "cancelled": set(),
}


def format_order_status(status: str) -> str:
    key = _ORDER_STATUS_KEYS.get(status)
    return t(key) if key else status


def format_payment_label(payment: str) -> str:
    key = _PAYMENT_KEYS.get(payment)
    return t(key) if key else escape_html(payment)


def can_transition_order(current_status: str, target_status: str) -> bool:
    return target_status in VALID_ORDER_TRANSITIONS.get(current_status, set())


def can_client_cancel(status: str) -> bool:
    """Client may cancel only before shipment (new or confirmed)."""
    return status in {"new", "confirmed"}


def render_order_card(
    order: Order,
    *,
    client_label: str | None = None,
    region: str = "ua",
) -> str:
    text = t(
        "order.card",
        id=escape_html(order.id),
        product=escape_html(order.product),
        qty=order.qty,
        recipient=escape_html(order.recipient),
        phone=escape_html(order.phone),
        delivery=escape_html(order.delivery),
        payment=format_payment_label(order.payment),
        status=format_order_status(order.status),
    )
    if is_foreign_phone_for_region(order.phone, region=region):
        iso, flag = detect_phone_country(order.phone)
        text += t("order.card_foreign_phone", country=escape_html(f"{flag} {iso}"))
    if client_label:
        text += t("order.card_client", client=client_label)
    if order.comment:
        text += t("order.card_comment", comment=escape_html(order.comment))
    if order.ttn:
        text += t("order.card_ttn", ttn=escape_html(order.ttn))
    return text


def build_order_admin_keyboard(
    order: Order,
    *,
    topic_url: str | None = None,
) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if order.status == "new":
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("order.btn_status_confirm"),
                    callback_data=OrderStatusAction(action="confirm", order_id=order.id).pack(),
                ),
                InlineKeyboardButton(
                    text=t("order.btn_status_cancel"),
                    callback_data=OrderStatusAction(action="cancel", order_id=order.id).pack(),
                ),
            ]
        )
    elif order.status == "confirmed":
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("order.btn_status_ship"),
                    callback_data=OrderStatusAction(action="ship", order_id=order.id).pack(),
                ),
                InlineKeyboardButton(
                    text=t("order.btn_status_cancel"),
                    callback_data=OrderStatusAction(action="cancel", order_id=order.id).pack(),
                ),
            ]
        )
    elif order.status == "shipped":
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("order.btn_status_deliver"),
                    callback_data=OrderStatusAction(action="deliver", order_id=order.id).pack(),
                )
            ]
        )

    if topic_url:
        rows.append([InlineKeyboardButton(text=t("btn.open_topic"), url=topic_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def format_order_summary(
    data: dict[str, Any],
    *,
    is_verified: bool,
    catalog: Catalog,
) -> str:
    product_name = str(data.get("product_name", "—"))
    qty = int(data.get("qty", 1))
    recipient = str(data.get("recipient", "—"))
    phone = str(data.get("phone", "—"))
    delivery = str(data.get("delivery", "—"))
    payment = format_payment_label(str(data.get("payment", "cod")))
    comment = data.get("comment")

    text = t(
        "order.summary",
        product=escape_html(product_name),
        qty=qty,
        recipient=escape_html(recipient),
        phone=escape_html(phone),
        delivery=escape_html(delivery),
        payment=payment,
    )
    if comment:
        text += t("order.summary_comment", comment=escape_html(str(comment)))

    product_code = data.get("product_code")
    prod = catalog.get_product(str(product_code)) if product_code else None
    formatted_total = prod.format_total(qty) if prod else None
    if is_verified and formatted_total is not None:
        text += t("order.summary_price_verified", total=formatted_total)
    elif not is_verified:
        text += t("order.summary_price_unverified")

    return text


class OrderService:
    """Manages order creation, card sync across client & Orders topics, and status updates."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        ticket_service: TicketService,
        topics_service: ServiceTopicsManager | None = None,
        export_service: ExportService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.ticket_service = ticket_service
        self.topics_service = topics_service
        self.export_service = export_service

    async def create_and_publish_order(
        self,
        bot: Bot,
        user: User,
        data: dict[str, Any],
    ) -> Order:
        post_id = data.get("post_id")
        channel_id = data.get("channel_id")
        brand = data.get("brand")
        source = data.get("source")

        await self.db.ensure_user(
            user_id=user.id,
            full_name=user.full_name,
            username=user.username,
            source=source,
        )
        await self.db.save_user_order_defaults(
            user.id,
            phone=str(data["phone"]),
            last_recipient=str(data["recipient"]),
            last_delivery=str(data["delivery"]),
        )

        order = await self.db.create_order(
            user_id=user.id,
            post_id=int(post_id) if post_id is not None else None,
            brand=str(brand) if brand else None,
            product=str(data["product_name"]),
            qty=int(data["qty"]),
            recipient=str(data["recipient"]),
            phone=str(data["phone"]),
            delivery=str(data["delivery"]),
            payment=str(data["payment"]),
            comment=str(data["comment"]) if data.get("comment") else None,
        )

        ticket, _, _ = await self.ticket_service.ensure_topic(
            bot,
            user,
            source_channel_id=int(channel_id) if channel_id is not None else None,
            source_post_id=int(post_id) if post_id is not None else None,
            intent="order",
            brand=str(brand) if brand else None,
            source=str(source) if source else None,
        )

        client_label = format_person_label(user.full_name, user.username, user.id)
        card_msg_ids: dict[str, int] = {}

        if ticket.topic_id is not None:
            card_msg = await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                text=render_order_card(order, region=self.settings.region),
                reply_markup=build_order_admin_keyboard(order),
            )
            card_msg_ids[str(ticket.topic_id)] = card_msg.message_id

            if self.topics_service is not None:
                topic_url = build_topic_link(self.settings.admin_group_id, ticket.topic_id)
                orders_topic_id = await self.topics_service.get_topic_id(bot, "orders")
                if orders_topic_id is not None:
                    try:
                        summary_msg = await bot.send_message(
                            chat_id=self.settings.admin_group_id,
                            message_thread_id=orders_topic_id,
                            text=render_order_card(
                                order,
                                client_label=client_label,
                                region=self.settings.region,
                            ),
                            reply_markup=build_order_admin_keyboard(order, topic_url=topic_url),
                        )
                        card_msg_ids[str(orders_topic_id)] = summary_msg.message_id
                    except TelegramBadRequest as exc:
                        logger.warning("Failed to post order %s to Orders topic: %s", order.id, exc)

                await self.topics_service.notify_new_order(
                    bot,
                    order=order,
                    client_topic_id=ticket.topic_id,
                )

        if card_msg_ids:
            await self.db.set_order_card_msg_ids(order.id, card_msg_ids)
            order.card_msg_ids = card_msg_ids

        if self.export_service is not None:
            await self.export_service.export_order_event(order, event="order.created", bot=bot)

        return order

    async def sync_order_cards(self, bot: Bot, order: Order) -> None:
        if not order.card_msg_ids:
            return
        ticket = await self.db.get_ticket_by_user(order.user_id)
        client_topic_id = ticket.topic_id if ticket else None
        client_label = (
            format_person_label(ticket.user_full_name, ticket.user_username, ticket.user_id)
            if ticket
            else None
        )
        topic_url = (
            build_topic_link(self.settings.admin_group_id, client_topic_id)
            if client_topic_id is not None
            else None
        )

        for thread_str, msg_id in order.card_msg_ids.items():
            is_client_topic = client_topic_id is not None and str(client_topic_id) == thread_str
            text = render_order_card(
                order,
                client_label=None if is_client_topic else client_label,
                region=self.settings.region,
            )
            markup = build_order_admin_keyboard(
                order, topic_url=None if is_client_topic else topic_url
            )
            try:
                await bot.edit_message_text(
                    chat_id=self.settings.admin_group_id,
                    message_id=msg_id,
                    text=text,
                    reply_markup=markup,
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    logger.debug("Could not sync order card %s (msg %s): %s", order.id, msg_id, exc)

    async def transition_order_status(
        self,
        bot: Bot,
        order_id: str,
        *,
        target_status: OrderStatus,
        admin_id: int | None = None,
        ttn: str | None = None,
        by_client: bool = False,
    ) -> tuple[bool, str, Order | None]:
        order = await self.db.get_order(order_id)
        if order is None:
            return False, t("order.not_found"), None

        if by_client:
            if not can_client_cancel(order.status):
                return False, t("order.cannot_cancel_shipped", id=order.id), order
        else:
            if not can_transition_order(order.status, target_status):
                return False, t("order.invalid_transition", id=order.id), order

        if target_status == "shipped" and not ttn:
            return False, t("order.ttn_invalid"), order

        updated = await self.db.update_order_status(
            order.id,
            status=target_status,
            admin_id=admin_id,
            ttn=ttn,
        )
        assert updated is not None
        await self.sync_order_cards(bot, updated)

        # Notify client
        try:
            if target_status == "confirmed":
                await bot.send_message(
                    chat_id=updated.user_id,
                    text=t("order.confirmed", id=escape_html(updated.id)),
                )
            elif target_status == "shipped" and updated.ttn:
                track_url = build_tracking_url(updated.ttn, region=self.settings.region)
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=t("order.shipped_tracking"),
                                url=track_url,
                            )
                        ]
                    ]
                )
                await bot.send_message(
                    chat_id=updated.user_id,
                    text=t(
                        "order.shipped",
                        id=escape_html(updated.id),
                        ttn=escape_html(updated.ttn),
                    ),
                    reply_markup=kb,
                )
            elif target_status == "delivered":
                await bot.send_message(
                    chat_id=updated.user_id,
                    text=(
                        f"{t('order.delivered', id=escape_html(updated.id))}\n\n"
                        f"{t('order.delivered_feedback')}"
                    ),
                )
            elif target_status == "cancelled":
                await bot.send_message(
                    chat_id=updated.user_id,
                    text=t("order.cancelled", id=escape_html(updated.id)),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not notify user %s for order %s: %s", updated.user_id, updated.id, exc)

        if by_client:
            ticket = await self.db.get_ticket_by_user(updated.user_id)
            if ticket and ticket.topic_id is not None:
                try:
                    await bot.send_message(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                        text=t("order.client_cancelled_notice", id=escape_html(updated.id)),
                    )
                except TelegramBadRequest:
                    pass

        if self.export_service is not None:
            await self.export_service.export_order_event(
                updated, event="order.status_changed", bot=bot
            )

        return True, t("order.status_updated_toast", id=updated.id), updated
