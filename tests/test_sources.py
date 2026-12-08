from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bot.catalog import BrandRegistry
from bot.database import Database
from bot.utils import format_source_label, parse_start_payload, render_ticket_card


class SourceTagTests(unittest.TestCase):
    def test_parse_source_and_combined_intent_links(self) -> None:
        registry = BrandRegistry()

        for payload, exp_intent, exp_source, exp_brand in (
            ("site_korus", None, "site_korus", "Korus"),
            ("site_pressensa", None, "site_pressensa", "Pressensa"),
            ("site_tbtc", None, "site_tbtc", "TBTC"),
            ("order_site_korus", "order", "site_korus", "Korus"),
            ("ask_site_pressensa", "ask", "site_pressensa", "Pressensa"),
            ("price_site_tbtc", "price", "site_tbtc", "TBTC"),
            ("contact_site_vector", "contact", "site_vector", "Vector"),
            ("ig_korus", None, "ig_korus", "Korus"),
        ):
            parsed = parse_start_payload(payload)
            self.assertEqual(parsed.intent, exp_intent, payload)
            self.assertEqual(parsed.source, exp_source, payload)
            self.assertIsNone(parsed.post_id, payload)
            self.assertEqual(registry.detect_brand_from_source(parsed.source), exp_brand, payload)

    def test_format_source_label(self) -> None:
        self.assertEqual(format_source_label("site_korus"), "Сайт (Korus)")
        self.assertEqual(format_source_label("site_pressensa"), "Сайт (Pressensa)")
        self.assertEqual(format_source_label("site_tbtc"), "Сайт (TBTC)")
        self.assertEqual(format_source_label("ig_promo"), "Instagram (promo)")
        self.assertEqual(format_source_label(None, has_post=True), "Канал")
        self.assertEqual(format_source_label(None, has_post=False), "Прямий перехід")


class SourceCardPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "src.db")
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_source_and_brand_render_in_ticket_card(self) -> None:
        ticket = await self.db.upsert_user_profile(
            user_id=7101,
            user_full_name="Катерина Зінченко",
            user_username="katya_z",
            intent="order",
            brand="Korus",
            source="site_korus",
        )
        card = render_ticket_card(ticket)
        self.assertIn("Намір: Замовлення", card)
        self.assertIn("Бренд: Korus", card)
        self.assertIn("Джерело: Сайт (Korus)", card)


if __name__ == "__main__":
    unittest.main()
