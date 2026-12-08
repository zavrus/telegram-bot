from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import User

from bot.config import Settings
from bot.database import Database
from bot.services.ticket_service import TicketService
from bot.templates import TemplateRegistry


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


class TemplateRegistryTests(unittest.TestCase):
    def test_loads_default_templates(self) -> None:
        reg = TemplateRegistry()
        self.assertIsNotNone(reg.get("delivery"))
        self.assertIsNotNone(reg.get("payment"))
        self.assertIsNotNone(reg.get("vector_price"))
        self.assertIsNone(reg.get("nonexistent_code"))
        codes = [code for code, _ in reg.list_all()]
        self.assertIn("delivery", codes)
        self.assertIn("vector_price", codes)

    def test_hot_reloads_on_file_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "tpl.yaml"
            p.write_text('templates:\n  hello: "Привіт 1"\n', encoding="utf-8")
            reg = TemplateRegistry(p)
            self.assertEqual(reg.get("hello"), "Привіт 1")

            p.write_text('templates:\n  hello: "Привіт 2"\n  promo: "Акція"\n', encoding="utf-8")
            # Bump mtime explicitly so fast filesystem tests see change
            st = p.stat()
            os.utime(p, (st.st_atime + 5, st.st_mtime + 5))
            self.assertEqual(reg.get("hello"), "Привіт 2")
            self.assertEqual(reg.get("promo"), "Акція")


class SendTemplateToUserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "tpl.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.ticket_service = TicketService(self.db, self.settings)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_send_admin_text_to_user_claims_and_clears_sla(self) -> None:
        bot = AsyncMock()
        bot.send_message.return_value = SimpleNamespace(message_id=701)

        ticket = await self.db.upsert_user_profile(
            user_id=601,
            user_full_name="Ірина Мельник",
            user_username="iryna_m",
        )
        ticket = await self.db.set_ticket_topic(601, topic_id=333, card_message_id=334)
        await self.db.mark_ticket_reopened_for_sla(601)

        admin = User(id=99, is_bot=False, first_name="Роман", username="roman_admin")
        ok, err = await self.ticket_service.send_admin_text_to_user(
            bot, ticket, admin, "Відправляємо Новою Поштою.", source_topic_msg_id=400
        )
        self.assertTrue(ok)
        self.assertIsNone(err)

        updated = await self.db.get_ticket_by_user(601)
        assert updated is not None
        self.assertEqual(updated.status, "in_progress")
        self.assertEqual(updated.assigned_admin_id, 99)
        self.assertIsNotNone(updated.first_admin_reply_at)
        self.assertTrue(updated.sla_notified)


if __name__ == "__main__":
    unittest.main()
