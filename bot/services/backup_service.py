from __future__ import annotations

import asyncio
import gzip
import json
import logging
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import FSInputFile

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.services.topics_service import ServiceTopicsManager

logger = logging.getLogger(__name__)


def _create_gzip_snapshot(src_db: Path, dest_gz: Path) -> Path:
    """Create a WAL-safe SQLite snapshot using sqlite3.backup() and compress it to .db.gz."""
    dest_gz.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = dest_gz.with_suffix("")  # remove .gz -> .db
    src_conn = sqlite3.connect(str(src_db))
    dst_conn = sqlite3.connect(str(tmp_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    try:
        with tmp_db.open("rb") as f_in, gzip.open(dest_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
    finally:
        tmp_db.unlink(missing_ok=True)

    return dest_gz


class BackupService:
    """Creates daily compressed SQLite backups, sends them to ⚙️ Система, and retains last N."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        topics_service: ServiceTopicsManager,
        *,
        backup_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.topics_service = topics_service
        self.backup_dir = backup_dir or (settings.database_path.parent / "backups")
        self._tz = ZoneInfo(settings.timezone)

    def list_local_backups(self) -> list[Path]:
        if not self.backup_dir.exists():
            return []
        return sorted(
            self.backup_dir.glob("bot_*.db.gz"),
            key=lambda p: p.name,
            reverse=True,
        )

    def prune_local_backups(self, retention: int | None = None) -> list[Path]:
        keep = max(1, retention if retention is not None else self.settings.backup_retention)
        backups = self.list_local_backups()
        removed: list[Path] = []
        for old_path in backups[keep:]:
            try:
                old_path.unlink(missing_ok=True)
                removed.append(old_path)
            except OSError as exc:
                logger.warning("Could not delete old backup %s: %s", old_path, exc)
        return removed

    async def create_backup_file(self, *, now_utc: datetime | None = None) -> Path:
        now = now_utc or datetime.now(timezone.utc)
        local_dt = now.astimezone(self._tz)
        stamp = local_dt.strftime("%Y-%m-%d_%H%M%S")
        dest_gz = self.backup_dir / f"bot_{stamp}.db.gz"
        await asyncio.to_thread(_create_gzip_snapshot, self.settings.database_path, dest_gz)
        self.prune_local_backups()
        return dest_gz

    async def _prune_telegram_backup_messages(self, bot: Bot, new_msg_id: int) -> None:
        keep = max(1, self.settings.backup_retention)
        raw = await self.db.get_setting("backup_msg_ids")
        ids: list[int] = []
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    ids = [int(x) for x in parsed]
            except (json.JSONDecodeError, ValueError):
                ids = []
        ids.append(new_msg_id)
        to_delete = ids[:-keep] if len(ids) > keep else []
        kept_ids = ids[-keep:]
        for old_id in to_delete:
            try:
                await bot.delete_message(chat_id=self.settings.admin_group_id, message_id=old_id)
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
        await self.db.set_setting("backup_msg_ids", json.dumps(kept_ids))

    async def run_backup(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
    ) -> Path | None:
        """Create compressed backup, prune old files, and send to ⚙️ Система topic."""
        if not self.settings.database_path.exists():
            logger.warning("Database file %s does not exist; skipping backup.", self.settings.database_path)
            return None

        now = now_utc or datetime.now(timezone.utc)
        local_dt = now.astimezone(self._tz)
        dest_gz = await self.create_backup_file(now_utc=now)
        size_kb = dest_gz.stat().st_size / 1024.0
        kept = len(self.list_local_backups())

        system_topic_id = await self.topics_service.get_topic_id(bot, "system")
        if system_topic_id is not None:
            caption = t(
                "system.backup_caption",
                date=local_dt.strftime("%Y-%m-%d %H:%M"),
                size_kb=size_kb,
                kept=kept,
            )
            try:
                sent = await bot.send_document(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=system_topic_id,
                    document=FSInputFile(dest_gz),
                    caption=caption,
                )
                await self._prune_telegram_backup_messages(bot, sent.message_id)
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.warning("Could not upload backup %s to ⚙️ Система: %s", dest_gz.name, exc)

        logger.info("Database backup completed: %s (%.1f KB)", dest_gz.name, size_kb)
        return dest_gz
