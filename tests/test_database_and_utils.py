from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.database import Database
from bot.keyboards import TicketAction, build_channel_contact_keyboard, build_ticket_card_keyboard
from bot.utils import (
    build_bot_deep_link,
    build_post_link,
    build_topic_name,
    decode_start_payload,
    encode_start_payload,
    is_internal_note,
    is_valid_telegram_username,
    render_ticket_card,
)


class UtilsAndKeyboardsTests(unittest.TestCase):
    def test_start_payload_roundtrip(self) -> None:
        payload = encode_start_payload(-1001987654321, 456)
        self.assertEqual(payload, "p_1987654321_456")
        self.assertLessEqual(len(payload), 64)
        self.assertEqual(decode_start_payload(payload), (-1001987654321, 456))
        self.assertIsNone(decode_start_payload("invalid"))
        self.assertIsNone(decode_start_payload(None))

    def test_post_links(self) -> None:
        self.assertEqual(
            build_post_link(-1001234567890, 42, "my_channel"),
            "https://t.me/my_channel/42",
        )
        self.assertEqual(
            build_post_link(-1001234567890, 42, None),
            "https://t.me/c/1234567890/42",
        )

    def test_topic_name_limits(self) -> None:
        long_name = "А" * 200
        topic_name = build_topic_name(
            full_name=long_name,
            username="longuser",
            user_id=12345,
            status="in_progress",
        )
        self.assertLessEqual(len(topic_name), 128)
        self.assertTrue(topic_name.startswith("🛠 "))

    def test_internal_notes_detection(self) -> None:
        self.assertTrue(is_internal_note("# обсудим внутри"))
        self.assertTrue(is_internal_note("  ! заметка"))
        self.assertFalse(is_internal_note("обычный ответ пользователю"))
        self.assertFalse(is_internal_note(None))

    def test_username_validation(self) -> None:
        self.assertTrue(is_valid_telegram_username("@valid_user_1"))
        self.assertTrue(is_valid_telegram_username("manager_bot"))
        self.assertFalse(is_valid_telegram_username("@1bad"))
        self.assertFalse(is_valid_telegram_username("ab"))

    def test_channel_keyboard_preserves_existing_and_deduplicates(self) -> None:
        existing = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Наш сайт", url="https://example.com")]
            ]
        )
        updated = build_channel_contact_keyboard(
            bot_username="MySupportBot",
            channel_id=-1001234567890,
            message_id=77,
            button_text="📩 Связаться",
            existing_markup=existing,
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(len(updated.inline_keyboard), 2)
        self.assertEqual(
            updated.inline_keyboard[1][0].url,
            build_bot_deep_link("MySupportBot", -1001234567890, 77),
        )

        # Second call on already-signed markup returns None
        duplicate = build_channel_contact_keyboard(
            bot_username="MySupportBot",
            channel_id=-1001234567890,
            message_id=77,
            button_text="📩 Связаться",
            existing_markup=updated,
        )
        self.assertIsNone(duplicate)


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_ticket_lifecycle_and_stats(self) -> None:
        await self.db.save_channel_post(
            channel_id=-100999888,
            message_id=15,
            channel_username="news_ch",
            channel_title="Новости",
            preview_text="Важное объявление для подписчиков",
            media_group_id=None,
        )
        post = await self.db.get_channel_post(-100999888, 15)
        self.assertIsNotNone(post)

        ticket = await self.db.upsert_user_profile(
            user_id=1001,
            user_full_name="Иван Петров",
            user_username="ivan_p",
            source_channel_id=-100999888,
            source_post_id=15,
        )
        self.assertEqual(ticket.status, "new")
        self.assertIsNone(ticket.topic_id)

        ticket = await self.db.set_ticket_topic(1001, topic_id=555, card_message_id=556)
        found = await self.db.get_ticket_by_topic(555)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found.user_id, 1001)

        card_html = render_ticket_card(found, post)
        self.assertIn("Иван Петров", card_html)
        self.assertIn("https://t.me/news_ch/15", card_html)

        kb = build_ticket_card_keyboard(found)
        packed = kb.inline_keyboard[0][0].callback_data
        self.assertIsNotNone(packed)
        assert packed is not None
        unpacked = TicketAction.unpack(packed)
        self.assertEqual(unpacked.action, "claim")
        self.assertEqual(unpacked.user_id, 1001)

        ticket = await self.db.update_ticket_status(
            1001,
            status="in_progress",
            assigned_admin_id=9001,
            assigned_admin_name="Анна",
            assigned_admin_username="anna_admin",
        )
        self.assertEqual(ticket.status, "in_progress")

        await self.db.save_message_link(user_id=1001, user_msg_id=10, topic_msg_id=200)
        self.assertEqual(await self.db.find_topic_msg_id(1001, 10), 200)
        self.assertEqual(await self.db.find_user_msg_id(1001, 200), 10)

        await self.db.set_admin_contact(admin_id=9001, contact_username="@work_anna")
        contact = await self.db.get_admin_contact(9001)
        self.assertIsNotNone(contact)
        assert contact is not None
        self.assertEqual(contact.contact_username, "work_anna")

        stats = await self.db.get_stats()
        self.assertEqual(stats.total, 1)
        self.assertEqual(stats.in_progress, 1)
        self.assertEqual(stats.by_admin, [("@anna_admin", 1)])


if __name__ == "__main__":
    unittest.main()
