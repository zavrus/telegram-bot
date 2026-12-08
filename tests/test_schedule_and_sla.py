from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from bot.config import Settings
from bot.database import Database
from bot.services.schedule_service import ScheduleService, WorkSchedule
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
    )


class WorkScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = WorkSchedule("09:00-19:00", "1-5", "Europe/Kyiv")

    def test_working_hours_detection_in_kyiv_winter(self) -> None:
        # 2026-12-08 is Tuesday; Europe/Kyiv winter time is UTC+2
        # 08:30 Kyiv = 06:30 UTC -> off-hours
        self.assertFalse(self.ws.is_working_time(datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)))
        # 09:00 Kyiv = 07:00 UTC -> working
        self.assertTrue(self.ws.is_working_time(datetime(2026, 12, 8, 7, 0, tzinfo=timezone.utc)))
        # 18:59 Kyiv = 16:59 UTC -> working
        self.assertTrue(self.ws.is_working_time(datetime(2026, 12, 8, 16, 59, tzinfo=timezone.utc)))
        # 19:00 Kyiv = 17:00 UTC -> off-hours
        self.assertFalse(self.ws.is_working_time(datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)))
        # Saturday 2026-12-12 12:00 Kyiv = 10:00 UTC -> weekend off-hours
        self.assertFalse(self.ws.is_working_time(datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)))

    def test_working_minutes_between_in_hours_and_overnight(self) -> None:
        # Tuesday 10:00 -> 10:35 Kyiv (08:00 -> 08:35 UTC) = 35 min
        self.assertEqual(
            self.ws.working_minutes_between(
                datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 8, 8, 35, tzinfo=timezone.utc),
            ),
            35,
        )
        # Tuesday 22:00 Kyiv -> Wednesday 09:30 Kyiv = 30 working minutes (not 690!)
        self.assertEqual(
            self.ws.working_minutes_between(
                datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 9, 7, 30, tzinfo=timezone.utc),
            ),
            30,
        )


class OffhoursAndSLATests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "sched.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.svc = ScheduleService(self.db, self.settings, self.topics)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_offhours_autoreply_throttled_once_per_6_hours(self) -> None:
        bot = AsyncMock()
        # Tuesday 21:00 Kyiv (19:00 UTC) -> off-hours
        t1 = datetime(2026, 12, 8, 19, 0, tzinfo=timezone.utc)
        self.assertTrue(await self.svc.maybe_send_offhours_reply(bot, 9001, now_utc=t1))
        self.assertIn("9:00", bot.send_message.await_args.kwargs["text"])

        # 2 hours later (23:00 Kyiv) -> suppressed
        t2 = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
        self.assertFalse(await self.svc.maybe_send_offhours_reply(bot, 9001, now_utc=t2))

        # 6 hours later (03:00 Kyiv) -> allowed again
        t3 = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
        self.assertTrue(await self.svc.maybe_send_offhours_reply(bot, 9001, now_utc=t3))

        # During working hours (11:00 Kyiv / 09:00 UTC) -> never sent
        t_work = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)
        self.assertFalse(await self.svc.maybe_send_offhours_reply(bot, 9001, now_utc=t_work))

    async def test_sla_reminder_fires_once_after_30_working_minutes(self) -> None:
        bot = AsyncMock()
        await self.db.upsert_user_profile(
            user_id=9101,
            user_full_name="Світлана Гаврилюк",
            user_username="svitlana_g",
            intent="ask",
        )
        await self.db.set_ticket_topic(9101, topic_id=888, card_message_id=889)
        # User wrote at Tuesday 10:00 Kyiv (08:00 UTC)
        t_msg = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
        await self.db.mark_ticket_reopened_for_sla(9101, ts_iso=t_msg.isoformat(timespec="seconds"))

        # At 10:20 Kyiv (20 min) -> not yet
        self.assertEqual(
            await self.svc.check_sla_once(bot, now_utc=datetime(2026, 12, 8, 8, 20, tzinfo=timezone.utc)),
            0,
        )

        # At 10:31 Kyiv (31 min) -> fires ONCE
        self.assertEqual(
            await self.svc.check_sla_once(bot, now_utc=datetime(2026, 12, 8, 8, 31, tzinfo=timezone.utc)),
            1,
        )
        self.assertIn("Світлана Гаврилюк", bot.send_message.await_args.kwargs["text"])
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 101)

        # At 10:45 Kyiv -> already notified, MUST NOT fire again
        self.assertEqual(
            await self.svc.check_sla_once(bot, now_utc=datetime(2026, 12, 8, 8, 45, tzinfo=timezone.utc)),
            0,
        )

    async def test_sla_does_not_fire_if_admin_replied(self) -> None:
        bot = AsyncMock()
        await self.db.upsert_user_profile(
            user_id=9102,
            user_full_name="Дмитро Левченко",
            user_username=None,
        )
        await self.db.set_ticket_topic(9102, topic_id=890, card_message_id=891)
        t_msg = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
        await self.db.mark_ticket_reopened_for_sla(9102, ts_iso=t_msg.isoformat(timespec="seconds"))
        await self.db.mark_ticket_admin_replied(9102)

        self.assertEqual(
            await self.svc.check_sla_once(bot, now_utc=datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)),
            0,
        )
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
