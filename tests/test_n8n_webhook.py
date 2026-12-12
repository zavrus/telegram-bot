from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp.test_utils import make_mocked_request

from bot.catalog import BrandRegistry
from bot.config import Settings
from bot.database import Database
from bot.services.n8n_webhook_service import (
    N8NWebhookService,
    parse_n8n_channel_payload,
)
from bot.services.reserve_service import ReserveCopyService


def _make_settings(db_path: Path, *, reserve: bool = True) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100111222}),
        reserve_channel_id=-100777888 if reserve else None,
        topic_new_id=101,
        topic_orders_id=202,
        topic_verify_id=None,
        topic_system_id=404,
        work_hours="09:00-19:00",
        work_days="1-5",
        timezone="Europe/Kyiv",
        sla_minutes=30,
        direct_enabled=False,
        orders_enabled=True,
        verify_enabled=True,
        reserve_copy_enabled=reserve,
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
        n8n_webhook_enabled=True,
        n8n_webhook_token="super_secret_n8n_token",
    )


class N8NWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "n8n.db"
        self.settings = _make_settings(db_path, reserve=True)
        self.db = Database(db_path)
        await self.db.connect()
        self.brands = BrandRegistry(Path("config/brands.yaml"))
        self.reserve = ReserveCopyService(self.settings)
        self.service = N8NWebhookService(
            db=self.db,
            settings=self.settings,
            brand_registry=self.brands,
            reserve_service=self.reserve,
        )

    async def asyncTearDown(self) -> None:
        await self.reserve.close()
        await self.db.close()
        self._tmp.cleanup()

    def test_parse_n8n_payload_variants(self) -> None:
        # 1. Flat JSON
        p1 = parse_n8n_channel_payload(
            {"channel_id": -100111222, "message_id": 42, "text": "Hello #vector"}
        )
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertEqual((p1.channel_id, p1.message_id, p1.text), (-100111222, 42, "Hello #vector"))

        # 2. Flat JSON omitting channel_id -> uses default_channel_id
        p2 = parse_n8n_channel_payload({"message_id": "43", "caption": "Cap"}, default_channel_id=-100111222)
        self.assertIsNotNone(p2)
        assert p2 is not None
        self.assertEqual((p2.channel_id, p2.message_id, p2.text), (-100111222, 43, "Cap"))

        # 3. Raw Telegram Bot API single response
        p3 = parse_n8n_channel_payload(
            {
                "ok": True,
                "result": {
                    "message_id": 50,
                    "chat": {"id": -100111222, "title": "Korus Pro", "username": "korus_pro"},
                    "caption": "Новий пост #tbtc #протокол",
                },
            }
        )
        self.assertIsNotNone(p3)
        assert p3 is not None
        self.assertEqual(p3.message_id, 50)
        self.assertEqual(p3.channel_username, "korus_pro")
        self.assertEqual(p3.text, "Новий пост #tbtc #протокол")

        # 4. Raw Telegram sendMediaGroup array response
        p4 = parse_n8n_channel_payload(
            {
                "ok": True,
                "result": [
                    {
                        "message_id": 60,
                        "chat": {"id": -100111222, "title": "Korus Pro"},
                        "media_group_id": "mg_999",
                        "caption": "Альбом Vector PN #vector",
                    },
                    {
                        "message_id": 61,
                        "chat": {"id": -100111222, "title": "Korus Pro"},
                        "media_group_id": "mg_999",
                    },
                ],
            }
        )
        self.assertIsNotNone(p4)
        assert p4 is not None
        self.assertEqual(p4.message_id, 60)
        self.assertEqual(p4.album_message_ids, (60, 61))
        self.assertEqual(p4.media_group_id, "mg_999")

    async def test_http_webhook_auth_single_post_protocol_nobuttons_and_album(self) -> None:
        bot = AsyncMock()
        app = self.service.build_web_app(bot, "korus_bot")

        async def _dispatch(
            method: str,
            path: str,
            *,
            headers: dict[str, str] | None = None,
            payload: object | None = None,
        ) -> tuple[int, dict[str, object]]:
            req = make_mocked_request(method, path, headers=headers or {})
            if payload is not None:
                req.json = AsyncMock(return_value=payload)  # type: ignore[method-assign]
            match_info = await app.router.resolve(req)
            resp = await match_info.handler(req)
            return resp.status, json.loads(resp.text or "{}")

        # Health check
        status_h, body_h = await _dispatch("GET", "/health")
        self.assertEqual(status_h, 200)
        self.assertTrue(body_h["ok"])

        # Unauthorized without token
        status_u, _ = await _dispatch(
            "POST",
            "/webhooks/channel_post",
            payload={"channel_id": -100111222, "message_id": 100, "text": "#vector"},
        )
        self.assertEqual(status_u, 401)

        # 1. Single post via X-Webhook-Token -> saves brand, copies to Reserve, adds 3 buttons
        status_1, body = await _dispatch(
            "POST",
            "/webhooks/channel_post",
            headers={"X-Webhook-Token": "super_secret_n8n_token"},
            payload={
                "ok": True,
                "result": {
                    "message_id": 100,
                    "chat": {"id": -100111222, "title": "Korus Pro"},
                    "caption": "Нова поставка Vector PN Premium #vector",
                },
            },
        )
        self.assertEqual(status_1, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["brand"], "Vector")
        self.assertEqual(body["mode"], "intent")
        self.assertTrue(body["buttons_applied"])
        self.assertTrue(body["reserve_copied"])

        bot.copy_message.assert_awaited_once_with(
            chat_id=-100777888,
            from_chat_id=-100111222,
            message_id=100,
        )
        bot.edit_message_reply_markup.assert_awaited_once()
        saved = await self.db.get_channel_post(-100111222, 100)
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(saved.brand, "Vector")

        # 2. Protocol post via Authorization: Bearer
        bot.reset_mock()
        status_p, body_proto = await _dispatch(
            "POST",
            "/webhooks/channel_post",
            headers={"Authorization": "Bearer super_secret_n8n_token"},
            payload={"message_id": 101, "text": "Новий протокол #tbtc #протокол"},
        )
        self.assertEqual(status_p, 200)
        self.assertEqual(body_proto["brand"], "TBTC")
        self.assertEqual(body_proto["mode"], "protocol")
        kb = bot.edit_message_reply_markup.await_args.kwargs["reply_markup"]
        urls = [b.url for r in kb.inline_keyboard for b in r]
        self.assertIn("https://t.me/korus_bot?start=protocol_101", urls)

        # 3. #nobuttons skips editing markup (token via query string)
        bot.reset_mock()
        status_n, body_none = await _dispatch(
            "POST",
            "/webhooks/channel_post?token=super_secret_n8n_token",
            payload={"message_id": 102, "text": "Просто оголошення #nobuttons"},
        )
        self.assertEqual(status_n, 200)
        self.assertEqual(body_none["mode"], "none")
        self.assertFalse(body_none["buttons_applied"])
        bot.edit_message_reply_markup.assert_not_awaited()

        # 4. Album (sendMediaGroup array) -> copies via copy_messages + edits caption with links
        bot.reset_mock()
        status_a, body_alb = await _dispatch(
            "POST",
            "/webhooks/channel_post",
            headers={"X-Webhook-Token": "super_secret_n8n_token"},
            payload={
                "ok": True,
                "result": [
                    {
                        "message_id": 200,
                        "chat": {"id": -100111222, "title": "Korus Pro"},
                        "media_group_id": "alb_1",
                        "caption": "Огляд Pressensa #pressensa",
                    },
                    {
                        "message_id": 201,
                        "chat": {"id": -100111222, "title": "Korus Pro"},
                        "media_group_id": "alb_1",
                    },
                ],
            },
        )
        self.assertEqual(status_a, 200)
        self.assertTrue(body_alb["is_album"])
        self.assertEqual(body_alb["brand"], "Pressensa")
        self.assertTrue(body_alb["buttons_applied"])
        self.assertTrue(body_alb["reserve_copied"])
        bot.copy_messages.assert_awaited_once_with(
            chat_id=-100777888,
            from_chat_id=-100111222,
            message_ids=[200, 201],
        )
        bot.edit_message_caption.assert_awaited_once()
        new_cap = bot.edit_message_caption.await_args.kwargs["caption"]
        self.assertIn("start=order_200", new_cap)

        # 5. Unmonitored channel rejected cleanly
        bot.reset_mock()
        status_bad, _ = await _dispatch(
            "POST",
            "/webhooks/channel_post",
            headers={"X-Webhook-Token": "super_secret_n8n_token"},
            payload={"channel_id": -100999999, "message_id": 300, "text": "Other"},
        )
        self.assertEqual(status_bad, 400)
        bot.edit_message_reply_markup.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
