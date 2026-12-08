from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram.fsm.storage.base import StorageKey

from bot.catalog import Catalog
from bot.database import Database
from bot.fsm_storage import SQLiteFSMStorage
from bot.services.order_service import format_order_summary
from bot.utils import normalize_ua_phone


class PhoneAndCatalogTests(unittest.TestCase):
    def test_phone_validation_and_normalization(self) -> None:
        self.assertEqual(normalize_ua_phone("+380671234567"), "+380671234567")
        self.assertEqual(normalize_ua_phone("+38 (067) 123-45-67"), "+380671234567")
        self.assertEqual(normalize_ua_phone("380931112233"), "+380931112233")
        self.assertEqual(normalize_ua_phone("050 987 65 43"), "+380509876543")
        self.assertIsNone(normalize_ua_phone("+79991234567"))
        self.assertIsNone(normalize_ua_phone("12345"))
        self.assertIsNone(normalize_ua_phone("abc"))
        self.assertIsNone(normalize_ua_phone(None))

    def test_catalog_loads_and_matches_post_product(self) -> None:
        catalog = Catalog()
        brands = catalog.list_brands()
        self.assertIn("Vector", brands)
        self.assertIn("Korus", brands)
        self.assertIn("Pressensa", brands)
        self.assertIn("TBTC", brands)

        matched = catalog.match_product_in_text("Нова поставка Vector PN Premium вже в Україні #vector", brand="Vector")
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched.code, "vector_pn_premium")

    def test_order_summary_hides_prices_for_unverified(self) -> None:
        catalog = Catalog()
        draft = {
            "product_code": "vector_pn_premium",
            "product_name": "Vector PN Premium",
            "qty": 2,
            "recipient": "Олена Шевченко",
            "phone": "+380671234567",
            "delivery": "Київ, НП №45",
            "payment": "invoice",
            "comment": "Терміново",
        }
        unverified_summary = format_order_summary(draft, is_verified=False, catalog=catalog)
        self.assertNotIn("6 400", unverified_summary)
        self.assertIn("верифікації", unverified_summary)

        verified_summary = format_order_summary(draft, is_verified=True, catalog=catalog)
        self.assertIn("6 400 грн", verified_summary)


class SQLiteFSMAndOrdersTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "orders.db"
        self.db = Database(self.db_path)
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_fsm_persists_across_restart_and_expires_after_24h(self) -> None:
        key = StorageKey(bot_id=1, chat_id=500, user_id=500)
        storage = SQLiteFSMStorage(self.db, ttl_hours=24)
        await storage.set_state(key, "OrderStates:enter_phone")
        await storage.set_data(key, {"product_name": "Vector PN Premium", "qty": 3})

        # Simulate bot restart (new Database + SQLiteFSMStorage instances on same file)
        await self.db.close()
        self.db = Database(self.db_path)
        await self.db.connect()
        restarted_storage = SQLiteFSMStorage(self.db, ttl_hours=24)

        self.assertEqual(await restarted_storage.get_state(key), "OrderStates:enter_phone")
        self.assertEqual(
            await restarted_storage.get_data(key),
            {"product_name": "Vector PN Premium", "qty": 3},
        )

        # Backdate row by 25 hours -> must expire cleanly
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(timespec="seconds")
        await self.db.upsert_fsm_row("1:500:500", "OrderStates:enter_phone", '{"qty": 3}', updated_at=old_ts)
        self.assertIsNone(await restarted_storage.get_state(key))
        self.assertEqual(await restarted_storage.get_data(key), {})

    async def test_order_numbering_and_reuse_defaults(self) -> None:
        await self.db.save_user_order_defaults(
            700,
            phone="+380671112233",
            last_recipient="Ірина Кравченко",
            last_delivery="Львів, НП №12",
        )
        profile = await self.db.get_user(700)
        self.assertIsNotNone(profile)
        assert profile is not None
        self.assertEqual(profile.phone, "+380671112233")
        self.assertEqual(profile.last_recipient, "Ірина Кравченко")
        self.assertEqual(profile.last_delivery, "Львів, НП №12")

        o1 = await self.db.create_order(
            user_id=700,
            post_id=55,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Ірина Кравченко",
            phone="+380671112233",
            delivery="Львів, НП №12",
            payment="cod",
            comment=None,
        )
        o2 = await self.db.create_order(
            user_id=700,
            post_id=None,
            brand="Korus",
            product="Korus Filler Soft 1 ml",
            qty=1,
            recipient="Ірина Кравченко",
            phone="+380671112233",
            delivery="Львів, НП №12",
            payment="invoice",
            comment="Оплата завтра",
        )
        self.assertEqual(o1.id, "K-0001")
        self.assertEqual(o2.id, "K-0002")
        self.assertEqual(o1.status, "new")

        events = await self.db.get_order_events("K-0001")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].status, "new")


if __name__ == "__main__":
    unittest.main()
