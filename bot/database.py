from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import aiosqlite

TicketStatus = Literal["new", "in_progress", "direct", "closed"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Ticket:
    user_id: int
    topic_id: int | None
    card_message_id: int | None
    user_full_name: str
    user_username: str | None
    status: TicketStatus
    assigned_admin_id: int | None
    assigned_admin_name: str | None
    assigned_admin_username: str | None
    source_channel_id: int | None
    source_post_id: int | None
    is_banned: bool
    created_at: str
    updated_at: str
    intent: str | None = None
    brand: str | None = None
    source: str | None = None
    first_admin_reply_at: str | None = None
    sla_notified: bool = False
    last_user_message_at: str | None = None


@dataclass
class ChannelPost:
    channel_id: int
    message_id: int
    channel_username: str | None
    channel_title: str | None
    preview_text: str | None
    media_group_id: str | None
    created_at: str
    has_buttons: bool = True
    brand: str | None = None


@dataclass
class AdminContact:
    admin_id: int
    contact_username: str
    display_name: str | None
    updated_at: str


@dataclass
class TicketStats:
    total: int
    new: int
    in_progress: int
    direct: int
    closed: int
    banned: int
    by_admin: list[tuple[str, int]]


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tickets (
    user_id                 INTEGER PRIMARY KEY,
    topic_id                INTEGER UNIQUE,
    card_message_id         INTEGER,
    user_full_name          TEXT NOT NULL,
    user_username           TEXT,
    status                  TEXT NOT NULL DEFAULT 'new',
    assigned_admin_id       INTEGER,
    assigned_admin_name     TEXT,
    assigned_admin_username TEXT,
    source_channel_id       INTEGER,
    source_post_id          INTEGER,
    is_banned               INTEGER NOT NULL DEFAULT 0,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tickets_topic_id ON tickets (topic_id);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets (status);

CREATE TABLE IF NOT EXISTS posts (
    channel_id       INTEGER NOT NULL,
    post_id          INTEGER NOT NULL,
    channel_username TEXT,
    channel_title    TEXT,
    brand            TEXT,
    excerpt          TEXT,
    has_buttons      INTEGER NOT NULL DEFAULT 1,
    media_group_id   TEXT,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (channel_id, post_id)
);

CREATE INDEX IF NOT EXISTS idx_posts_media_group
    ON posts (channel_id, media_group_id);
CREATE INDEX IF NOT EXISTS idx_posts_post_id
    ON posts (post_id);

CREATE TABLE IF NOT EXISTS channel_posts (
    channel_id       INTEGER NOT NULL,
    message_id       INTEGER NOT NULL,
    channel_username TEXT,
    channel_title    TEXT,
    preview_text     TEXT,
    media_group_id   TEXT,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (channel_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_channel_posts_media_group
    ON channel_posts (channel_id, media_group_id);

CREATE TABLE IF NOT EXISTS message_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    user_msg_id INTEGER NOT NULL,
    topic_msg_id INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_message_links_user_msg
    ON message_links (user_id, user_msg_id);
CREATE INDEX IF NOT EXISTS idx_message_links_topic_msg
    ON message_links (user_id, topic_msg_id);

CREATE TABLE IF NOT EXISTS admin_contacts (
    admin_id         INTEGER PRIMARY KEY,
    contact_username TEXT NOT NULL,
    display_name     TEXT,
    updated_at       TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._run_migrations()
        await self._conn.commit()

    async def _get_table_columns(self, table_name: str) -> set[str]:
        async with self.conn.execute(f"PRAGMA table_info({table_name})") as cursor:
            rows = await cursor.fetchall()
        return {str(row["name"]) for row in rows}

    async def _ensure_column(self, table_name: str, col_name: str, col_def: str) -> None:
        cols = await self._get_table_columns(table_name)
        if col_name not in cols:
            await self.conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")

    async def _run_migrations(self) -> None:
        await self._ensure_column("tickets", "intent", "TEXT")
        await self._ensure_column("tickets", "brand", "TEXT")
        await self._ensure_column("tickets", "source", "TEXT")
        await self._ensure_column("tickets", "first_admin_reply_at", "TEXT")
        await self._ensure_column("tickets", "sla_notified", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("tickets", "last_user_message_at", "TEXT")
        await self._ensure_column("channel_posts", "has_buttons", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("channel_posts", "brand", "TEXT")
        # Backfill legacy channel_posts into posts without overwriting newer entries
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO posts (
                channel_id, post_id, channel_username, channel_title,
                brand, excerpt, has_buttons, media_group_id, created_at
            )
            SELECT
                channel_id, message_id, channel_username, channel_title,
                brand, preview_text, has_buttons, media_group_id, created_at
            FROM channel_posts
            """
        )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call connect() first.")
        return self._conn

    @staticmethod
    def _row_to_ticket(row: aiosqlite.Row) -> Ticket:
        keys = set(row.keys())
        return Ticket(
            user_id=row["user_id"],
            topic_id=row["topic_id"],
            card_message_id=row["card_message_id"],
            user_full_name=row["user_full_name"],
            user_username=row["user_username"],
            status=row["status"],
            assigned_admin_id=row["assigned_admin_id"],
            assigned_admin_name=row["assigned_admin_name"],
            assigned_admin_username=row["assigned_admin_username"],
            source_channel_id=row["source_channel_id"],
            source_post_id=row["source_post_id"],
            is_banned=bool(row["is_banned"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            intent=row["intent"] if "intent" in keys else None,
            brand=row["brand"] if "brand" in keys else None,
            source=row["source"] if "source" in keys else None,
            first_admin_reply_at=row["first_admin_reply_at"] if "first_admin_reply_at" in keys else None,
            sla_notified=bool(row["sla_notified"]) if "sla_notified" in keys else False,
            last_user_message_at=row["last_user_message_at"] if "last_user_message_at" in keys else None,
        )

    async def get_ticket_by_user(self, user_id: int) -> Ticket | None:
        async with self.conn.execute(
            "SELECT * FROM tickets WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_ticket(row) if row else None

    async def get_ticket_by_topic(self, topic_id: int) -> Ticket | None:
        async with self.conn.execute(
            "SELECT * FROM tickets WHERE topic_id = ?", (topic_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_ticket(row) if row else None

    async def upsert_user_profile(
        self,
        *,
        user_id: int,
        user_full_name: str,
        user_username: str | None,
        source_channel_id: int | None = None,
        source_post_id: int | None = None,
        intent: str | None = None,
        brand: str | None = None,
        source: str | None = None,
    ) -> Ticket:
        now = _utc_now_iso()
        existing = await self.get_ticket_by_user(user_id)
        if existing is None:
            await self.conn.execute(
                """
                INSERT INTO tickets (
                    user_id, topic_id, card_message_id, user_full_name, user_username,
                    status, source_channel_id, source_post_id, intent, brand, source,
                    is_banned, created_at, updated_at
                )
                VALUES (?, NULL, NULL, ?, ?, 'new', ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    user_id,
                    user_full_name,
                    user_username,
                    source_channel_id,
                    source_post_id,
                    intent,
                    brand,
                    source,
                    now,
                    now,
                ),
            )
        else:
            new_src_channel = (
                source_channel_id if source_channel_id is not None else existing.source_channel_id
            )
            new_src_post = (
                source_post_id if source_post_id is not None else existing.source_post_id
            )
            new_intent = intent if intent is not None else existing.intent
            new_brand = brand if brand is not None else existing.brand
            new_source = source if source is not None else existing.source
            await self.conn.execute(
                """
                UPDATE tickets
                SET user_full_name = ?,
                    user_username = ?,
                    source_channel_id = ?,
                    source_post_id = ?,
                    intent = ?,
                    brand = ?,
                    source = ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (
                    user_full_name,
                    user_username,
                    new_src_channel,
                    new_src_post,
                    new_intent,
                    new_brand,
                    new_source,
                    now,
                    user_id,
                ),
            )
        await self.conn.commit()
        ticket = await self.get_ticket_by_user(user_id)
        assert ticket is not None
        return ticket

    async def set_ticket_topic(
        self,
        user_id: int,
        topic_id: int,
        card_message_id: int | None = None,
    ) -> Ticket:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            UPDATE tickets
            SET topic_id = ?,
                card_message_id = ?,
                updated_at = ?
            WHERE user_id = ?
            """,
            (topic_id, card_message_id, now, user_id),
        )
        await self.conn.commit()
        ticket = await self.get_ticket_by_user(user_id)
        assert ticket is not None
        return ticket

    async def set_card_message_id(self, user_id: int, card_message_id: int) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            "UPDATE tickets SET card_message_id = ?, updated_at = ? WHERE user_id = ?",
            (card_message_id, now, user_id),
        )
        await self.conn.commit()

    async def update_ticket_status(
        self,
        user_id: int,
        *,
        status: TicketStatus,
        assigned_admin_id: int | None = None,
        assigned_admin_name: str | None = None,
        assigned_admin_username: str | None = None,
        keep_assignee: bool = False,
    ) -> Ticket:
        now = _utc_now_iso()
        if keep_assignee:
            await self.conn.execute(
                "UPDATE tickets SET status = ?, updated_at = ? WHERE user_id = ?",
                (status, now, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE tickets
                SET status = ?,
                    assigned_admin_id = ?,
                    assigned_admin_name = ?,
                    assigned_admin_username = ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (
                    status,
                    assigned_admin_id,
                    assigned_admin_name,
                    assigned_admin_username,
                    now,
                    user_id,
                ),
            )
        await self.conn.commit()
        ticket = await self.get_ticket_by_user(user_id)
        assert ticket is not None
        return ticket

    async def set_banned(self, user_id: int, is_banned: bool) -> Ticket:
        now = _utc_now_iso()
        await self.conn.execute(
            "UPDATE tickets SET is_banned = ?, updated_at = ? WHERE user_id = ?",
            (1 if is_banned else 0, now, user_id),
        )
        await self.conn.commit()
        ticket = await self.get_ticket_by_user(user_id)
        assert ticket is not None
        return ticket

    # --- Channel Posts ---

    async def save_channel_post(
        self,
        *,
        channel_id: int,
        message_id: int,
        channel_username: str | None,
        channel_title: str | None,
        preview_text: str | None,
        media_group_id: str | None = None,
        has_buttons: bool = True,
        brand: str | None = None,
    ) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT OR REPLACE INTO posts (
                channel_id, post_id, channel_username, channel_title,
                brand, excerpt, has_buttons, media_group_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel_id,
                message_id,
                channel_username,
                channel_title,
                brand,
                preview_text,
                1 if has_buttons else 0,
                media_group_id,
                now,
            ),
        )
        await self.conn.commit()

    async def is_media_group_processed(self, channel_id: int, media_group_id: str) -> bool:
        async with self.conn.execute(
            """
            SELECT 1 FROM posts
            WHERE channel_id = ? AND media_group_id = ?
            LIMIT 1
            """,
            (channel_id, media_group_id),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    @staticmethod
    def _row_to_post(row: aiosqlite.Row) -> ChannelPost:
        keys = set(row.keys())
        return ChannelPost(
            channel_id=row["channel_id"],
            message_id=row["post_id"],
            channel_username=row["channel_username"],
            channel_title=row["channel_title"],
            preview_text=row["excerpt"],
            media_group_id=row["media_group_id"],
            created_at=row["created_at"],
            has_buttons=bool(row["has_buttons"]) if "has_buttons" in keys else True,
            brand=row["brand"] if "brand" in keys else None,
        )

    async def get_channel_post(self, channel_id: int, message_id: int) -> ChannelPost | None:
        async with self.conn.execute(
            """
            SELECT * FROM posts
            WHERE channel_id = ? AND post_id = ?
            """,
            (channel_id, message_id),
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_post(row) if row else None

    async def get_channel_post_by_id(
        self, message_id: int, preferred_channel_id: int | None = None
    ) -> ChannelPost | None:
        if preferred_channel_id is not None:
            post = await self.get_channel_post(preferred_channel_id, message_id)
            if post is not None:
                return post
        async with self.conn.execute(
            """
            SELECT * FROM posts
            WHERE post_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (message_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_post(row) if row else None

    # --- Message reply mapping ---

    async def save_message_link(
        self,
        *,
        user_id: int,
        user_msg_id: int,
        topic_msg_id: int,
    ) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO message_links (user_id, user_msg_id, topic_msg_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, user_msg_id, topic_msg_id, now),
        )
        await self.conn.commit()

    async def find_topic_msg_id(self, user_id: int, user_msg_id: int) -> int | None:
        async with self.conn.execute(
            """
            SELECT topic_msg_id FROM message_links
            WHERE user_id = ? AND user_msg_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (user_id, user_msg_id),
        ) as cursor:
            row = await cursor.fetchone()
        return int(row["topic_msg_id"]) if row else None

    async def find_user_msg_id(self, user_id: int, topic_msg_id: int) -> int | None:
        async with self.conn.execute(
            """
            SELECT user_msg_id FROM message_links
            WHERE user_id = ? AND topic_msg_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (user_id, topic_msg_id),
        ) as cursor:
            row = await cursor.fetchone()
        return int(row["user_msg_id"]) if row else None

    # --- Admin custom contact handles ---

    async def set_admin_contact(
        self,
        *,
        admin_id: int,
        contact_username: str,
        display_name: str | None = None,
    ) -> AdminContact:
        clean = contact_username.strip().lstrip("@")
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO admin_contacts (admin_id, contact_username, display_name, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(admin_id) DO UPDATE SET
                contact_username = excluded.contact_username,
                display_name = excluded.display_name,
                updated_at = excluded.updated_at
            """,
            (admin_id, clean, display_name, now),
        )
        await self.conn.commit()
        return AdminContact(
            admin_id=admin_id,
            contact_username=clean,
            display_name=display_name,
            updated_at=now,
        )

    async def clear_admin_contact(self, admin_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM admin_contacts WHERE admin_id = ?", (admin_id,)
        )
        await self.conn.commit()

    async def get_admin_contact(self, admin_id: int) -> AdminContact | None:
        async with self.conn.execute(
            "SELECT * FROM admin_contacts WHERE admin_id = ?", (admin_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return None
        return AdminContact(
            admin_id=row["admin_id"],
            contact_username=row["contact_username"],
            display_name=row["display_name"],
            updated_at=row["updated_at"],
        )

    # --- Statistics ---

    async def get_stats(self) -> TicketStats:
        async with self.conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'new' THEN 1 ELSE 0 END) AS new_cnt,
                SUM(CASE WHEN status = 'in_progress' THEN 1 ELSE 0 END) AS in_progress_cnt,
                SUM(CASE WHEN status = 'direct' THEN 1 ELSE 0 END) AS direct_cnt,
                SUM(CASE WHEN status = 'closed' THEN 1 ELSE 0 END) AS closed_cnt,
                SUM(CASE WHEN is_banned = 1 THEN 1 ELSE 0 END) AS banned_cnt
            FROM tickets
            WHERE topic_id IS NOT NULL
            """
        ) as cursor:
            row = await cursor.fetchone()

        async with self.conn.execute(
            """
            SELECT
                COALESCE(
                    CASE
                        WHEN assigned_admin_username IS NOT NULL AND assigned_admin_username != ''
                        THEN '@' || assigned_admin_username
                        ELSE assigned_admin_name
                    END,
                    '—'
                ) AS admin_label,
                COUNT(*) AS cnt
            FROM tickets
            WHERE topic_id IS NOT NULL AND assigned_admin_id IS NOT NULL AND status IN ('in_progress', 'direct')
            GROUP BY assigned_admin_id
            ORDER BY cnt DESC
            LIMIT 15
            """
        ) as cursor:
            admin_rows = await cursor.fetchall()

        return TicketStats(
            total=int(row["total"] or 0),
            new=int(row["new_cnt"] or 0),
            in_progress=int(row["in_progress_cnt"] or 0),
            direct=int(row["direct_cnt"] or 0),
            closed=int(row["closed_cnt"] or 0),
            banned=int(row["banned_cnt"] or 0),
            by_admin=[(str(r["admin_label"]), int(r["cnt"])) for r in admin_rows],
        )
