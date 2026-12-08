from __future__ import annotations

import gzip
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.config import Settings
from bot.database import Database
from bot.services.backup_service import BackupService
from bot.services.schedule_service import ScheduleService
from bot.services.topics_service import ServiceTopicsManager


def _make_settings(db_path: Path, *, retention: int = 14) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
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
        database_path=db_path,
        locale_path=Path("locales/uk.yaml"),
        brands_path=Path("config/brands.yaml"),
        catalog_path=Path("config/catalog.yaml"),
        log_level="INFO",
        backup_enabled=True,
        backup_time="03:00",
        backup_retention=retention,
    )


class BackupServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "bot.db"
        self.settings = _make_settings(self.db_path, retention=14)
        self.db = Database(self.db_path)
        await self.db.connect()
        self.topics = ServiceTopicsManager(self.db, self.settings)
        self.backup_service = BackupService(self.db, self.settings, self.topics)
        self.scheduler = ScheduleService(
            self.db,
            self.settings,
            self.topics,
            backup_service=self.backup_service,
        )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_creates_valid_gzip_sqlite_snapshot_and_prunes_to_14(self) -> None:
        # Insert real data into DB
        await self.db.upsert_user_profile(
            user_id=777,
            user_full_name="Тест Бекапу",
            user_username="backup_user",
        )

        # Seed 16 older backup files so retention pruning is exercised
        self.backup_service.backup_dir.mkdir(parents=True, exist_ok=True)
        for day in range(1, 17):
            p = self.backup_service.backup_dir / f"bot_2026-11-{day:02d}_030000.db.gz"
            p.write_bytes(b"old")

        bot = AsyncMock()
        bot.send_document.return_value = SimpleNamespace(message_id=999)

        gz_path = await self.backup_service.run_backup(
            bot, now_utc=datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
        )
        self.assertIsNotNone(gz_path)
        assert gz_path is not None
        self.assertTrue(gz_path.exists())

        # Exactly 14 backups remain on disk
        kept = self.backup_service.list_local_backups()
        self.assertEqual(len(kept), 14)
        self.assertEqual(kept[0].name, gz_path.name)

        # Uploaded to ⚙️ Система topic (404)
        bot.send_document.assert_awaited_once()
        self.assertEqual(bot.send_document.await_args.kwargs["message_thread_id"], 404)

        # Decompress and verify SQLite integrity & row presence
        restored_db = Path(self._tmp.name) / "restored.db"
        with gzip.open(gz_path, "rb") as f_in:
            restored_db.write_bytes(f_in.read())
        conn = sqlite3.connect(str(restored_db))
        try:
            row = conn.execute("SELECT user_full_name FROM tickets WHERE user_id = 777").fetchone()
            self.assertEqual(row, ("Тест Бекапу",))
        finally:
            conn.close()

    async def test_daily_schedule_runs_once_per_day_at_0300_kyiv(self) -> None:
        bot = AsyncMock()
        bot.send_document.return_value = SimpleNamespace(message_id=1000)

        # 02:59 Kyiv = 00:59 UTC -> too early
        self.assertFalse(
            await self.scheduler.check_daily_backup_once(
                bot, now_utc=datetime(2026, 12, 8, 0, 59, tzinfo=timezone.utc)
            )
        )

        # 03:00 Kyiv = 01:00 UTC -> runs!
        self.assertTrue(
            await self.scheduler.check_daily_backup_once(
                bot, now_utc=datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
            )
        )

        # 03:05 Kyiv same day -> already ran today, skips!
        self.assertFalse(
            await self.scheduler.check_daily_backup_once(
                bot, now_utc=datetime(2026, 12, 8, 1, 5, tzinfo=timezone.utc)
            )
        )

        # Next day 03:01 Kyiv = 01:01 UTC -> runs again!
        self.assertTrue(
            await self.scheduler.check_daily_backup_once(
                bot, now_utc=datetime(2026, 12, 9, 1, 1, tzinfo=timezone.utc)
            )
        )


if __name__ == "__main__":
    unittest.main()
