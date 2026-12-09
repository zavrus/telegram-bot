from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database
from bot.handlers.catalog_docs import (
    build_catalog_brands_keyboard,
    is_protocol_item,
    resolve_catalog_preset,
)
from bot.i18n import t
from bot.keyboards import (
    build_channel_intent_keyboard,
    build_welcome_inline_keyboard,
)
from bot.services.ticket_service import TicketService
from bot.services.topics_service import ServiceTopicsManager
from bot.services.verify_service import (
    VerifyService,
    build_price_chooser_keyboard,
    map_brand_to_price_group,
)
from bot.utils import (
    build_album_footer_html,
    detect_post_button_mode,
    parse_start_payload,
)


def _make_settings(db_path: Path) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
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


class CatalogDocsAndTwoPricesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "cat_price.db"
        self.settings = _make_settings(db_path)
        self.db = Database(db_path)
        await self.db.connect()
        self.catalog = Catalog()
        self.ticket_service = TicketService(self.db, self.settings)
        self.verify_service = VerifyService(
            self.db, self.settings, self.catalog, self.ticket_service
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    def test_catalog_presets_and_price_group_mapping(self) -> None:
        self.assertEqual(resolve_catalog_preset("vector_threads"), ("Vector", "Vector — Нитки"))
        self.assertEqual(resolve_catalog_preset("vector_pn"), ("Vector", "Vector — PN"))
        self.assertEqual(resolve_catalog_preset("tbtc_layout"), ("TBTC", "TBTC — Розкладка"))
        self.assertEqual(resolve_catalog_preset("tbtc_protocol"), ("TBTC", "TBTC — Протокол"))
        self.assertEqual(resolve_catalog_preset("pressensa"), ("Pressensa", "Pressensa — Каталог"))
        self.assertEqual(resolve_catalog_preset("korus"), ("Korus", "Korus — Каталог"))
        self.assertEqual(resolve_catalog_preset("all"), ("Загальний", "Загальний каталог Korus Pro"))

        self.assertEqual(map_brand_to_price_group("Korus"), "korus")
        self.assertEqual(map_brand_to_price_group("Vector"), "korus")
        self.assertEqual(map_brand_to_price_group("TBTC"), "korus")
        self.assertEqual(map_brand_to_price_group("Pressensa"), "pressensa")

    async def test_catalog_files_crud_and_keyboard(self) -> None:
        kb_initial = await build_catalog_brands_keyboard(self.db)
        self.assertEqual(len(kb_initial.inline_keyboard), 4)

        await self.db.set_catalog_file(
            slug="vector_threads",
            brand="Vector",
            title="Vector — Нитки",
            file_id="doc_vec_threads",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="vector_pn",
            brand="Vector",
            title="Vector — PN",
            file_id="doc_vec_pn",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="tbtc_layout",
            brand="TBTC",
            title="TBTC — Розкладка",
            file_id="doc_tbtc_layout",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="tbtc_protocol",
            brand="TBTC",
            title="TBTC — Протокол",
            file_id="doc_tbtc_proto",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="pressensa",
            brand="Pressensa",
            title="Pressensa — Каталог",
            file_id="doc_pressensa",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="all",
            brand="Загальний",
            title="Загальний каталог Korus Pro",
            file_id="doc_all",
            updated_by=1,
        )

        self.assertEqual(len(await self.db.list_catalog_files(brand="Vector")), 2)
        self.assertEqual(len(await self.db.list_catalog_files(brand="TBTC")), 2)
        self.assertEqual(len(await self.db.list_catalog_files(brand="Pressensa")), 1)

        kb_with_all = await build_catalog_brands_keyboard(self.db)
        self.assertEqual(len(kb_with_all.inline_keyboard), 5)

        self.assertTrue(await self.db.delete_catalog_file("all"))
        self.assertFalse(await self.db.delete_catalog_file("all"))

    async def test_two_price_lists_strictly_verified_only_and_separated(self) -> None:
        bot = AsyncMock()
        await self.db.set_price(
            brand="korus",
            file_id="pdf_korus_all_except_pressensa",
            caption="Прайс Korus (усі бренди, крім Pressensa)",
            updated_by=1,
        )
        await self.db.set_price(
            brand="pressensa",
            file_id="pdf_pressensa_only",
            caption="Прайс Pressensa",
            updated_by=1,
        )

        # Unverified user -> blocked for ALL price groups!
        await self.db.ensure_user(user_id=9501, full_name="Неверифікований", username=None)
        self.assertFalse(await self.verify_service.send_price_list(bot, 9501, group="korus"))
        self.assertFalse(await self.verify_service.send_price_list(bot, 9501, group="pressensa"))
        self.assertFalse(await self.verify_service.send_price_list(bot, 9501, group="both"))
        bot.send_document.assert_not_awaited()

        # Approve user -> now receives exact requested list
        await self.db.set_user_verify_status(9501, "approved")

        # 1. Request Korus price (everything except Pressensa)
        self.assertTrue(await self.verify_service.send_price_list(bot, 9501, group="korus"))
        bot.send_document.assert_awaited_once()
        self.assertEqual(
            bot.send_document.await_args.kwargs["document"], "pdf_korus_all_except_pressensa"
        )
        text_korus = bot.send_message.await_args.kwargs["text"]
        self.assertIn("Vector", text_korus)
        self.assertIn("Korus", text_korus)
        self.assertIn("TBTC", text_korus)
        self.assertNotIn("Pressensa", text_korus)

        # 2. Request Pressensa price (only Pressensa)
        bot.send_document.reset_mock()
        bot.send_message.reset_mock()
        self.assertTrue(await self.verify_service.send_price_list(bot, 9501, group="pressensa"))
        bot.send_document.assert_awaited_once()
        self.assertEqual(bot.send_document.await_args.kwargs["document"], "pdf_pressensa_only")
        text_pressensa = bot.send_message.await_args.kwargs["text"]
        self.assertIn("Pressensa", text_pressensa)
        self.assertNotIn("Vector", text_pressensa)

        # 3. Request both
        bot.send_document.reset_mock()
        self.assertTrue(await self.verify_service.send_price_list(bot, 9501, group="both"))
        self.assertEqual(bot.send_document.await_count, 2)

        # Price chooser keyboard has 3 buttons (korus, pressensa, both)
        chooser = build_price_chooser_keyboard()
        cb_datas = [b.callback_data for r in chooser.inline_keyboard for b in r]
        self.assertEqual(cb_datas, ["price:get:korus", "price:get:pressensa", "price:get:both"])

    def test_protocol_hashtag_buttons_album_and_deeplinks(self) -> None:
        self.assertEqual(detect_post_button_mode("Новий протокол #tbtc #протокол"), "protocol")
        self.assertEqual(detect_post_button_mode("Procedure guide #vector #protocol"), "protocol")
        self.assertEqual(detect_post_button_mode("#протокол #nobuttons"), "none")

        kb = build_channel_intent_keyboard(
            bot_username="korus_bot",
            post_id=777,
            mode="protocol",
        )
        self.assertIsNotNone(kb)
        buttons = [b for row in kb.inline_keyboard for b in row]
        self.assertEqual([b.text for b in buttons], [t("post.btn_protocol"), t("post.btn_ask")])
        self.assertEqual(buttons[0].url, "https://t.me/korus_bot?start=protocol_777")
        self.assertEqual(buttons[1].url, "https://t.me/korus_bot?start=ask_777")

        album_footer, _ = build_album_footer_html(
            bot_username="korus_bot",
            post_id=777,
            mode="protocol",
        )
        self.assertIn("start=protocol_777", album_footer)
        self.assertIn("start=ask_777", album_footer)
        self.assertIn(t("post.album_protocol"), album_footer)

        p1 = parse_start_payload("protocol_777")
        self.assertEqual(p1.intent, "protocol")
        self.assertEqual(p1.post_id, 777)

        p2 = parse_start_payload("protocol_site_tbtc")
        self.assertEqual(p2.intent, "protocol")
        self.assertEqual(p2.source, "site_tbtc")

    async def test_protocol_presets_and_welcome_inline_keyboard(self) -> None:
        self.assertEqual(resolve_catalog_preset("vector_protocol"), ("Vector", "Vector — Протокол"))
        self.assertEqual(
            resolve_catalog_preset("pressensa_protocol"), ("Pressensa", "Pressensa — Протокол")
        )
        self.assertEqual(resolve_catalog_preset("korus_protocol"), ("Korus", "Korus — Протокол"))

        await self.db.set_catalog_file(
            slug="tbtc_protocol",
            brand="TBTC",
            title="TBTC — Протокол",
            file_id="doc_proto",
            updated_by=1,
        )
        await self.db.set_catalog_file(
            slug="tbtc_layout",
            brand="TBTC",
            title="TBTC — Розкладка",
            file_id="doc_layout",
            updated_by=1,
        )
        items = await self.db.list_catalog_files()
        protocols = [item for item in items if is_protocol_item(item)]
        self.assertEqual([p.slug for p in protocols], ["tbtc_protocol"])

        kb_full = build_welcome_inline_keyboard(orders_enabled=True, verify_enabled=True)
        cbs_full = [b.callback_data for row in kb_full.inline_keyboard for b in row]
        self.assertEqual(
            cbs_full,
            ["quick:order", "quick:catalogs", "quick:protocols", "quick:price", "quick:ask", "quick:work"],
        )

        kb_min = build_welcome_inline_keyboard(orders_enabled=False, verify_enabled=False)
        cbs_min = [b.callback_data for row in kb_min.inline_keyboard for b in row]
        self.assertEqual(cbs_min, ["quick:catalogs", "quick:protocols", "quick:ask", "quick:work"])

    async def test_ensure_pinned_admin_guide_creates_then_edits_in_place(self) -> None:
        topics = ServiceTopicsManager(self.db, self.settings)
        bot = AsyncMock()
        bot.send_message = AsyncMock(side_effect=[SimpleNamespace(message_id=555), SimpleNamespace(message_id=556)])
        bot.edit_message_text = AsyncMock()
        bot.pin_chat_message = AsyncMock()

        # First startup: sends + pins + saves ID
        msg_id = await topics.ensure_pinned_admin_guide(bot, "korus_bot")
        self.assertEqual(msg_id, 555)
        bot.send_message.assert_awaited_once()
        self.assertIn("korus_bot", bot.send_message.await_args.kwargs["text"])
        self.assertIn("#протокол", bot.send_message.await_args.kwargs["text"])
        bot.pin_chat_message.assert_awaited_once_with(
            chat_id=self.settings.admin_group_id,
            message_id=555,
            disable_notification=True,
        )
        self.assertEqual(await self.db.get_setting("admin_guide_msg_id"), "555")

        # Second startup: edits existing message in place, does NOT duplicate
        msg_id_2 = await topics.ensure_pinned_admin_guide(bot, "korus_bot")
        self.assertEqual(msg_id_2, 555)
        self.assertEqual(bot.send_message.await_count, 1)
        bot.edit_message_text.assert_awaited_once()

        # /guide manual refresh (force_resend=True): sends fresh and re-pins
        msg_id_3 = await topics.ensure_pinned_admin_guide(bot, "korus_bot", force_resend=True)
        self.assertEqual(msg_id_3, 556)
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(await self.db.get_setting("admin_guide_msg_id"), "556")


if __name__ == "__main__":
    unittest.main()
