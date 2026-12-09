from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import aiosqlite

TicketStatus = Literal["new", "in_progress", "direct", "closed"]
OrderStatus = Literal["new", "confirmed", "shipped", "delivered", "cancelled"]
VerifyStatus = Literal["none", "pending", "approved", "rejected"]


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
    last_user_text: str | None = None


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
    orders_total: int = 0
    orders_new: int = 0


@dataclass
class UserProfile:
    user_id: int
    full_name: str
    username: str | None
    phone: str | None
    role: str | None
    city: str | None
    verify_status: VerifyStatus
    verify_doc_file_id: str | None
    verify_card_msg_id: int | None
    source: str | None
    last_recipient: str | None
    last_delivery: str | None
    last_offhours_reply_at: str | None
    broadcast_opt_out: bool
    created_at: str
    updated_at: str


@dataclass
class Order:
    id: str
    user_id: int
    post_id: int | None
    brand: str | None
    product: str
    qty: int
    recipient: str
    phone: str
    delivery: str
    payment: str
    comment: str | None
    status: OrderStatus
    ttn: str | None
    card_msg_ids: dict[str, int] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    delivered_at: str | None = None
    case_requested_at: str | None = None
    reorder_reminded_at: str | None = None


@dataclass
class OrderEvent:
    id: int
    order_id: str
    status: str
    admin_id: int | None
    note: str | None
    at: str


@dataclass
class PriceItem:
    brand: str
    file_id: str | None
    caption: str | None
    updated_by: int | None
    updated_at: str


@dataclass
class PostStat:
    post_id: int
    channel_id: int | None
    channel_username: str | None
    brand: str | None
    excerpt: str | None
    inquiries: int
    orders: int

    @property
    def conversion_pct(self) -> float:
        if self.inquiries > 0:
            return round((self.orders / self.inquiries) * 100.0, 1)
        return 100.0 if self.orders > 0 else 0.0


@dataclass
class CaseSubmission:
    id: int
    order_id: str | None
    user_id: int
    brand: str | None
    product: str | None
    photo_file_id: str
    caption: str | None
    publish_consent: bool
    topic_msg_id: int | None
    created_at: str


@dataclass
class ExternalIdentity:
    id: int
    platform: str
    external_id: str
    synthetic_user_id: int
    display_name: str | None
    username: str | None
    created_at: str


@dataclass
class CatalogFile:
    slug: str
    brand: str
    title: str
    file_id: str
    file_type: str
    caption: str | None
    updated_by: int | None
    updated_at: str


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

CREATE TABLE IF NOT EXISTS users (
    user_id                INTEGER PRIMARY KEY,
    full_name              TEXT NOT NULL DEFAULT '',
    username               TEXT,
    phone                  TEXT,
    role                   TEXT,
    city                   TEXT,
    verify_status          TEXT NOT NULL DEFAULT 'none',
    verify_doc_file_id     TEXT,
    verify_card_msg_id     INTEGER,
    source                 TEXT,
    last_recipient         TEXT,
    last_delivery          TEXT,
    last_offhours_reply_at TEXT,
    broadcast_opt_out      INTEGER NOT NULL DEFAULT 0,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    id           TEXT UNIQUE,
    user_id      INTEGER NOT NULL,
    post_id      INTEGER,
    brand        TEXT,
    product      TEXT NOT NULL,
    qty          INTEGER NOT NULL,
    recipient    TEXT NOT NULL,
    phone        TEXT NOT NULL,
    delivery     TEXT NOT NULL,
    payment      TEXT NOT NULL,
    comment      TEXT,
    status       TEXT NOT NULL DEFAULT 'new',
    ttn          TEXT,
    card_msg_ids TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders (user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status);

CREATE TABLE IF NOT EXISTS order_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    status   TEXT NOT NULL,
    admin_id INTEGER,
    note     TEXT,
    at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_order_events_order_id ON order_events (order_id);

CREATE TABLE IF NOT EXISTS fsm_states (
    storage_key TEXT PRIMARY KEY,
    state       TEXT,
    data        TEXT NOT NULL DEFAULT '{}',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prices (
    brand      TEXT PRIMARY KEY,
    file_id    TEXT,
    caption    TEXT,
    updated_by INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS post_inquiries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER,
    post_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    intent     TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_post_inquiries_post_date
    ON post_inquiries (post_id, created_at);

CREATE TABLE IF NOT EXISTS cases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        TEXT,
    user_id         INTEGER NOT NULL,
    brand           TEXT,
    product         TEXT,
    photo_file_id   TEXT NOT NULL,
    caption         TEXT,
    publish_consent INTEGER NOT NULL DEFAULT 0,
    topic_msg_id    INTEGER,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cases_user_id ON cases (user_id);

CREATE TABLE IF NOT EXISTS external_identities (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    platform          TEXT NOT NULL,
    external_id       TEXT NOT NULL,
    synthetic_user_id INTEGER UNIQUE NOT NULL,
    display_name      TEXT,
    username          TEXT,
    created_at        TEXT NOT NULL,
    UNIQUE(platform, external_id)
);

CREATE INDEX IF NOT EXISTS idx_external_identities_synth
    ON external_identities (synthetic_user_id);

CREATE TABLE IF NOT EXISTS catalog_files (
    slug       TEXT PRIMARY KEY,
    brand      TEXT NOT NULL,
    title      TEXT NOT NULL,
    file_id    TEXT NOT NULL,
    file_type  TEXT NOT NULL DEFAULT 'document',
    caption    TEXT,
    updated_by INTEGER,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_catalog_files_brand ON catalog_files (brand);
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
        await self._ensure_column("tickets", "last_user_text", "TEXT")
        await self._ensure_column("channel_posts", "has_buttons", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("channel_posts", "brand", "TEXT")
        await self._ensure_column("orders", "delivered_at", "TEXT")
        await self._ensure_column("orders", "case_requested_at", "TEXT")
        await self._ensure_column("orders", "reorder_reminded_at", "TEXT")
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
            last_user_text=row["last_user_text"] if "last_user_text" in keys else None,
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

        async with self.conn.execute(
            """
            SELECT
                COUNT(*) AS orders_total,
                SUM(CASE WHEN status = 'new' THEN 1 ELSE 0 END) AS orders_new
            FROM orders
            """
        ) as cursor:
            order_row = await cursor.fetchone()

        return TicketStats(
            total=int(row["total"] or 0),
            new=int(row["new_cnt"] or 0),
            in_progress=int(row["in_progress_cnt"] or 0),
            direct=int(row["direct_cnt"] or 0),
            closed=int(row["closed_cnt"] or 0),
            banned=int(row["banned_cnt"] or 0),
            by_admin=[(str(r["admin_label"]), int(r["cnt"])) for r in admin_rows],
            orders_total=int(order_row["orders_total"] or 0),
            orders_new=int(order_row["orders_new"] or 0),
        )

    # --- Users ---

    @staticmethod
    def _row_to_user(row: aiosqlite.Row) -> UserProfile:
        return UserProfile(
            user_id=row["user_id"],
            full_name=row["full_name"],
            username=row["username"],
            phone=row["phone"],
            role=row["role"],
            city=row["city"],
            verify_status=row["verify_status"],
            verify_doc_file_id=row["verify_doc_file_id"],
            verify_card_msg_id=row["verify_card_msg_id"],
            source=row["source"],
            last_recipient=row["last_recipient"],
            last_delivery=row["last_delivery"],
            last_offhours_reply_at=row["last_offhours_reply_at"],
            broadcast_opt_out=bool(row["broadcast_opt_out"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def get_user(self, user_id: int) -> UserProfile | None:
        async with self.conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_user(row) if row else None

    async def ensure_user(
        self,
        *,
        user_id: int,
        full_name: str,
        username: str | None,
        source: str | None = None,
    ) -> UserProfile:
        now = _utc_now_iso()
        existing = await self.get_user(user_id)
        if existing is None:
            await self.conn.execute(
                """
                INSERT INTO users (
                    user_id, full_name, username, source, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, full_name, username, source, now, now),
            )
        else:
            new_source = source if source is not None else existing.source
            await self.conn.execute(
                """
                UPDATE users
                SET full_name = ?, username = ?, source = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (full_name, username, new_source, now, user_id),
            )
        await self.conn.commit()
        user = await self.get_user(user_id)
        assert user is not None
        return user

    async def save_user_order_defaults(
        self,
        user_id: int,
        *,
        phone: str,
        last_recipient: str,
        last_delivery: str,
    ) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO users (user_id, phone, last_recipient, last_delivery, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                phone = excluded.phone,
                last_recipient = excluded.last_recipient,
                last_delivery = excluded.last_delivery,
                updated_at = excluded.updated_at
            """,
            (user_id, phone, last_recipient, last_delivery, now, now),
        )
        await self.conn.commit()

    async def set_user_verification_submission(
        self,
        user_id: int,
        *,
        full_name: str,
        username: str | None,
        role: str,
        city: str,
        doc_file_id: str,
    ) -> UserProfile:
        await self.ensure_user(user_id=user_id, full_name=full_name, username=username)
        now = _utc_now_iso()
        await self.conn.execute(
            """
            UPDATE users
            SET role = ?,
                city = ?,
                verify_doc_file_id = ?,
                verify_status = 'pending',
                updated_at = ?
            WHERE user_id = ?
            """,
            (role, city, doc_file_id, now, user_id),
        )
        await self.conn.commit()
        user = await self.get_user(user_id)
        assert user is not None
        return user

    async def set_user_verify_status(
        self,
        user_id: int,
        status: VerifyStatus,
        *,
        card_msg_id: int | None = None,
    ) -> UserProfile | None:
        now = _utc_now_iso()
        if card_msg_id is not None:
            await self.conn.execute(
                """
                UPDATE users
                SET verify_status = ?, verify_card_msg_id = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (status, card_msg_id, now, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE users
                SET verify_status = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (status, now, user_id),
            )
        await self.conn.commit()
        return await self.get_user(user_id)

    async def set_user_verify_card_msg_id(self, user_id: int, card_msg_id: int) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            "UPDATE users SET verify_card_msg_id = ?, updated_at = ? WHERE user_id = ?",
            (card_msg_id, now, user_id),
        )
        await self.conn.commit()

    async def update_last_offhours_reply(self, user_id: int, ts_iso: str | None = None) -> None:
        now = ts_iso or _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO users (user_id, last_offhours_reply_at, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                last_offhours_reply_at = excluded.last_offhours_reply_at,
                updated_at = excluded.updated_at
            """,
            (user_id, now, now, now),
        )
        await self.conn.commit()

    # --- Orders & Order Events ---

    @staticmethod
    def _row_to_order(row: aiosqlite.Row) -> Order:
        try:
            cards = json.loads(row["card_msg_ids"] or "{}")
            if not isinstance(cards, dict):
                cards = {}
        except json.JSONDecodeError:
            cards = {}
        keys = set(row.keys())
        return Order(
            id=row["id"],
            user_id=row["user_id"],
            post_id=row["post_id"],
            brand=row["brand"],
            product=row["product"],
            qty=int(row["qty"]),
            recipient=row["recipient"],
            phone=row["phone"],
            delivery=row["delivery"],
            payment=row["payment"],
            comment=row["comment"],
            status=row["status"],
            ttn=row["ttn"],
            card_msg_ids={str(k): int(v) for k, v in cards.items()},
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            delivered_at=row["delivered_at"] if "delivered_at" in keys else None,
            case_requested_at=row["case_requested_at"] if "case_requested_at" in keys else None,
            reorder_reminded_at=row["reorder_reminded_at"] if "reorder_reminded_at" in keys else None,
        )

    async def create_order(
        self,
        *,
        user_id: int,
        post_id: int | None,
        brand: str | None,
        product: str,
        qty: int,
        recipient: str,
        phone: str,
        delivery: str,
        payment: str,
        comment: str | None = None,
    ) -> Order:
        now = _utc_now_iso()
        cursor = await self.conn.execute(
            """
            INSERT INTO orders (
                id, user_id, post_id, brand, product, qty, recipient,
                phone, delivery, payment, comment, status, ttn, card_msg_ids,
                created_at, updated_at
            )
            VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', NULL, '{}', ?, ?)
            """,
            (
                user_id,
                post_id,
                brand,
                product,
                qty,
                recipient,
                phone,
                delivery,
                payment,
                comment,
                now,
                now,
            ),
        )
        seq = cursor.lastrowid
        assert seq is not None
        order_id = f"K-{seq:04d}"
        await self.conn.execute("UPDATE orders SET id = ? WHERE seq = ?", (order_id, seq))
        await self.conn.execute(
            """
            INSERT INTO order_events (order_id, status, admin_id, note, at)
            VALUES (?, 'new', NULL, NULL, ?)
            """,
            (order_id, now),
        )
        await self.conn.commit()
        order = await self.get_order(order_id)
        assert order is not None
        return order

    async def get_order(self, order_id: str) -> Order | None:
        async with self.conn.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_order(row) if row else None

    async def list_user_orders(self, user_id: int, *, limit: int = 5) -> list[Order]:
        async with self.conn.execute(
            """
            SELECT * FROM orders
            WHERE user_id = ?
            ORDER BY seq DESC
            LIMIT ?
            """,
            (user_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_order(r) for r in rows]

    async def list_shipped_orders_with_ttn(self) -> list[Order]:
        async with self.conn.execute(
            """
            SELECT * FROM orders
            WHERE status = 'shipped' AND ttn IS NOT NULL AND TRIM(ttn) != ''
            ORDER BY seq ASC
            """
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_order(r) for r in rows]

    async def list_all_orders(self, *, limit: int = 1000) -> list[Order]:
        async with self.conn.execute(
            "SELECT * FROM orders ORDER BY seq DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_order(r) for r in rows]

    async def set_order_card_msg_ids(self, order_id: str, card_msg_ids: dict[str, int]) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            "UPDATE orders SET card_msg_ids = ?, updated_at = ? WHERE id = ?",
            (json.dumps(card_msg_ids), now, order_id),
        )
        await self.conn.commit()

    async def update_order_status(
        self,
        order_id: str,
        *,
        status: OrderStatus,
        admin_id: int | None = None,
        ttn: str | None = None,
        note: str | None = None,
        delivered_at: str | None = None,
    ) -> Order | None:
        now = _utc_now_iso()
        if status == "delivered":
            deliv_ts = delivered_at or now
            await self.conn.execute(
                "UPDATE orders SET status = ?, delivered_at = ?, updated_at = ? WHERE id = ?",
                (status, deliv_ts, now, order_id),
            )
        elif ttn is not None:
            await self.conn.execute(
                "UPDATE orders SET status = ?, ttn = ?, updated_at = ? WHERE id = ?",
                (status, ttn, now, order_id),
            )
        else:
            await self.conn.execute(
                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, order_id),
            )
        await self.conn.execute(
            """
            INSERT INTO order_events (order_id, status, admin_id, note, at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (order_id, status, admin_id, note or ttn, now),
        )
        await self.conn.commit()
        return await self.get_order(order_id)

    async def get_order_events(self, order_id: str) -> list[OrderEvent]:
        async with self.conn.execute(
            "SELECT * FROM order_events WHERE order_id = ? ORDER BY id ASC",
            (order_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            OrderEvent(
                id=row["id"],
                order_id=row["order_id"],
                status=row["status"],
                admin_id=row["admin_id"],
                note=row["note"],
                at=row["at"],
            )
            for r in rows
            for row in [r]
        ]

    # --- FSM Storage ---

    async def get_fsm_row(self, storage_key: str) -> tuple[str | None, str, str] | None:
        async with self.conn.execute(
            "SELECT state, data, updated_at FROM fsm_states WHERE storage_key = ?",
            (storage_key,),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return None
        return row["state"], row["data"], row["updated_at"]

    async def upsert_fsm_row(
        self,
        storage_key: str,
        state: str | None,
        data_json: str,
        *,
        updated_at: str | None = None,
    ) -> None:
        ts = updated_at or _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO fsm_states (storage_key, state, data, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(storage_key) DO UPDATE SET
                state = excluded.state,
                data = excluded.data,
                updated_at = excluded.updated_at
            """,
            (storage_key, state, data_json, ts),
        )
        await self.conn.commit()

    async def delete_fsm_row(self, storage_key: str) -> None:
        await self.conn.execute("DELETE FROM fsm_states WHERE storage_key = ?", (storage_key,))
        await self.conn.commit()

    # --- Prices ---

    async def set_price(
        self,
        *,
        brand: str,
        file_id: str | None,
        caption: str | None,
        updated_by: int | None,
    ) -> PriceItem:
        now = _utc_now_iso()
        clean_brand = brand.strip()
        await self.conn.execute(
            """
            INSERT INTO prices (brand, file_id, caption, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(brand) DO UPDATE SET
                file_id = excluded.file_id,
                caption = excluded.caption,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (clean_brand, file_id, caption, updated_by, now),
        )
        await self.conn.commit()
        return PriceItem(
            brand=clean_brand,
            file_id=file_id,
            caption=caption,
            updated_by=updated_by,
            updated_at=now,
        )

    async def list_prices(self) -> list[PriceItem]:
        async with self.conn.execute("SELECT * FROM prices ORDER BY brand ASC") as cursor:
            rows = await cursor.fetchall()
        return [
            PriceItem(
                brand=row["brand"],
                file_id=row["file_id"],
                caption=row["caption"],
                updated_by=row["updated_by"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    # --- Bot Settings & SLA helpers ---

    async def get_setting(self, key: str) -> str | None:
        async with self.conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
        return str(row["value"]) if row else None

    async def set_setting(self, key: str, value: str) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO bot_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, now),
        )
        await self.conn.commit()

    async def delete_setting(self, key: str) -> None:
        await self.conn.execute("DELETE FROM bot_settings WHERE key = ?", (key,))
        await self.conn.commit()

    async def mark_ticket_user_message(
        self, user_id: int, ts_iso: str | None = None, *, text: str | None = None
    ) -> None:
        now = ts_iso or _utc_now_iso()
        if text:
            await self.conn.execute(
                """
                UPDATE tickets
                SET last_user_message_at = ?, last_user_text = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (now, text[:1000], now, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE tickets
                SET last_user_message_at = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (now, now, user_id),
            )
        await self.conn.commit()

    async def mark_ticket_reopened_for_sla(
        self, user_id: int, ts_iso: str | None = None, *, text: str | None = None
    ) -> None:
        now = ts_iso or _utc_now_iso()
        if text:
            await self.conn.execute(
                """
                UPDATE tickets
                SET first_admin_reply_at = NULL,
                    sla_notified = 0,
                    last_user_message_at = ?,
                    last_user_text = ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (now, text[:1000], now, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE tickets
                SET first_admin_reply_at = NULL,
                    sla_notified = 0,
                    last_user_message_at = ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (now, now, user_id),
            )
        await self.conn.commit()

    async def mark_ticket_admin_replied(self, user_id: int, ts_iso: str | None = None) -> None:
        now = ts_iso or _utc_now_iso()
        await self.conn.execute(
            """
            UPDATE tickets
            SET first_admin_reply_at = COALESCE(first_admin_reply_at, ?),
                sla_notified = 1,
                updated_at = ?
            WHERE user_id = ?
            """,
            (now, now, user_id),
        )
        await self.conn.commit()

    async def get_tickets_pending_sla(self) -> list[Ticket]:
        async with self.conn.execute(
            """
            SELECT * FROM tickets
            WHERE topic_id IS NOT NULL
              AND is_banned = 0
              AND status = 'new'
              AND first_admin_reply_at IS NULL
              AND sla_notified = 0
              AND last_user_message_at IS NOT NULL
            """
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_ticket(r) for r in rows]

    async def mark_ticket_sla_notified(self, user_id: int) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            "UPDATE tickets SET sla_notified = 1, updated_at = ? WHERE user_id = ?",
            (now, user_id),
        )
        await self.conn.commit()

    # --- Post Statistics (2.5) ---

    async def record_post_inquiry(
        self,
        *,
        channel_id: int | None,
        post_id: int,
        user_id: int,
        intent: str | None = None,
        created_at: str | None = None,
    ) -> None:
        ts = created_at or _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO post_inquiries (channel_id, post_id, user_id, intent, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (channel_id, post_id, user_id, intent, ts),
        )
        await self.conn.commit()

    async def get_top_posts_stats(
        self,
        *,
        days: int = 30,
        limit: int = 10,
        now_utc: datetime | None = None,
    ) -> list[PostStat]:
        now = now_utc or datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")

        async with self.conn.execute(
            """
            WITH inq AS (
                SELECT post_id, COUNT(DISTINCT user_id) AS inquiries
                FROM (
                    SELECT post_id, user_id
                    FROM post_inquiries
                    WHERE created_at >= ?
                    UNION
                    SELECT source_post_id AS post_id, user_id
                    FROM tickets
                    WHERE source_post_id IS NOT NULL AND created_at >= ?
                )
                GROUP BY post_id
            ),
            ord AS (
                SELECT post_id, COUNT(*) AS orders
                FROM orders
                WHERE post_id IS NOT NULL
                  AND status != 'cancelled'
                  AND created_at >= ?
                GROUP BY post_id
            ),
            all_ids AS (
                SELECT post_id FROM inq
                UNION
                SELECT post_id FROM ord
            )
            SELECT
                a.post_id AS post_id,
                p.channel_id AS channel_id,
                p.channel_username AS channel_username,
                p.brand AS brand,
                p.excerpt AS excerpt,
                COALESCE(i.inquiries, 0) AS inquiries,
                COALESCE(o.orders, 0) AS orders
            FROM all_ids a
            LEFT JOIN inq i ON i.post_id = a.post_id
            LEFT JOIN ord o ON o.post_id = a.post_id
            LEFT JOIN posts p ON p.post_id = a.post_id
            GROUP BY a.post_id
            ORDER BY orders DESC, inquiries DESC, a.post_id DESC
            LIMIT ?
            """,
            (cutoff, cutoff, cutoff, limit),
        ) as cursor:
            rows = await cursor.fetchall()

        return [
            PostStat(
                post_id=int(row["post_id"]),
                channel_id=int(row["channel_id"]) if row["channel_id"] is not None else None,
                channel_username=row["channel_username"],
                brand=row["brand"],
                excerpt=row["excerpt"],
                inquiries=int(row["inquiries"] or 0),
                orders=int(row["orders"] or 0),
            )
            for row in rows
        ]

    # --- Cases (3.1) & Reorder reminders (3.2) ---

    async def list_orders_due_for_case(
        self,
        *,
        days: int,
        now_utc: datetime | None = None,
    ) -> list[Order]:
        now = now_utc or datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
        async with self.conn.execute(
            """
            SELECT * FROM orders
            WHERE status = 'delivered'
              AND delivered_at IS NOT NULL
              AND delivered_at <= ?
              AND case_requested_at IS NULL
            ORDER BY seq ASC
            """,
            (cutoff,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_order(r) for r in rows]

    async def mark_order_case_requested(self, order_id: str, ts_iso: str | None = None) -> None:
        ts = ts_iso or _utc_now_iso()
        await self.conn.execute(
            "UPDATE orders SET case_requested_at = ?, updated_at = ? WHERE id = ?",
            (ts, ts, order_id),
        )
        await self.conn.commit()

    async def list_orders_pending_reorder_reminder(self) -> list[Order]:
        async with self.conn.execute(
            """
            SELECT * FROM orders
            WHERE status = 'delivered'
              AND delivered_at IS NOT NULL
              AND reorder_reminded_at IS NULL
            ORDER BY seq ASC
            """
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_order(r) for r in rows]

    async def has_newer_order_for_product(
        self,
        *,
        user_id: int,
        product: str,
        since_iso: str,
        exclude_order_id: str,
    ) -> bool:
        async with self.conn.execute(
            """
            SELECT 1 FROM orders
            WHERE user_id = ?
              AND LOWER(product) = LOWER(?)
              AND id != ?
              AND status != 'cancelled'
              AND created_at > ?
            LIMIT 1
            """,
            (user_id, product, exclude_order_id, since_iso),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def mark_order_reorder_reminded(self, order_id: str, ts_iso: str | None = None) -> None:
        ts = ts_iso or _utc_now_iso()
        await self.conn.execute(
            "UPDATE orders SET reorder_reminded_at = ?, updated_at = ? WHERE id = ?",
            (ts, ts, order_id),
        )
        await self.conn.commit()

    # --- Broadcast segmentation & opt-out (3.3) ---

    async def set_broadcast_opt_out(self, user_id: int, opt_out: bool) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO users (user_id, broadcast_opt_out, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                broadcast_opt_out = excluded.broadcast_opt_out,
                updated_at = excluded.updated_at
            """,
            (user_id, 1 if opt_out else 0, now, now),
        )
        await self.conn.commit()

    async def query_broadcast_recipients(
        self,
        *,
        brand: str | None = None,
        city: str | None = None,
        verified_only: bool = False,
    ) -> list[int]:
        """
        Return positive Telegram user IDs matching segment criteria,
        excluding banned users and users with broadcast_opt_out = 1.
        """
        sql = """
            SELECT DISTINCT uid FROM (
                SELECT user_id AS uid FROM users WHERE user_id > 0
                UNION
                SELECT user_id AS uid FROM tickets WHERE user_id > 0
            ) base
            LEFT JOIN users u ON u.user_id = base.uid
            LEFT JOIN tickets tk ON tk.user_id = base.uid
            WHERE COALESCE(u.broadcast_opt_out, 0) = 0
              AND COALESCE(tk.is_banned, 0) = 0
        """
        params: list[object] = []

        if verified_only:
            sql += " AND u.verify_status = 'approved'"

        if brand:
            sql += """
              AND (
                  LOWER(COALESCE(tk.brand, '')) = LOWER(?)
                  OR EXISTS (
                      SELECT 1 FROM orders o
                      WHERE o.user_id = base.uid AND LOWER(COALESCE(o.brand, '')) = LOWER(?)
                  )
              )
            """
            params.extend([brand.strip(), brand.strip()])

        if city:
            city_needle = city.strip().lower()
            # Filter in Python for reliable Unicode case-folding (SQLite LOWER() is ASCII-only)
            async with self.conn.execute(sql, tuple(params)) as cursor:
                candidate_ids = [int(r["uid"]) for r in await cursor.fetchall()]
            if not candidate_ids:
                return []
            placeholders = ",".join("?" for _ in candidate_ids)
            async with self.conn.execute(
                f"SELECT user_id, city, last_delivery FROM users WHERE user_id IN ({placeholders})",
                tuple(candidate_ids),
            ) as cursor:
                rows = await cursor.fetchall()
            matched: list[int] = []
            for row in rows:
                c_val = str(row["city"] or "").lower()
                d_val = str(row["last_delivery"] or "").lower()
                if city_needle in c_val or city_needle in d_val:
                    matched.append(int(row["user_id"]))
            return sorted(set(matched))

        sql += " ORDER BY uid ASC"
        async with self.conn.execute(sql, tuple(params)) as cursor:
            rows = await cursor.fetchall()
        return [int(r["uid"]) for r in rows]

    # --- External identities (3.5 Instagram Direct) ---

    async def get_or_create_external_identity(
        self,
        *,
        platform: str,
        external_id: str,
        display_name: str | None = None,
        username: str | None = None,
    ) -> ExternalIdentity:
        async with self.conn.execute(
            "SELECT * FROM external_identities WHERE platform = ? AND external_id = ?",
            (platform, external_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row:
            return ExternalIdentity(
                id=int(row["id"]),
                platform=row["platform"],
                external_id=row["external_id"],
                synthetic_user_id=int(row["synthetic_user_id"]),
                display_name=row["display_name"],
                username=row["username"],
                created_at=row["created_at"],
            )

        now = _utc_now_iso()
        async with self.conn.execute(
            "SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM external_identities"
        ) as cursor:
            next_row = await cursor.fetchone()
        next_seq = int(next_row["next_id"])
        synth_id = -(10_000_000_000 + next_seq)

        cursor = await self.conn.execute(
            """
            INSERT INTO external_identities (
                platform, external_id, synthetic_user_id, display_name, username, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (platform, external_id, synth_id, display_name, username, now),
        )
        await self.conn.commit()
        return ExternalIdentity(
            id=int(cursor.lastrowid or next_seq),
            platform=platform,
            external_id=external_id,
            synthetic_user_id=synth_id,
            display_name=display_name,
            username=username,
            created_at=now,
        )

    async def get_external_identity_by_synthetic_id(
        self, synthetic_user_id: int
    ) -> ExternalIdentity | None:
        async with self.conn.execute(
            "SELECT * FROM external_identities WHERE synthetic_user_id = ?",
            (synthetic_user_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return None
        return ExternalIdentity(
            id=int(row["id"]),
            platform=row["platform"],
            external_id=row["external_id"],
            synthetic_user_id=int(row["synthetic_user_id"]),
            display_name=row["display_name"],
            username=row["username"],
            created_at=row["created_at"],
        )

    # --- Catalog files (PDF / brochures / protocols) ---

    @staticmethod
    def _row_to_catalog_file(row: aiosqlite.Row) -> CatalogFile:
        return CatalogFile(
            slug=row["slug"],
            brand=row["brand"],
            title=row["title"],
            file_id=row["file_id"],
            file_type=row["file_type"],
            caption=row["caption"],
            updated_by=int(row["updated_by"]) if row["updated_by"] is not None else None,
            updated_at=row["updated_at"],
        )

    async def set_catalog_file(
        self,
        *,
        slug: str,
        brand: str,
        title: str,
        file_id: str,
        file_type: str = "document",
        caption: str | None = None,
        updated_by: int | None = None,
    ) -> CatalogFile:
        now = _utc_now_iso()
        clean_slug = slug.strip().lower()
        await self.conn.execute(
            """
            INSERT INTO catalog_files (
                slug, brand, title, file_id, file_type, caption, updated_by, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                brand = excluded.brand,
                title = excluded.title,
                file_id = excluded.file_id,
                file_type = excluded.file_type,
                caption = excluded.caption,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (clean_slug, brand.strip(), title.strip(), file_id, file_type, caption, updated_by, now),
        )
        await self.conn.commit()
        return CatalogFile(
            slug=clean_slug,
            brand=brand.strip(),
            title=title.strip(),
            file_id=file_id,
            file_type=file_type,
            caption=caption,
            updated_by=updated_by,
            updated_at=now,
        )

    async def get_catalog_file(self, slug: str) -> CatalogFile | None:
        async with self.conn.execute(
            "SELECT * FROM catalog_files WHERE slug = ?", (slug.strip().lower(),)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_catalog_file(row) if row else None

    async def list_catalog_files(self, brand: str | None = None) -> list[CatalogFile]:
        if brand:
            async with self.conn.execute(
                "SELECT * FROM catalog_files WHERE LOWER(brand) = LOWER(?) ORDER BY slug ASC",
                (brand.strip(),),
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with self.conn.execute(
                "SELECT * FROM catalog_files ORDER BY brand ASC, slug ASC"
            ) as cursor:
                rows = await cursor.fetchall()
        return [self._row_to_catalog_file(r) for r in rows]

    async def delete_catalog_file(self, slug: str) -> bool:
        cursor = await self.conn.execute(
            "DELETE FROM catalog_files WHERE slug = ?", (slug.strip().lower(),)
        )
        await self.conn.commit()
        return (cursor.rowcount or 0) > 0

    async def create_case(
        self,
        *,
        order_id: str | None,
        user_id: int,
        brand: str | None,
        product: str | None,
        photo_file_id: str,
        caption: str | None,
        publish_consent: bool,
        topic_msg_id: int | None = None,
    ) -> CaseSubmission:
        now = _utc_now_iso()
        cursor = await self.conn.execute(
            """
            INSERT INTO cases (
                order_id, user_id, brand, product, photo_file_id,
                caption, publish_consent, topic_msg_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id,
                user_id,
                brand,
                product,
                photo_file_id,
                caption,
                1 if publish_consent else 0,
                topic_msg_id,
                now,
            ),
        )
        await self.conn.commit()
        case_id = cursor.lastrowid
        assert case_id is not None
        return CaseSubmission(
            id=int(case_id),
            order_id=order_id,
            user_id=user_id,
            brand=brand,
            product=product,
            photo_file_id=photo_file_id,
            caption=caption,
            publish_consent=publish_consent,
            topic_msg_id=topic_msg_id,
            created_at=now,
        )

    async def list_cases(self, *, limit: int = 50) -> list[CaseSubmission]:
        async with self.conn.execute(
            "SELECT * FROM cases ORDER BY id DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            CaseSubmission(
                id=int(r["id"]),
                order_id=r["order_id"],
                user_id=int(r["user_id"]),
                brand=r["brand"],
                product=r["product"],
                photo_file_id=r["photo_file_id"],
                caption=r["caption"],
                publish_consent=bool(r["publish_consent"]),
                topic_msg_id=int(r["topic_msg_id"]) if r["topic_msg_id"] is not None else None,
                created_at=r["created_at"],
            )
            for r in rows
        ]
