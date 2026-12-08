from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from bot.config import Settings
from bot.services.reserve_service import ReserveCopyService


def _make_settings(*, enabled: bool = True, reserve_id: int | None = -100555) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=reserve_id,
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
        reserve_copy_enabled=enabled,
        nova_poshta_api_key="",
        post_btn_order=True,
        post_btn_ask=True,
        post_btn_price=True,
        album_caption_fallback=True,
        auto_sign_channel_posts=True,
        allowed_admin_ids=frozenset(),
        auto_claim_on_reply=True,
        database_path=Path("data/test.db"),
        locale_path=Path("locales/uk.yaml"),
        brands_path=Path("config/brands.yaml"),
        catalog_path=Path("config/catalog.yaml"),
        log_level="INFO",
    )


class ReserveCopyServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_post_copied_without_buttons_and_respects_flag(self) -> None:
        bot = AsyncMock()
        svc_on = ReserveCopyService(_make_settings(enabled=True, reserve_id=-100555))
        self.assertTrue(
            await svc_on.copy_single_post(bot, source_channel_id=-100100, message_id=42)
        )
        bot.copy_message.assert_awaited_once_with(
            chat_id=-100555, from_chat_id=-100100, message_id=42
        )

        # Loop protection: never copy Reserve channel into itself
        bot.copy_message.reset_mock()
        self.assertFalse(
            await svc_on.copy_single_post(bot, source_channel_id=-100555, message_id=43)
        )
        bot.copy_message.assert_not_awaited()

        # Disabled by feature flag
        svc_off = ReserveCopyService(_make_settings(enabled=False, reserve_id=-100555))
        self.assertFalse(
            await svc_off.copy_single_post(bot, source_channel_id=-100100, message_id=44)
        )
        bot.copy_message.assert_not_awaited()

    async def test_album_batched_via_copy_messages_before_after_callback(self) -> None:
        bot = AsyncMock()
        order_log: list[str] = []

        async def _record_copy_messages(**kwargs: object) -> None:
            order_log.append(f"copy:{kwargs['message_ids']}")

        bot.copy_messages.side_effect = _record_copy_messages

        async def _after_sign() -> None:
            order_log.append("sign_primary")

        svc = ReserveCopyService(
            _make_settings(enabled=True, reserve_id=-100555),
            album_debounce_seconds=0.05,
        )
        try:
            # 3 album messages arrive rapidly (even out of order)
            await svc.enqueue_album_item(
                bot,
                source_channel_id=-100100,
                media_group_id="mg_99",
                message_id=12,
                on_after_copy=_after_sign,
            )
            await svc.enqueue_album_item(
                bot,
                source_channel_id=-100100,
                media_group_id="mg_99",
                message_id=10,
            )
            await svc.enqueue_album_item(
                bot,
                source_channel_id=-100100,
                media_group_id="mg_99",
                message_id=11,
            )
            await asyncio.sleep(0.15)
        finally:
            await svc.close()

        bot.copy_messages.assert_awaited_once_with(
            chat_id=-100555,
            from_chat_id=-100100,
            message_ids=[10, 11, 12],
        )
        self.assertEqual(order_log, ["copy:[10, 11, 12]", "sign_primary"])


if __name__ == "__main__":
    unittest.main()
