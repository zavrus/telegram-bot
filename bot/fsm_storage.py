from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

from bot.database import Database


def _serialize_key(key: StorageKey) -> str:
    parts = [str(key.bot_id), str(key.chat_id), str(key.user_id)]
    if key.thread_id is not None:
        parts.append(f"t{key.thread_id}")
    if key.business_connection_id is not None:
        parts.append(f"b{key.business_connection_id}")
    if key.destiny != "default":
        parts.append(f"d{key.destiny}")
    return ":".join(parts)


class SQLiteFSMStorage(BaseStorage):
    """
    Persistent aiogram FSM storage backed by SQLite `fsm_states` table.
    Automatically expires inactive dialogs after `ttl_hours` (default: 24 hours).
    """

    def __init__(self, db: Database, *, ttl_hours: int = 24) -> None:
        self._db = db
        self._ttl = timedelta(hours=ttl_hours)

    def _is_expired(self, updated_at_iso: str, now: datetime | None = None) -> bool:
        try:
            updated = datetime.fromisoformat(updated_at_iso)
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
        except ValueError:
            return True
        current = now or datetime.now(timezone.utc)
        return (current - updated) > self._ttl

    async def _fetch_valid_row(
        self, key: StorageKey, *, now: datetime | None = None
    ) -> tuple[str | None, dict[str, Any]] | None:
        skey = _serialize_key(key)
        row = await self._db.get_fsm_row(skey)
        if row is None:
            return None
        state_val, data_json, updated_at = row
        if self._is_expired(updated_at, now=now):
            await self._db.delete_fsm_row(skey)
            return None
        try:
            data = json.loads(data_json) if data_json else {}
            if not isinstance(data, dict):
                data = {}
        except json.JSONDecodeError:
            data = {}
        return state_val, data

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        skey = _serialize_key(key)
        state_str = state.state if isinstance(state, State) else state
        existing = await self._fetch_valid_row(key)
        data = existing[1] if existing else {}
        if state_str is None and not data:
            await self._db.delete_fsm_row(skey)
            return
        await self._db.upsert_fsm_row(skey, state_str, json.dumps(data, ensure_ascii=False))

    async def get_state(self, key: StorageKey) -> str | None:
        row = await self._fetch_valid_row(key)
        return row[0] if row else None

    async def set_data(self, key: StorageKey, data: dict[str, Any]) -> None:
        skey = _serialize_key(key)
        existing = await self._fetch_valid_row(key)
        state_str = existing[0] if existing else None
        if state_str is None and not data:
            await self._db.delete_fsm_row(skey)
            return
        await self._db.upsert_fsm_row(skey, state_str, json.dumps(data, ensure_ascii=False))

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        row = await self._fetch_valid_row(key)
        return dict(row[1]) if row else {}

    async def close(self) -> None:
        # Database lifecycle is managed by the application entrypoint.
        return None
