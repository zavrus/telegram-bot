from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database
from bot.services.schedule_service import ScheduleService
from bot.services.topics_service import ServiceTopicsManager


def _make_settings(db_path: Path) -> Settings:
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
        reorder_reminders_enabled=True,
    )


class ReorderReminderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "reorder.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.catalog = Catalog()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.scheduler = ScheduleService(
            self.db, self.settings, self.topics, catalog=self.catalog
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_sends_reminder_after_cycle_days_and_skips_if_already_reordered(self) -> None:
        bot = AsyncMock()
        now = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)

        # Vector PN Premium has cycle_days=30 in config/catalog.yaml
        self.assertEqual(self.catalog.get_cycle_days("Vector PN Premium", brand="Vector"), 30)

        o1 = await self.db.create_order(
            user_id=7201,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Аліна",
            phone="+380671234567",
            delivery="Київ",
            payment="cod",
        )
        # Delivered 20 days ago -> too early
        await self.db.update_order_status(
            o1.id, status="delivered", delivered_at=(now - timedelta(days=20)).isoformat(timespec="seconds")
        )
        self.assertEqual(await self.scheduler.check_reorder_reminders_once(bot, now_utc=now), 0)

        # Delivered 31 days ago -> fires reminder with Repeat button
        await self.db.update_order_status(
            o1.id, status="delivered", delivered_at=(now - timedelta(days=31)).isoformat(timespec="seconds")
        )
        self.assertEqual(await self.scheduler.check_reorder_reminders_once(bot, now_utc=now), 1)
        call = bot.send_message.await_args
        self.assertIn("Vector PN Premium", call.kwargs["text"])
        self.assertEqual(
            call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,
            f"ordw:repeat:{o1.id}",
        )

        # Second run -> already reminded, does not repeat
        self.assertEqual(await self.scheduler.check_reorder_reminders_once(bot, now_utc=now), 0)

        # User 7202 delivered 35 days ago, BUT already placed a newer order 5 days ago -> skipped!
        bot.send_message.reset_mock()
        o2 = await self.db.create_order(
            user_id=7202,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=1,
            recipient="Ігор",
            phone="+380672222222",
            delivery="Львів",
            payment="invoice",
        )
        deliv_35d = (now - timedelta(days=35)).isoformat(timespec="seconds")
        await self.db.update_order_status(o2.id, status="delivered", delivered_at=deliv_35d)
        o2_new = await self.db.create_order(
            user_id=7202,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=3,
            recipient="Ігор",
            phone="+380672222222",
            delivery="Львів",
            payment="invoice",
        )
        await self.db.conn.execute(
            "UPDATE orders SET created_at = ? WHERE id = ?",
            ((now - timedelta(days=5)).isoformat(timespec="seconds"), o2_new.id),
        )
        await self.db.conn.commit()

        self.assertEqual(await self.scheduler.check_reorder_reminders_once(bot, now_utc=now), 0)
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
