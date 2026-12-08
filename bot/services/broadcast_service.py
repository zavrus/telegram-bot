from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.i18n import t

logger = logging.getLogger(__name__)


@dataclass
class BroadcastReport:
    total: int
    sent: int
    blocked: int
    failed: int


def build_broadcast_optout_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("broadcast.btn_optout"), callback_data="bc:optout")]
        ]
    )


class BroadcastService:
    """Rate-limited broadcast delivery (default 25 msg/s) with mandatory unsubscribe button."""

    def __init__(self, *, rate_per_second: float = 25.0) -> None:
        self._min_interval = 1.0 / max(1.0, rate_per_second)

    async def _send_one(
        self,
        bot: Bot,
        user_id: int,
        *,
        text: str | None,
        photo_file_id: str | None,
        markup: InlineKeyboardMarkup,
    ) -> str:
        """Send one message; returns 'sent', 'blocked', or 'failed'."""
        for attempt in range(2):
            try:
                if photo_file_id:
                    await bot.send_photo(
                        chat_id=user_id,
                        photo=photo_file_id,
                        caption=text,
                        reply_markup=markup,
                    )
                else:
                    await bot.send_message(
                        chat_id=user_id,
                        text=text or "",
                        reply_markup=markup,
                    )
                return "sent"
            except TelegramRetryAfter as exc:
                if attempt == 0:
                    await asyncio.sleep(float(exc.retry_after) + 0.1)
                    continue
                return "failed"
            except TelegramForbiddenError:
                return "blocked"
            except (TelegramBadRequest, Exception) as exc:  # noqa: BLE001
                logger.debug("Broadcast delivery failed for %s: %s", user_id, exc)
                return "failed"
        return "failed"

    async def send_broadcast(
        self,
        bot: Bot,
        recipients: list[int],
        *,
        text: str | None = None,
        photo_file_id: str | None = None,
    ) -> BroadcastReport:
        markup = build_broadcast_optout_keyboard()
        sent = 0
        blocked = 0
        failed = 0

        for idx, uid in enumerate(recipients):
            started = time.monotonic()
            outcome = await self._send_one(
                bot,
                uid,
                text=text,
                photo_file_id=photo_file_id,
                markup=markup,
            )
            if outcome == "sent":
                sent += 1
            elif outcome == "blocked":
                blocked += 1
            else:
                failed += 1

            if idx + 1 < len(recipients):
                elapsed = time.monotonic() - started
                remaining = self._min_interval - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)

        return BroadcastReport(
            total=len(recipients),
            sent=sent,
            blocked=blocked,
            failed=failed,
        )
