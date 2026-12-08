from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from bot.config import Settings
from bot.database import Database
from bot.services.order_service import (
    OrderService,
    can_client_cancel,
    can_transition_order,
)
from bot.services.ticket_service import TicketService
from bot.utils import normalize_ttn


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


class OrderStatusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "status.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.ticket_service = TicketService(self.db, self.settings)
        self.order_service = OrderService(self.db, self.settings, self.ticket_service)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    def test_transition_matrix_and_ttn_validation(self) -> None:
        self.assertTrue(can_transition_order("new", "confirmed"))
        self.assertTrue(can_transition_order("new", "cancelled"))
        self.assertFalse(can_transition_order("new", "shipped"))
        self.assertTrue(can_transition_order("confirmed", "shipped"))
        self.assertTrue(can_transition_order("confirmed", "cancelled"))
        self.assertTrue(can_transition_order("shipped", "delivered"))
        self.assertFalse(can_transition_order("shipped", "cancelled"))
        self.assertFalse(can_transition_order("delivered", "cancelled"))

        self.assertTrue(can_client_cancel("new"))
        self.assertTrue(can_client_cancel("confirmed"))
        self.assertFalse(can_client_cancel("shipped"))
        self.assertFalse(can_client_cancel("delivered"))

        self.assertEqual(normalize_ttn("2045 0123 4567 89"), "20450123456789")
        self.assertIsNone(normalize_ttn("123"))

    async def test_full_status_lifecycle_syncs_both_cards_and_logs_events(self) -> None:
        bot = AsyncMock()
        await self.db.upsert_user_profile(
            user_id=801,
            user_full_name="Ольга Ткаченко",
            user_username="olga_t",
        )
        await self.db.set_ticket_topic(801, topic_id=1010, card_message_id=1011)

        order = await self.db.create_order(
            user_id=801,
            post_id=50,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Ольга Ткаченко",
            phone="+380671234567",
            delivery="Одеса, НП №5",
            payment="cod",
            comment=None,
        )
        # Simulate two synced cards: client topic (1010) and Orders topic (2020)
        await self.db.set_order_card_msg_ids(order.id, {"1010": 5001, "2020": 6001})

        # Confirm
        ok, _, updated = await self.order_service.transition_order_status(
            bot, order.id, target_status="confirmed", admin_id=99
        )
        self.assertTrue(ok)
        assert updated is not None
        self.assertEqual(updated.status, "confirmed")
        # Both cards edited!
        self.assertEqual(bot.edit_message_text.await_count, 2)
        bot.edit_message_text.reset_mock()
        bot.send_message.reset_mock()

        # Ship without TTN -> MUST FAIL
        ok_no_ttn, _, _ = await self.order_service.transition_order_status(
            bot, order.id, target_status="shipped", admin_id=99, ttn=None
        )
        self.assertFalse(ok_no_ttn)

        # Ship WITH TTN -> succeeds, sends tracking URL to client
        ok_ship, _, shipped = await self.order_service.transition_order_status(
            bot, order.id, target_status="shipped", admin_id=99, ttn="20450123456789"
        )
        self.assertTrue(ok_ship)
        assert shipped is not None
        self.assertEqual(shipped.ttn, "20450123456789")
        self.assertEqual(bot.edit_message_text.await_count, 2)
        client_call = bot.send_message.await_args
        self.assertIn("20450123456789", client_call.kwargs["text"])
        self.assertIn(
            "tracking.novaposhta.ua",
            client_call.kwargs["reply_markup"].inline_keyboard[0][0].url,
        )

        # Client cannot cancel after shipped
        ok_cc, _, _ = await self.order_service.transition_order_status(
            bot, order.id, target_status="cancelled", by_client=True
        )
        self.assertFalse(ok_cc)

        # Deliver
        ok_del, _, delivered = await self.order_service.transition_order_status(
            bot, order.id, target_status="delivered", admin_id=99
        )
        self.assertTrue(ok_del)
        assert delivered is not None
        self.assertEqual(delivered.status, "delivered")

        # Audit log has 4 events: new -> confirmed -> shipped -> delivered
        events = await self.db.get_order_events(order.id)
        self.assertEqual([e.status for e in events], ["new", "confirmed", "shipped", "delivered"])
        self.assertEqual(events[2].note, "20450123456789")


if __name__ == "__main__":
    unittest.main()
