from __future__ import annotations

import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import User

from bot.config import Settings
from bot.database import Database
from bot.services.instagram_service import (
    InstagramBridgeService,
    InstagramMessageEvent,
    parse_instagram_webhook_events,
    verify_meta_signature,
)
from bot.services.ticket_service import TicketService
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
        ig_webhook_enabled=True,
        ig_verify_token="verify_me",
        ig_app_secret="super_secret",
        ig_page_access_token="page_tok",
    )


class InstagramWebhookParsingTests(unittest.TestCase):
    def test_hmac_signature_verification(self) -> None:
        body = b'{"object":"instagram","entry":[]}'
        sig = "sha256=" + hmac.new(b"super_secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_meta_signature(body, sig, "super_secret"))
        self.assertFalse(verify_meta_signature(body, "sha256=deadbeef", "super_secret"))
        self.assertFalse(verify_meta_signature(body, None, "super_secret"))

    def test_parse_webhook_events_skips_echoes_and_extracts_attachments(self) -> None:
        payload = {
            "object": "instagram",
            "entry": [
                {
                    "id": "page_1",
                    "messaging": [
                        {
                            "sender": {"id": "ig_user_123"},
                            "message": {
                                "mid": "m1",
                                "text": "Добрий день! Цікавить Vector",
                                "attachments": [
                                    {"type": "image", "payload": {"url": "https://cdn.ig/photo.jpg"}}
                                ],
                            },
                        },
                        {
                            "sender": {"id": "page_1"},
                            "message": {"mid": "m2", "text": "Echo reply", "is_echo": True},
                        },
                    ],
                }
            ],
        }
        events = parse_instagram_webhook_events(payload)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].sender_id, "ig_user_123")
        self.assertEqual(events[0].text, "Добрий день! Цікавить Vector")
        self.assertEqual(events[0].attachments, ["https://cdn.ig/photo.jpg"])


class InstagramBridgeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "ig.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.ticket_service = TicketService(self.db, self.settings, topics_service=self.topics)
        self.ig_service = InstagramBridgeService(self.db, self.settings, self.ticket_service)
        self.ticket_service.instagram_service = self.ig_service

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_incoming_ig_creates_topic_with_instagram_source_and_routes_admin_reply(self) -> None:
        bot = AsyncMock()
        bot.create_forum_topic.return_value = SimpleNamespace(message_thread_id=950)
        bot.send_message.return_value = SimpleNamespace(message_id=951)

        topic_id = await self.ig_service.handle_incoming_event(
            bot,
            InstagramMessageEvent(
                sender_id="17841400999888",
                mid="m_1",
                text="Підкажіть по наявності Korus Filler",
            ),
        )
        self.assertEqual(topic_id, 950)

        ticket = await self.db.get_ticket_by_topic(950)
        self.assertIsNotNone(ticket)
        assert ticket is not None
        self.assertLess(ticket.user_id, 0)
        self.assertEqual(ticket.source, "Instagram")

        # Outgoing template / admin reply routes to Instagram Graph API, NOT Telegram send_message!
        bot.send_message.reset_mock()
        admin = User(id=99, is_bot=False, first_name="Роман")
        with patch.object(self.ig_service, "send_reply", new_callable=AsyncMock) as mock_ig_send:
            mock_ig_send.return_value = (True, None)
            ok, err = await self.ticket_service.send_admin_text_to_user(
                bot, ticket, admin, "Вітаємо! Korus Filler у наявності."
            )
            self.assertTrue(ok)
            self.assertIsNone(err)
            mock_ig_send.assert_awaited_once_with(
                "17841400999888", "Вітаємо! Korus Filler у наявності."
            )
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
