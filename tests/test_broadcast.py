from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from bot.database import Database
from bot.services.broadcast_service import BroadcastService


class BroadcastSegmentationAndDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "bc.db")
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_segmentation_excludes_opt_out_and_banned_and_filters_accurately(self) -> None:
        # User 1: Verified, Kyiv, Vector
        await self.db.set_user_verification_submission(
            1, full_name="У1", username=None, role="doctor", city="Київ", doc_file_id="f1"
        )
        await self.db.set_user_verify_status(1, "approved")
        await self.db.upsert_user_profile(user_id=1, user_full_name="У1", user_username=None, brand="Vector")

        # User 2: Unverified, Lviv (from delivery), Korus
        await self.db.ensure_user(user_id=2, full_name="У2", username=None)
        await self.db.save_user_order_defaults(
            2, phone="+380671111111", last_recipient="У2", last_delivery="Львів, НП №5"
        )
        await self.db.create_order(
            user_id=2, post_id=None, brand="Korus", product="Korus Filler Soft 1 ml",
            qty=1, recipient="У2", phone="+380671111111", delivery="Львів, НП №5", payment="cod"
        )

        # User 3: Verified, Kyiv, Vector — BUT opted out of broadcasts!
        await self.db.set_user_verification_submission(
            3, full_name="У3", username=None, role="clinic", city="Київ", doc_file_id="f3"
        )
        await self.db.set_user_verify_status(3, "approved")
        await self.db.upsert_user_profile(user_id=3, user_full_name="У3", user_username=None, brand="Vector")
        await self.db.set_broadcast_opt_out(3, True)

        # User 4: Banned -> must be excluded
        await self.db.ensure_user(user_id=4, full_name="У4", username=None)
        await self.db.upsert_user_profile(user_id=4, user_full_name="У4", user_username=None, brand="Vector")
        await self.db.set_banned(4, True)

        self.assertEqual(await self.db.query_broadcast_recipients(), [1, 2])
        self.assertEqual(await self.db.query_broadcast_recipients(verified_only=True), [1])
        self.assertEqual(await self.db.query_broadcast_recipients(brand="Vector"), [1])
        self.assertEqual(await self.db.query_broadcast_recipients(brand="Korus"), [2])
        self.assertEqual(await self.db.query_broadcast_recipients(city="київ"), [1])
        self.assertEqual(await self.db.query_broadcast_recipients(city="львів"), [2])

        # User 3 re-subscribes -> included again
        await self.db.set_broadcast_opt_out(3, False)
        self.assertEqual(await self.db.query_broadcast_recipients(verified_only=True), [1, 3])

    async def test_broadcast_service_attaches_optout_button_and_reports_counts(self) -> None:
        bot = AsyncMock()

        async def _send_side_effect(**kwargs: object) -> None:
            if kwargs["chat_id"] == 2:
                raise TelegramForbiddenError(
                    method=SendMessage(chat_id=2, text="x"), message="Forbidden: bot was blocked"
                )
            if kwargs["chat_id"] == 3:
                raise RuntimeError("network hiccup")

        bot.send_message.side_effect = _send_side_effect

        svc = BroadcastService(rate_per_second=100.0)
        report = await svc.send_broadcast(bot, [1, 2, 3, 4], text="Нова поставка Vector!")
        self.assertEqual(report.total, 4)
        self.assertEqual(report.sent, 2)
        self.assertEqual(report.blocked, 1)
        self.assertEqual(report.failed, 1)

        # Verify unsubscribe button attached on delivered message
        first_call = bot.send_message.await_args_list[0]
        btn = first_call.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(btn.callback_data, "bc:optout")


if __name__ == "__main__":
    unittest.main()
