from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import aiosqlite

from bot.catalog import BrandRegistry
from bot.database import Database
from bot.utils import render_ticket_card


class BrandDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = BrandRegistry()

    def test_detects_all_configured_brands(self) -> None:
        self.assertEqual(self.registry.detect_brand("Огляд новинки #vector для клінік"), "Vector")
        self.assertEqual(self.registry.detect_brand("Новий філер #KORUS у наявності"), "Korus")
        self.assertEqual(self.registry.detect_brand("Біоревіталізація #Pressensa"), "Pressensa")
        self.assertEqual(self.registry.detect_brand("Хімічний пілінг #tbtc!"), "TBTC")

    def test_missing_brand_returns_none(self) -> None:
        self.assertIsNone(self.registry.detect_brand("Просто анонс без бренду #info"))
        self.assertIsNone(self.registry.detect_brand(None))

    def test_detect_brand_from_source(self) -> None:
        self.assertEqual(self.registry.detect_brand_from_source("site_korus"), "Korus")
        self.assertEqual(self.registry.detect_brand_from_source("site_pressensa"), "Pressensa")
        self.assertEqual(self.registry.detect_brand_from_source("site_tbtc"), "TBTC")
        self.assertIsNone(self.registry.detect_brand_from_source("instagram"))


class PostsTableAndMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "legacy.db"

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    async def test_migrates_legacy_channel_posts_to_posts_without_data_loss(self) -> None:
        # Simulate v1 database before v2 migration
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript(
                """
                CREATE TABLE channel_posts (
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    channel_username TEXT,
                    channel_title TEXT,
                    preview_text TEXT,
                    media_group_id TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (channel_id, message_id)
                );
                INSERT INTO channel_posts VALUES (
                    -100555, 12, 'korus_pro', 'Korus Pro', 'Старий пост', NULL, '2026-12-07T10:00:00+00:00'
                );
                """
            )
            await conn.commit()

        db = Database(self.db_path)
        await db.connect()
        try:
            migrated = await db.get_channel_post(-100555, 12)
            self.assertIsNotNone(migrated)
            assert migrated is not None
            self.assertEqual(migrated.preview_text, "Старий пост")

            await db.save_channel_post(
                channel_id=-100555,
                message_id=13,
                channel_username="korus_pro",
                channel_title="Korus Pro",
                preview_text="Vector PN Premium #vector",
                brand="Vector",
                has_buttons=True,
            )
            new_post = await db.get_channel_post_by_id(13)
            self.assertIsNotNone(new_post)
            assert new_post is not None
            self.assertEqual(new_post.brand, "Vector")

            ticket_with_brand = await db.upsert_user_profile(
                user_id=3001,
                user_full_name="Анна Бондар",
                user_username="anna_b",
                source_channel_id=-100555,
                source_post_id=13,
                intent="order",
                brand=new_post.brand,
            )
            card_with = render_ticket_card(ticket_with_brand, new_post)
            self.assertIn("Бренд: Vector", card_with)

            ticket_no_brand = await db.upsert_user_profile(
                user_id=3002,
                user_full_name="Ігор Мельник",
                user_username=None,
                intent="ask",
                brand=None,
            )
            card_without = render_ticket_card(ticket_no_brand)
            self.assertIn("Бренд: не визначено", card_without)
        finally:
            await db.close()


if __name__ == "__main__":
    unittest.main()
