from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot.config import Settings
from bot.database import Database
from bot.services.novaposhta_service import (
    NPTrackingStatus,
    NovaPoshtaClient,
)
from bot.services.order_service import OrderService
from bot.services.schedule_service import ScheduleService
from bot.services.ticket_service import TicketService
from bot.services.topics_service import ServiceTopicsManager


def _make_settings(db_path: Path, *, api_key: str = "test_np_key") -> Settings:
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
        nova_poshta_api_key=api_key,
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
    )


class NovaPoshtaClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_cities_and_warehouses_and_tracking(self) -> None:
        client = NovaPoshtaClient("secret_key")
        self.assertTrue(client.is_configured)

        with patch.object(client, "_call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = [
                {
                    "Addresses": [
                        {
                            "Ref": "settle-1",
                            "DeliveryCity": "city-kyiv-ref",
                            "Present": "м. Київ, Київська обл.",
                        }
                    ]
                }
            ]
            cities = await client.search_cities("Київ")
            self.assertEqual(len(cities), 1)
            self.assertEqual(cities[0].delivery_city_ref, "city-kyiv-ref")
            self.assertIn("Київ", cities[0].label)

            mock_call.return_value = [
                {
                    "Ref": "wh-45",
                    "Description": "Відділення №45: вул. Хрещатик, 10",
                    "Number": "45",
                }
            ]
            whs = await client.search_warehouses("city-kyiv-ref", "45")
            self.assertEqual(len(whs), 1)
            self.assertEqual(whs[0].number, "45")

            mock_call.return_value = [
                {"Number": "20450000000001", "StatusCode": "9", "Status": "Відправлення отримано"},
                {"Number": "20450000000002", "StatusCode": "5", "Status": "Прямує до міста"},
            ]
            statuses = await client.track_documents(["20450000000001", "20450000000002"])
            self.assertTrue(statuses["20450000000001"].is_delivered)
            self.assertFalse(statuses["20450000000002"].is_delivered)

    async def test_unconfigured_client_returns_empty(self) -> None:
        client = NovaPoshtaClient("")
        self.assertFalse(client.is_configured)
        self.assertEqual(await client.search_cities("Київ"), [])
        self.assertEqual(await client.search_warehouses("ref", "1"), [])
        self.assertEqual(await client.track_documents(["20450000000001"]), {})


class AutoTrackingSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "np.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.ticket_service = TicketService(self.db, self.settings, topics_service=self.topics)
        self.order_service = OrderService(
            self.db, self.settings, self.ticket_service, topics_service=self.topics
        )
        self.np_client = NovaPoshtaClient("test_key")
        self.scheduler = ScheduleService(
            self.db,
            self.settings,
            self.topics,
            np_client=self.np_client,
            order_service=self.order_service,
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_auto_tracking_marks_delivered_and_respects_3h_interval(self) -> None:
        bot = AsyncMock()
        o1 = await self.db.create_order(
            user_id=501,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=1,
            recipient="Аліна Савченко",
            phone="+380671234567",
            delivery="Київ, НП №45",
            payment="cod",
        )
        await self.db.update_order_status(o1.id, status="confirmed", admin_id=1)
        await self.db.update_order_status(
            o1.id, status="shipped", admin_id=1, ttn="20450111222333"
        )

        o2 = await self.db.create_order(
            user_id=502,
            post_id=None,
            brand="Korus",
            product="Korus Filler Soft 1 ml",
            qty=2,
            recipient="Олег Петренко",
            phone="+380501234567",
            delivery="Львів, НП №2",
            payment="invoice",
        )
        await self.db.update_order_status(o2.id, status="confirmed", admin_id=1)
        await self.db.update_order_status(
            o2.id, status="shipped", admin_id=1, ttn="20450999888777"
        )

        with patch.object(self.np_client, "track_documents", new_callable=AsyncMock) as mock_track:
            mock_track.return_value = {
                "20450111222333": NPTrackingStatus("20450111222333", "9", "Отримано"),
                "20450999888777": NPTrackingStatus("20450999888777", "5", "В дорозі"),
            }

            t0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
            cnt = await self.scheduler.check_novaposhta_tracking_once(bot, now_utc=t0)
            self.assertEqual(cnt, 1)

            refreshed1 = await self.db.get_order(o1.id)
            refreshed2 = await self.db.get_order(o2.id)
            assert refreshed1 is not None and refreshed2 is not None
            self.assertEqual(refreshed1.status, "delivered")
            self.assertEqual(refreshed2.status, "shipped")

            # 1 hour later -> throttled by 3-hour interval (does NOT call API)
            mock_track.reset_mock()
            cnt_early = await self.scheduler.check_novaposhta_tracking_once(
                bot, now_utc=t0 + timedelta(hours=1)
            )
            self.assertEqual(cnt_early, 0)
            mock_track.assert_not_awaited()

            # 3 hours later -> polls again and marks o2 delivered
            mock_track.return_value = {
                "20450999888777": NPTrackingStatus("20450999888777", "11", "Отримано"),
            }
            cnt_after = await self.scheduler.check_novaposhta_tracking_once(
                bot, now_utc=t0 + timedelta(hours=3, minutes=1)
            )
            self.assertEqual(cnt_after, 1)
            refreshed2_after = await self.db.get_order(o2.id)
            assert refreshed2_after is not None
            self.assertEqual(refreshed2_after.status, "delivered")


if __name__ == "__main__":
    unittest.main()
