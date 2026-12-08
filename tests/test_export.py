from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot.config import Settings
from bot.database import Database, Order
from bot.services.export_service import (
    ExportService,
    build_orders_csv_bytes,
    format_export_payload,
)
from bot.services.order_service import OrderService
from bot.services.ticket_service import TicketService


def _make_settings(
    db_path: Path,
    *,
    enabled: bool = True,
    fmt: str = "generic",
) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
        topic_new_id=101,
        topic_orders_id=202,
        topic_verify_id=303,
        topic_system_id=404,
        work_hours="09:00-19:00",
        work_days="1-5",
        timezone="Europe/Kyiv",
        sla_minutes=30,
        direct_enabled=False,
        orders_enabled=True,
        verify_enabled=True,
        reserve_copy_enabled=False,
        nova_poshta_api_key="",
        post_btn_order=True,
        post_btn_ask=True,
        post_btn_price=True,
        album_caption_fallback=True,
        auto_sign_channel_posts=True,
        allowed_admin_ids=frozenset(),
        auto_claim_on_reply=True,
        database_path=db_path,
        locale_path=Path("locales/uk.yaml"),
        brands_path=Path("config/brands.yaml"),
        catalog_path=Path("config/catalog.yaml"),
        log_level="INFO",
        export_webhook_enabled=enabled,
        export_webhook_url="https://hook.example.com/orders",
        export_webhook_token="tok_123",
        export_format=fmt,
    )


class ExportFormatAndCSVTests(unittest.TestCase):
    def _sample_order(self) -> Order:
        return Order(
            id="K-0007",
            user_id=1234,
            post_id=88,
            brand="Vector",
            product="Vector PN Premium",
            qty=3,
            recipient="Олена Коваль",
            phone="+380671234567",
            delivery="Київ, НП №45",
            payment="invoice",
            comment="До 15:00",
            status="shipped",
            ttn="20450123456789",
            created_at="2026-12-08T10:00:00+00:00",
            updated_at="2026-12-08T11:00:00+00:00",
        )

    def test_formats_generic_keycrm_and_sheets_payloads(self) -> None:
        o = self._sample_order()

        p_gen = format_export_payload(o, event="order.created", fmt="generic")
        self.assertEqual(p_gen["event"], "order.created")
        self.assertEqual(p_gen["order"]["id"], "K-0007")

        p_kc = format_export_payload(o, event="order.status_changed", fmt="keycrm")
        self.assertEqual(p_kc["source_uuid"], "K-0007")
        self.assertEqual(p_kc["buyer"]["phone"], "+380671234567")
        self.assertEqual(p_kc["shipping"]["tracking_code"], "20450123456789")
        self.assertEqual(p_kc["products"][0]["quantity"], 3)

        p_sh = format_export_payload(o, event="order.created", fmt="sheets")
        self.assertEqual(p_sh["id"], "K-0007")
        self.assertEqual(p_sh["product"], "Vector PN Premium")
        self.assertEqual(p_sh["ttn"], "20450123456789")

    def test_csv_export_utf8_bom_readable(self) -> None:
        raw = build_orders_csv_bytes([self._sample_order()])
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "K-0007")
        self.assertEqual(rows[1][4], "Vector PN Premium")
        self.assertEqual(rows[1][6], "Олена Коваль")


class ExportWebhookIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "exp.db"
        self.settings = _make_settings(self.db_path, enabled=True, fmt="keycrm")
        self.db = Database(self.db_path)
        await self.db.connect()
        self.export_service = ExportService(self.settings)
        self.ticket_service = TicketService(self.db, self.settings)
        self.order_service = OrderService(
            self.db,
            self.settings,
            self.ticket_service,
            export_service=self.export_service,
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_status_change_pushes_to_export_webhook(self) -> None:
        bot = AsyncMock()
        order = await self.db.create_order(
            user_id=8801,
            post_id=12,
            brand="Korus",
            product="Korus Filler Soft 1 ml",
            qty=2,
            recipient="Ірина",
            phone="+380501234567",
            delivery="Львів, НП №1",
            payment="cod",
        )
        with patch.object(self.export_service, "_post_webhook", new_callable=AsyncMock) as mock_post:
            ok, _, _ = await self.order_service.transition_order_status(
                bot, order.id, target_status="confirmed", admin_id=99
            )
            self.assertTrue(ok)
            mock_post.assert_awaited_once()
            url, payload, headers = mock_post.await_args.args
            self.assertEqual(url, "https://hook.example.com/orders")
            self.assertEqual(payload["source_uuid"], order.id)
            self.assertEqual(payload["status"], "confirmed")
            self.assertEqual(headers["Authorization"], "Bearer tok_123")


if __name__ == "__main__":
    unittest.main()
