from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot.database import Database


class PostStatsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "post_stats.db")
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_top_posts_stats_7_and_30_days_with_conversion(self) -> None:
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        ts_2d = (now - timedelta(days=2)).isoformat(timespec="seconds")
        ts_15d = (now - timedelta(days=15)).isoformat(timespec="seconds")
        ts_45d = (now - timedelta(days=45)).isoformat(timespec="seconds")

        # Save metadata for 3 posts
        await self.db.save_channel_post(
            channel_id=-100100,
            message_id=10,
            channel_username="korus_pro",
            channel_title="Korus Pro",
            preview_text="Vector PN Premium #vector",
            brand="Vector",
        )
        await self.db.save_channel_post(
            channel_id=-100100,
            message_id=20,
            channel_username="korus_pro",
            channel_title="Korus Pro",
            preview_text="Korus Filler Deep #korus",
            brand="Korus",
        )
        await self.db.save_channel_post(
            channel_id=-100100,
            message_id=30,
            channel_username="korus_pro",
            channel_title="Korus Pro",
            preview_text="Old TBTC post #tbtc",
            brand="TBTC",
        )

        # Post #10 (2 days ago): 4 unique users inquired (user 1 clicked twice -> still 1 unique), 2 active orders + 1 cancelled
        for uid in (1, 1, 2, 3, 4):
            await self.db.record_post_inquiry(
                channel_id=-100100, post_id=10, user_id=uid, intent="order", created_at=ts_2d
            )
        o1 = await self.db.create_order(
            user_id=1, post_id=10, brand="Vector", product="Vector PN Premium",
            qty=1, recipient="А", phone="+380671111111", delivery="Київ", payment="cod"
        )
        o2 = await self.db.create_order(
            user_id=2, post_id=10, brand="Vector", product="Vector PN Premium",
            qty=2, recipient="Б", phone="+380672222222", delivery="Київ", payment="cod"
        )
        o3 = await self.db.create_order(
            user_id=3, post_id=10, brand="Vector", product="Vector PN Premium",
            qty=1, recipient="В", phone="+380673333333", delivery="Київ", payment="cod"
        )
        await self.db.update_order_status(o3.id, status="cancelled", admin_id=1)
        for oid in (o1.id, o2.id, o3.id):
            await self.db.conn.execute("UPDATE orders SET created_at = ? WHERE id = ?", (ts_2d, oid))

        # Post #20 (15 days ago): 2 inquiries, 1 order
        for uid in (10, 11):
            await self.db.record_post_inquiry(
                channel_id=-100100, post_id=20, user_id=uid, intent="ask", created_at=ts_15d
            )
        o4 = await self.db.create_order(
            user_id=10, post_id=20, brand="Korus", product="Korus Filler Deep 1 ml",
            qty=1, recipient="Г", phone="+380674444444", delivery="Львів", payment="invoice"
        )
        await self.db.conn.execute("UPDATE orders SET created_at = ? WHERE id = ?", (ts_15d, o4.id))

        # Post #30 (45 days ago -> outside both 7d and 30d windows)
        await self.db.record_post_inquiry(
            channel_id=-100100, post_id=30, user_id=20, intent="price", created_at=ts_45d
        )
        await self.db.conn.commit()

        top7 = await self.db.get_top_posts_stats(days=7, limit=10, now_utc=now)
        self.assertEqual([r.post_id for r in top7], [10])
        self.assertEqual(top7[0].inquiries, 4)
        self.assertEqual(top7[0].orders, 2)
        self.assertEqual(top7[0].conversion_pct, 50.0)
        self.assertEqual(top7[0].brand, "Vector")

        top30 = await self.db.get_top_posts_stats(days=30, limit=10, now_utc=now)
        self.assertEqual([r.post_id for r in top30], [10, 20])
        self.assertEqual(top30[1].inquiries, 2)
        self.assertEqual(top30[1].orders, 1)
        self.assertEqual(top30[1].conversion_pct, 50.0)


if __name__ == "__main__":
    unittest.main()
