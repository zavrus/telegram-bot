from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.config import Settings
from bot.database import Database, Order, Ticket, UserProfile
from bot.services.topics_service import ServiceTopicsManager


def _make_settings(db_path: Path, **overrides: object) -> Settings:
    base = dict(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=-100200,
        topic_new_id=None,
        topic_orders_id=None,
        topic_verify_id=None,
        topic_system_id=None,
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
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class ServiceTopicsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "topics.db"
        self.db = Database(self.db_path)
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_auto_creates_and_persists_service_topics_across_restarts(self) -> None:
        settings = _make_settings(self.db_path, topic_new_id=101)
        mgr = ServiceTopicsManager(self.db, settings)

        bot = AsyncMock()
        counter = iter([202, 404])
        bot.create_forum_topic.side_effect = lambda **kw: SimpleNamespace(
            message_thread_id=next(counter)
        )

        topics = await mgr.ensure_all_topics(bot)
        self.assertEqual(topics, {"new": 101, "orders": 202, "system": 404})
        self.assertEqual(bot.create_forum_topic.await_count, 2)
        # verify routes to 🔔 Нові (101) and cases routes to ⚙️ Система (404) by default
        self.assertEqual(await mgr.get_topic_id(bot, "verify"), 101)
        self.assertEqual(await mgr.get_topic_id(bot, "cases"), 404)

        # Simulate restart -> reads cached IDs from SQLite without creating duplicates
        mgr2 = ServiceTopicsManager(self.db, settings)
        bot.create_forum_topic.reset_mock()
        topics2 = await mgr2.ensure_all_topics(bot)
        self.assertEqual(topics2, {"new": 101, "orders": 202, "system": 404})
        bot.create_forum_topic.assert_not_awaited()

    async def test_notifications_include_working_topic_link(self) -> None:
        settings = _make_settings(
            self.db_path,
            topic_new_id=101,
            topic_orders_id=202,
            topic_verify_id=303,
            topic_system_id=404,
        )
        mgr = ServiceTopicsManager(self.db, settings)
        bot = AsyncMock()

        ticket = Ticket(
            user_id=50,
            topic_id=777,
            card_message_id=778,
            user_full_name="Наталія Лисенко",
            user_username="nat_doc",
            status="new",
            assigned_admin_id=None,
            assigned_admin_name=None,
            assigned_admin_username=None,
            source_channel_id=None,
            source_post_id=None,
            is_banned=False,
            created_at="2026-12-08T10:00:00+00:00",
            updated_at="2026-12-08T10:00:00+00:00",
            intent="order",
            brand="Vector",
        )
        await mgr.notify_new_ticket(bot, ticket)
        call = bot.send_message.await_args
        self.assertEqual(call.kwargs["message_thread_id"], 101)
        self.assertIn("Vector", call.kwargs["text"])
        self.assertEqual(
            call.kwargs["reply_markup"].inline_keyboard[0][0].url,
            "https://t.me/c/999888/777",
        )

        order = Order(
            id="K-0001",
            user_id=50,
            post_id=12,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Наталія Лисенко",
            phone="+380671234567",
            delivery="Київ, НП №10",
            payment="cod",
            comment=None,
            status="new",
            ttn=None,
        )
        await mgr.notify_new_order(bot, order=order, client_topic_id=777)
        self.assertIn("K-0001", bot.send_message.await_args.kwargs["text"])

        profile = UserProfile(
            user_id=50,
            full_name="Наталія Лисенко",
            username="nat_doc",
            phone=None,
            role="doctor",
            city="Київ",
            verify_status="pending",
            verify_doc_file_id="fid",
            verify_card_msg_id=None,
            source=None,
            last_recipient=None,
            last_delivery=None,
            last_offhours_reply_at=None,
            broadcast_opt_out=False,
            created_at="",
            updated_at="",
        )
        await mgr.notify_new_verification(
            bot, profile=profile, role_label="Лікар", client_topic_id=777
        )
        self.assertIn("Київ", bot.send_message.await_args.kwargs["text"])

    async def test_error_reporting_deduplicates_within_5_minutes(self) -> None:
        settings = _make_settings(self.db_path, topic_system_id=404)
        mgr = ServiceTopicsManager(self.db, settings, error_cooldown_seconds=300)
        bot = AsyncMock()

        sent1 = await mgr.report_error(
            bot, source="DBError", error_text="database is locked", now_monotonic=1000.0
        )
        sent2 = await mgr.report_error(
            bot, source="DBError", error_text="database is locked", now_monotonic=1100.0
        )
        sent_other = await mgr.report_error(
            bot, source="NetError", error_text="timeout", now_monotonic=1100.0
        )
        sent3 = await mgr.report_error(
            bot, source="DBError", error_text="database is locked", now_monotonic=1305.0
        )

        self.assertTrue(sent1)
        self.assertFalse(sent2)
        self.assertTrue(sent_other)
        self.assertTrue(sent3)
        self.assertEqual(bot.send_message.await_count, 3)


if __name__ == "__main__":
    unittest.main()
