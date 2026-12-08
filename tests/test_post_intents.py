from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.database import Database
from bot.i18n import t
from bot.keyboards import build_channel_intent_keyboard
from bot.utils import (
    build_album_footer_html,
    detect_post_button_mode,
    parse_start_payload,
    render_ticket_card,
)


class PostIntentsTests(unittest.TestCase):
    def test_parse_start_payload_variants(self) -> None:
        p1 = parse_start_payload("order_123")
        self.assertEqual((p1.intent, p1.post_id, p1.source), ("order", 123, None))

        p2 = parse_start_payload("ask_45")
        self.assertEqual((p2.intent, p2.post_id), ("ask", 45))

        p3 = parse_start_payload("price_78")
        self.assertEqual((p3.intent, p3.post_id), ("price", 78))

        p4 = parse_start_payload("contact_99")
        self.assertEqual((p4.intent, p4.post_id), ("contact", 99))

        p5 = parse_start_payload("site_korus")
        self.assertEqual((p5.intent, p5.post_id, p5.source), (None, None, "site_korus"))

        p6 = parse_start_payload("order_site_korus")
        self.assertEqual((p6.intent, p6.post_id, p6.source), ("order", None, "site_korus"))

        p7 = parse_start_payload("p_123456_77")
        self.assertEqual((p7.intent, p7.channel_id, p7.post_id), ("contact", -100123456, 77))

        p8 = parse_start_payload("")
        self.assertIsNone(p8.intent)
        self.assertIsNone(p8.post_id)

    def test_detect_post_button_mode(self) -> None:
        self.assertEqual(detect_post_button_mode("Новий продукт #vector #korus"), "intent")
        self.assertEqual(detect_post_button_mode("Анонс вебінару #Навчання у Києві"), "contact")
        self.assertEqual(detect_post_button_mode("Важливе повідомлення #INFO"), "contact")
        self.assertEqual(detect_post_button_mode("Без кнопок #NoButtons #vector"), "none")
        self.assertEqual(detect_post_button_mode(None), "intent")

    def test_build_channel_intent_keyboard_modes_and_toggles(self) -> None:
        kb3 = build_channel_intent_keyboard(
            bot_username="KorusProBot",
            post_id=501,
            mode="intent",
        )
        self.assertIsNotNone(kb3)
        assert kb3 is not None
        buttons = [b for row in kb3.inline_keyboard for b in row]
        self.assertEqual(len(buttons), 3)
        self.assertEqual(buttons[0].text, t("post.btn_order"))
        self.assertEqual(buttons[0].url, "https://t.me/KorusProBot?start=order_501")
        self.assertEqual(buttons[1].url, "https://t.me/KorusProBot?start=ask_501")
        self.assertEqual(buttons[2].url, "https://t.me/KorusProBot?start=price_501")

        # Disable price button
        kb2 = build_channel_intent_keyboard(
            bot_username="KorusProBot",
            post_id=501,
            mode="intent",
            include_price=False,
        )
        assert kb2 is not None
        self.assertEqual(len([b for row in kb2.inline_keyboard for b in row]), 2)

        # Contact-only mode (#info / #навчання)
        kb_info = build_channel_intent_keyboard(
            bot_username="KorusProBot",
            post_id=502,
            mode="contact",
        )
        assert kb_info is not None
        btns_info = [b for row in kb_info.inline_keyboard for b in row]
        self.assertEqual(len(btns_info), 1)
        self.assertEqual(btns_info[0].text, t("post.btn_contact"))
        self.assertEqual(btns_info[0].url, "https://t.me/KorusProBot?start=contact_502")

        # #nobuttons -> None
        self.assertIsNone(
            build_channel_intent_keyboard(bot_username="KorusProBot", post_id=503, mode="none")
        )

        # Preserves existing buttons & deduplicates
        existing = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Сайт", url="https://koruspro.ua")]]
        )
        kb_merged = build_channel_intent_keyboard(
            bot_username="KorusProBot",
            post_id=504,
            mode="contact",
            existing_markup=existing,
        )
        assert kb_merged is not None
        self.assertEqual(len(kb_merged.inline_keyboard), 2)
        self.assertIsNone(
            build_channel_intent_keyboard(
                bot_username="KorusProBot",
                post_id=504,
                mode="contact",
                existing_markup=kb_merged,
            )
        )

    def test_build_album_footer_html(self) -> None:
        res = build_album_footer_html(bot_username="KorusProBot", post_id=77, mode="intent")
        self.assertIsNotNone(res)
        assert res is not None
        html_str, plain_len = res
        self.assertIn("start=order_77", html_str)
        self.assertIn("start=ask_77", html_str)
        self.assertIn("start=price_77", html_str)
        self.assertIn(" · ", html_str)
        self.assertGreater(plain_len, 10)

        res_info = build_album_footer_html(bot_username="KorusProBot", post_id=78, mode="contact")
        assert res_info is not None
        self.assertIn("start=contact_78", res_info[0])

        self.assertIsNone(
            build_album_footer_html(bot_username="KorusProBot", post_id=79, mode="none")
        )


class IntentTicketCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_intent_stored_and_rendered_in_card(self) -> None:
        await self.db.save_channel_post(
            channel_id=-100777,
            message_id=101,
            channel_username="korus_pro",
            channel_title="Korus Pro",
            preview_text="Vector PN Premium для біоревіталізації",
            has_buttons=True,
        )
        post = await self.db.get_channel_post_by_id(101)
        self.assertIsNotNone(post)

        ticket = await self.db.upsert_user_profile(
            user_id=2001,
            user_full_name="Марія Іваненко",
            user_username="maria_doc",
            source_channel_id=-100777,
            source_post_id=101,
            intent="order",
            source="Канал",
        )
        self.assertEqual(ticket.intent, "order")
        card = render_ticket_card(ticket, post)
        self.assertIn("Намір: Замовлення", card)
        self.assertIn("https://t.me/korus_pro/101", card)

    async def test_clicking_order_button_immediately_creates_topic_and_notifies_new(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from aiogram.filters import CommandObject
        from aiogram.types import User

        from bot.catalog import BrandRegistry, Catalog
        from bot.config import Settings
        from bot.handlers.user import cmd_start
        from bot.services.ticket_service import TicketService
        from bot.services.topics_service import ServiceTopicsManager
        from bot.services.verify_service import VerifyService

        settings = Settings(
            bot_token="123:test",
            admin_group_id=-100999,
            channel_ids=frozenset({-100777}),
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
            database_path=Path(self._tmp.name) / "test.db",
            locale_path=Path("locales/uk.yaml"),
            brands_path=Path("config/brands.yaml"),
            catalog_path=Path("config/catalog.yaml"),
            log_level="INFO",
        )
        await self.db.save_channel_post(
            channel_id=-100777,
            message_id=250,
            channel_username="korus_pro",
            channel_title="Korus Pro",
            preview_text="Vector PN Premium для клінік #vector",
            brand="Vector",
            has_buttons=True,
        )

        topics_svc = ServiceTopicsManager(self.db, settings)
        ticket_svc = TicketService(self.db, settings, topics_service=topics_svc)
        catalog = Catalog()
        verify_svc = VerifyService(self.db, settings, catalog, ticket_svc, topics_svc)

        bot = AsyncMock()
        bot.create_forum_topic.return_value = SimpleNamespace(message_thread_id=888)
        bot.send_message.return_value = SimpleNamespace(message_id=889)

        msg = AsyncMock()
        msg.from_user = User(id=5555, is_bot=False, first_name="Оксана", username="oksana_doc")
        state = AsyncMock()

        await cmd_start(
            message=msg,
            command=CommandObject(prefix="/", command="start", args="order_250"),
            state=state,
            bot=bot,
            settings=settings,
            db=self.db,
            ticket_service=ticket_svc,
            verify_service=verify_svc,
            brand_registry=BrandRegistry(),
            catalog=catalog,
        )

        bot.create_forum_topic.assert_awaited_once()
        ticket = await self.db.get_ticket_by_user(5555)
        self.assertIsNotNone(ticket)
        assert ticket is not None
        self.assertEqual(ticket.topic_id, 888)
        self.assertEqual(ticket.intent, "order")
        self.assertEqual(ticket.brand, "Vector")
        # Both pinned card (thread 888) and 🔔 Нові alert (thread 101) were sent!
        sent_threads = [c.kwargs.get("message_thread_id") for c in bot.send_message.await_args_list]
        self.assertIn(888, sent_threads)
        self.assertIn(101, sent_threads)


if __name__ == "__main__":
    unittest.main()
