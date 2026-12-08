from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import User

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database
from bot.services.ticket_service import TicketService
from bot.services.verify_service import VerifyService


def _make_settings(db_path: Path) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100900,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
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


class VerificationAndPricesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "verify.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.catalog = Catalog()
        self.ticket_service = TicketService(self.db, self.settings)
        self.verify_service = VerifyService(
            db=self.db,
            settings=self.settings,
            catalog=self.catalog,
            ticket_service=self.ticket_service,
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_unverified_cannot_receive_prices_and_approved_receives_without_reverify(self) -> None:
        bot = AsyncMock()
        bot.create_forum_topic.return_value = SimpleNamespace(message_thread_id=401)
        bot.send_message.return_value = SimpleNamespace(message_id=900)
        bot.send_photo.return_value = SimpleNamespace(message_id=901)

        user = User(id=4201, is_bot=False, first_name="Тетяна", last_name="Мороз", username="tetiana_md")
        admin = User(id=99, is_bot=False, first_name="Роман", username="roman_admin")

        # 1. Unverified user cannot get prices
        self.assertFalse(await self.verify_service.send_price_list(bot, user.id))
        bot.send_document.assert_not_awaited()

        # 2. Admin uploads a PDF price via /setprice (stored as file_id only)
        await self.db.set_price(
            brand="Vector",
            file_id="BQACAgIAAxkBAA_vector_pdf_id",
            caption="Прайс Vector 2026",
            updated_by=admin.id,
        )

        # 3. User submits verification (diploma photo stored ONLY as Telegram file_id)
        profile = await self.verify_service.submit_verification(
            bot,
            user,
            role="doctor",
            city="Київ",
            doc_file_id="AgACAgIAAxkBAA_diploma_file_id",
            doc_is_photo=True,
        )
        self.assertEqual(profile.verify_status, "pending")
        self.assertEqual(profile.verify_doc_file_id, "AgACAgIAAxkBAA_diploma_file_id")
        # Still unverified while pending!
        self.assertFalse(await self.verify_service.send_price_list(bot, user.id))

        # 4. Admin approves -> status permanently approved & price PDF + catalog sent
        bot.send_message.reset_mock()
        bot.send_document.reset_mock()
        approved = await self.verify_service.approve(bot, user.id, admin)
        assert approved is not None
        self.assertEqual(approved.verify_status, "approved")
        bot.send_document.assert_awaited_once()
        self.assertEqual(
            bot.send_document.await_args.kwargs["document"],
            "BQACAgIAAxkBAA_vector_pdf_id",
        )

        # 5. Subsequent price request works immediately without re-verification
        self.assertTrue(await self.verify_service.is_verified(user.id))
        self.assertTrue(await self.verify_service.send_price_list(bot, user.id, brand="Vector"))

    async def test_reject_and_request_more_info(self) -> None:
        bot = AsyncMock()
        admin = User(id=99, is_bot=False, first_name="Роман")
        await self.db.set_user_verification_submission(
            4202,
            full_name="Олег Коваленко",
            username=None,
            role="cosmetologist",
            city="Дніпро",
            doc_file_id="file_xyz",
        )
        await self.verify_service.request_more_info(bot, 4202, "Надішліть чіткіше фото диплома")
        self.assertIn("чіткіше фото", bot.send_message.await_args.kwargs["text"])

        rejected = await self.verify_service.reject(bot, 4202, admin)
        assert rejected is not None
        self.assertEqual(rejected.verify_status, "rejected")
        self.assertFalse(await self.verify_service.is_verified(4202))


if __name__ == "__main__":
    unittest.main()
