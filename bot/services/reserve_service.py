from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from bot.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class _AlbumBuffer:
    channel_id: int
    message_ids: list[int] = field(default_factory=list)
    after_callbacks: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    task: asyncio.Task[None] | None = None


class ReserveCopyService:
    """
    Duplicates new posts from monitored primary channels to RESERVE_CHANNEL_ID
    WITHOUT inline buttons or footer links:
    - Single posts via `bot.copy_message`
    - Media groups (albums) via debounced `bot.copy_messages`
    """

    def __init__(
        self,
        settings: Settings,
        *,
        album_debounce_seconds: float = 1.2,
    ) -> None:
        self.settings = settings
        self._debounce = album_debounce_seconds
        self._buffers: dict[str, _AlbumBuffer] = {}

    def is_enabled_for(self, source_channel_id: int) -> bool:
        if not self.settings.reserve_copy_enabled:
            return False
        if self.settings.reserve_channel_id is None:
            return False
        if source_channel_id == self.settings.reserve_channel_id:
            return False
        return True

    async def copy_single_post(
        self,
        bot: Bot,
        *,
        source_channel_id: int,
        message_id: int,
    ) -> bool:
        if not self.is_enabled_for(source_channel_id):
            return False
        assert self.settings.reserve_channel_id is not None
        try:
            await bot.copy_message(
                chat_id=self.settings.reserve_channel_id,
                from_chat_id=source_channel_id,
                message_id=message_id,
            )
            return True
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning(
                "Failed to copy post %s/%s to Reserve channel %s: %s",
                source_channel_id,
                message_id,
                self.settings.reserve_channel_id,
                exc,
            )
            return False

    async def enqueue_album_item(
        self,
        bot: Bot,
        *,
        source_channel_id: int,
        media_group_id: str,
        message_id: int,
        on_after_copy: Callable[[], Awaitable[None]] | None = None,
    ) -> bool:
        """
        Buffer an album item and schedule debounced `copy_messages` to Reserve channel.
        Returns True if buffered (caller should let `on_after_copy` apply caption links after copy),
        or False if Reserve copy is disabled for this channel.
        """
        if not self.is_enabled_for(source_channel_id):
            return False

        key = f"{source_channel_id}:{media_group_id}"
        buf = self._buffers.get(key)
        if buf is None:
            buf = _AlbumBuffer(channel_id=source_channel_id)
            self._buffers[key] = buf

        if message_id not in buf.message_ids:
            buf.message_ids.append(message_id)
        if on_after_copy is not None:
            buf.after_callbacks.append(on_after_copy)

        if buf.task is not None and not buf.task.done():
            buf.task.cancel()

        buf.task = asyncio.create_task(
            self._flush_album_after_delay(bot, key),
            name=f"reserve-album-{key}",
        )
        return True

    async def _flush_album_after_delay(self, bot: Bot, key: str) -> None:
        try:
            await asyncio.sleep(self._debounce)
        except asyncio.CancelledError:
            return

        buf = self._buffers.pop(key, None)
        if buf is None or not buf.message_ids:
            return

        assert self.settings.reserve_channel_id is not None
        sorted_ids = sorted(buf.message_ids)
        try:
            await bot.copy_messages(
                chat_id=self.settings.reserve_channel_id,
                from_chat_id=buf.channel_id,
                message_ids=sorted_ids,
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning(
                "Failed to copy album %s (%s) to Reserve channel %s: %s",
                key,
                sorted_ids,
                self.settings.reserve_channel_id,
                exc,
            )

        for cb in buf.after_callbacks:
            try:
                await cb()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Post-reserve album callback failed for %s: %s", key, exc)

    async def close(self) -> None:
        tasks = [b.task for b in self._buffers.values() if b.task and not b.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._buffers.clear()
