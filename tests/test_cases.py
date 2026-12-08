from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import User

from bot.config import Settings
from bot.database import Database
from bot.handlers.cases import publish_case_submission
from bot.services.schedule_service import ScheduleService
from bot.services.topics_service import ServiceTopicsManager


def _make_settings(db_path: Path, *, days: int = 21) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
        topic_new_id=101,
        topic_orders_id=202,
        topic_verify_id=303,
        topic_cases_id=505,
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
        cases_enabled=True,
        case_followup_days=days,
    )


class CaseCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "cases.db"
        self.settings = _make_settings(db_path, days=21)
        self.db = Database(db_path)
        await self.db.connect()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.scheduler = ScheduleService(self.db, self.settings, self.topics)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_case_followup_triggers_after_21_days_once(self) -> None:
        bot = AsyncMock()
        now = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        order = await self.db.create_order(
            user_id=6101,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Олена Коваль",
            phone="+380671234567",
            delivery="Київ",
            payment="cod",
        )
        # Delivered 10 days ago -> not due yet
        delivered_10d = (now - timedelta(days=10)).isoformat(timespec="seconds")
        await self.db.update_order_status(order.id, status="delivered", delivered_at=delivered_10d)
        self.assertEqual(await self.scheduler.check_case_followups_once(bot, now_utc=now), 0)

        # Delivered 22 days ago -> due and fires once
        delivered_22d = (now - timedelta(days=22)).isoformat(timespec="seconds")
        await self.db.update_order_status(order.id, status="delivered", delivered_at=delivered_22d)
        self.assertEqual(await self.scheduler.check_case_followups_once(bot, now_utc=now), 1)
        self.assertIn("Vector PN Premium", bot.send_message.await_args.kwargs["text"])
        self.assertEqual(
            bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,
            f"case:start:{order.id}",
        )

        # Calling again -> already requested, does not spam
        self.assertEqual(await self.scheduler.check_case_followups_once(bot, now_utc=now), 0)

    async def test_publish_case_with_and_without_consent_to_cases_topic(self) -> None:
        bot = AsyncMock()
        bot.send_photo.return_value = SimpleNamespace(message_id=777)
        user = User(id=6101, is_bot=False, first_name="Олена", last_name="Коваль", username="olena_k")

        # 1. With publish consent
        c_pub = await publish_case_submission(
            bot=bot,
            db=self.db,
            settings=self.settings,
            topics_service=self.topics,
            user=user,
            order_id="K-0001",
            brand="Vector",
            product="Vector PN Premium",
            photo_file_id="photo_file_1",
            is_photo=True,
            caption="Через 3 тижні після процедури",
            publish_consent=True,
        )
        self.assertTrue(c_pub.publish_consent)
        self.assertEqual(bot.send_photo.await_args.kwargs["message_thread_id"], 505)
        self.assertIn("Згода на публікацію надана", bot.send_photo.await_args.kwargs["caption"])

        # 2. Without publish consent -> marked strictly internal use
        c_int = await publish_case_submission(
            bot=bot,
            db=self.db,
            settings=self.settings,
            topics_service=self.topics,
            user=user,
            order_id="K-0001",
            brand="Vector",
            product="Vector PN Premium",
            photo_file_id="photo_file_2",
            is_photo=True,
            caption=None,
            publish_consent=False,
        )
        self.assertFalse(c_int.publish_consent)
        self.assertIn("Тільки для внутрішнього використання", bot.send_photo.await_args.kwargs["caption"])

        saved = await self.db.list_cases()
        self.assertEqual(len(saved), 2)


if __name__ == "__main__":
    unittest.main()
