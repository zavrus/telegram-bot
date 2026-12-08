from __future__ import annotations

import csv
import io
import logging
from typing import TYPE_CHECKING, Any

import aiohttp
from aiogram import Bot

from bot.config import Settings
from bot.database import Order

if TYPE_CHECKING:
    from bot.services.topics_service import ServiceTopicsManager

logger = logging.getLogger(__name__)


def format_export_payload(
    order: Order,
    *,
    event: str,
    fmt: str = "generic",
) -> dict[str, Any]:
    """Build webhook JSON payload for generic / keycrm / sheets targets."""
    mode = fmt.strip().lower()

    if mode == "keycrm":
        return {
            "event": event,
            "source_uuid": order.id,
            "status": order.status,
            "buyer": {
                "full_name": order.recipient,
                "phone": order.phone,
            },
            "shipping": {
                "delivery_address": order.delivery,
                "tracking_code": order.ttn or "",
            },
            "products": [
                {
                    "name": order.product,
                    "brand": order.brand or "",
                    "quantity": order.qty,
                }
            ],
            "payment_method": order.payment,
            "manager_comment": order.comment or "",
            "created_at": order.created_at,
        }

    if mode == "sheets":
        return {
            "event": event,
            "id": order.id,
            "created_at": order.created_at,
            "updated_at": order.updated_at,
            "status": order.status,
            "brand": order.brand or "",
            "product": order.product,
            "qty": order.qty,
            "recipient": order.recipient,
            "phone": order.phone,
            "delivery": order.delivery,
            "payment": order.payment,
            "ttn": order.ttn or "",
            "comment": order.comment or "",
            "user_id": order.user_id,
            "post_id": order.post_id or "",
        }

    return {
        "event": event,
        "order": {
            "id": order.id,
            "user_id": order.user_id,
            "post_id": order.post_id,
            "brand": order.brand,
            "product": order.product,
            "qty": order.qty,
            "recipient": order.recipient,
            "phone": order.phone,
            "delivery": order.delivery,
            "payment": order.payment,
            "comment": order.comment,
            "status": order.status,
            "ttn": order.ttn,
            "created_at": order.created_at,
            "updated_at": order.updated_at,
            "delivered_at": order.delivered_at,
        },
    }


def build_orders_csv_bytes(orders: list[Order]) -> bytes:
    """Export orders to UTF-8 with BOM CSV so Excel & Google Sheets display Ukrainian cleanly."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ID",
            "Дата",
            "Статус",
            "Бренд",
            "Продукт",
            "Кількість",
            "Отримувач",
            "Телефон",
            "Доставка",
            "Оплата",
            "ТТН",
            "Коментар",
            "Telegram ID",
            "ID поста",
        ]
    )
    for o in orders:
        writer.writerow(
            [
                o.id,
                o.created_at,
                o.status,
                o.brand or "",
                o.product,
                o.qty,
                o.recipient,
                o.phone,
                o.delivery,
                o.payment,
                o.ttn or "",
                o.comment or "",
                o.user_id,
                o.post_id or "",
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


class ExportService:
    """Pushes order creation & status events to a Google Sheets / KeyCRM webhook."""

    def __init__(
        self,
        settings: Settings,
        topics_service: ServiceTopicsManager | None = None,
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.settings = settings
        self.topics_service = topics_service
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    @property
    def is_enabled(self) -> bool:
        return bool(self.settings.export_webhook_enabled and self.settings.export_webhook_url)

    async def _post_webhook(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                resp.raise_for_status()

    async def export_order_event(
        self,
        order: Order,
        *,
        event: str,
        bot: Bot | None = None,
    ) -> bool:
        if not self.is_enabled:
            return False

        payload = format_export_payload(order, event=event, fmt=self.settings.export_format)
        headers = {"Content-Type": "application/json"}
        if self.settings.export_webhook_token:
            headers["Authorization"] = f"Bearer {self.settings.export_webhook_token}"

        last_err: Exception | None = None
        for _ in range(2):
            try:
                await self._post_webhook(self.settings.export_webhook_url, payload, headers)
                return True
            except Exception as exc:  # noqa: BLE001
                last_err = exc

        logger.warning(
            "Export webhook failed for order %s (%s): %s", order.id, event, last_err
        )
        if bot is not None and self.topics_service is not None and last_err is not None:
            await self.topics_service.report_error(
                bot,
                source="ExportService",
                error_text=f"{order.id} ({event}): {last_err}",
            )
        return False
