from __future__ import annotations

import logging
import time
from typing import Literal

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.config import Settings
from bot.database import Database, Order, Ticket, UserProfile
from bot.i18n import t
from bot.utils import (
    TOPIC_COLOR_BLUE,
    TOPIC_COLOR_GREEN,
    TOPIC_COLOR_RED,
    TOPIC_COLOR_VIOLET,
    TOPIC_COLOR_YELLOW,
    build_topic_link,
    escape_html,
    format_intent_label,
    truncate_text,
)

logger = logging.getLogger(__name__)

ServiceTopicKind = Literal["new", "orders", "verify", "cases", "system"]

_TOPIC_META: dict[ServiceTopicKind, tuple[str, int]] = {
    "new": ("topics.new", TOPIC_COLOR_YELLOW),
    "orders": ("topics.orders", TOPIC_COLOR_BLUE),
    "verify": ("topics.verify", TOPIC_COLOR_GREEN),
    "cases": ("topics.cases", TOPIC_COLOR_VIOLET),
    "system": ("topics.system", TOPIC_COLOR_RED),
}


class ServiceTopicsManager:
    """
    Creates (or reuses configured) admin service topics:
    🔔 Нові, 🛒 Замовлення, ✅ Верифікація, ⚙️ Система.
    Also provides deduplicated error reporting to ⚙️ Система (5-minute cooldown).
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        error_cooldown_seconds: int = 300,
    ) -> None:
        self.db = db
        self.settings = settings
        self._error_cooldown = error_cooldown_seconds
        self._cache: dict[ServiceTopicKind, int] = {}
        self._error_last_sent: dict[str, float] = {}

    def _configured_id(self, kind: ServiceTopicKind) -> int | None:
        mapping: dict[ServiceTopicKind, int | None] = {
            "new": self.settings.topic_new_id,
            "orders": self.settings.topic_orders_id,
            "verify": self.settings.topic_verify_id,
            "cases": self.settings.topic_cases_id,
            "system": self.settings.topic_system_id,
        }
        return mapping[kind]

    @staticmethod
    def _db_key(kind: ServiceTopicKind) -> str:
        return f"service_topic:{kind}"

    async def get_topic_id(
        self,
        bot: Bot,
        kind: ServiceTopicKind,
        *,
        create_if_missing: bool = True,
    ) -> int | None:
        if self.settings.admin_group_id == 0:
            return None

        configured = self._configured_id(kind)
        if configured is not None:
            self._cache[kind] = configured
            return configured

        # Consolidate into 3 default service topics:
        # - verify -> 🔔 Нові (unless TOPIC_VERIFY_ID is explicitly set in .env)
        # - cases  -> ⚙️ Система (unless TOPIC_CASES_ID is explicitly set in .env)
        if kind == "verify":
            return await self.get_topic_id(bot, "new", create_if_missing=create_if_missing)
        if kind == "cases":
            return await self.get_topic_id(bot, "system", create_if_missing=create_if_missing)

        if kind in self._cache:
            return self._cache[kind]

        saved = await self.db.get_setting(self._db_key(kind))
        if saved and saved.isdigit():
            tid = int(saved)
            self._cache[kind] = tid
            return tid

        if not create_if_missing:
            return None

        locale_key, color = _TOPIC_META[kind]
        try:
            topic = await bot.create_forum_topic(
                chat_id=self.settings.admin_group_id,
                name=t(locale_key),
                icon_color=color,
            )
            tid = topic.message_thread_id
            self._cache[kind] = tid
            await self.db.set_setting(self._db_key(kind), str(tid))
            logger.info("Created service topic %s (%s) -> thread_id=%s", kind, t(locale_key), tid)
            return tid
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Could not create service topic %s: %s", kind, exc)
            return None

    async def ensure_all_topics(
        self, bot: Bot, *, include_cases: bool = False
    ) -> dict[ServiceTopicKind, int | None]:
        """Ensure the 3 default service topics (🔔 Нові, 🛒 Замовлення, ⚙️ Система) exist."""
        kinds: list[ServiceTopicKind] = ["new", "orders", "system"]
        if self.settings.topic_verify_id is not None:
            kinds.append("verify")
        if include_cases and self.settings.topic_cases_id is not None:
            kinds.append("cases")
        result: dict[ServiceTopicKind, int | None] = {}
        for kind in kinds:
            result[kind] = await self.get_topic_id(bot, kind)
        return result

    async def inspect_topics(self) -> dict[ServiceTopicKind, int | None]:
        """Return currently known topic IDs without creating missing ones."""
        result: dict[ServiceTopicKind, int | None] = {}
        for kind in ("new", "orders", "system"):
            k: ServiceTopicKind = kind  # type: ignore[assignment]
            configured = self._configured_id(k)
            if configured is not None:
                result[k] = configured
            elif k in self._cache:
                result[k] = self._cache[k]
            else:
                saved = await self.db.get_setting(self._db_key(k))
                result[k] = int(saved) if saved and saved.isdigit() else None
        if self.settings.topic_verify_id is not None:
            result["verify"] = self.settings.topic_verify_id
        if self.settings.topic_cases_id is not None:
            result["cases"] = self.settings.topic_cases_id
        return result

    def _open_topic_keyboard(self, client_topic_id: int) -> InlineKeyboardMarkup:
        url = build_topic_link(self.settings.admin_group_id, client_topic_id)
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=t("btn.open_topic"), url=url)]]
        )

    async def notify_new_ticket(self, bot: Bot, ticket: Ticket) -> None:
        if ticket.topic_id is None:
            return
        new_topic_id = await self.get_topic_id(bot, "new")
        if new_topic_id is None:
            return
        text = t(
            "notify.new_ticket",
            name=escape_html(ticket.user_full_name or str(ticket.user_id)),
            intent=format_intent_label(ticket.intent),
            brand=escape_html(ticket.brand) if ticket.brand else t("brand.unknown"),
        )
        try:
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=new_topic_id,
                text=text,
                reply_markup=self._open_topic_keyboard(ticket.topic_id),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Failed to send new_ticket alert to 🔔 Нові: %s", exc)

    async def notify_new_order(
        self,
        bot: Bot,
        *,
        order: Order,
        client_topic_id: int,
    ) -> None:
        new_topic_id = await self.get_topic_id(bot, "new")
        if new_topic_id is None:
            return
        text = t(
            "notify.new_order",
            id=escape_html(order.id),
            product=escape_html(order.product),
            qty=order.qty,
        )
        try:
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=new_topic_id,
                text=text,
                reply_markup=self._open_topic_keyboard(client_topic_id),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Failed to send new_order alert to 🔔 Нові: %s", exc)

    async def notify_new_verification(
        self,
        bot: Bot,
        *,
        profile: UserProfile,
        role_label: str,
        client_topic_id: int,
    ) -> None:
        new_topic_id = await self.get_topic_id(bot, "new")
        if new_topic_id is None:
            return
        text = t(
            "notify.new_verify",
            name=escape_html(profile.full_name or str(profile.user_id)),
            role=escape_html(role_label),
            city=escape_html(profile.city or "—"),
        )
        try:
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=new_topic_id,
                text=text,
                reply_markup=self._open_topic_keyboard(client_topic_id),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Failed to send new_verify alert to 🔔 Нові: %s", exc)

    async def notify_sla(self, bot: Bot, *, ticket: Ticket, minutes: int) -> None:
        if ticket.topic_id is None:
            return
        new_topic_id = await self.get_topic_id(bot, "new")
        if new_topic_id is None:
            return
        text = t(
            "notify.sla",
            minutes=minutes,
            name=escape_html(ticket.user_full_name or str(ticket.user_id)),
        )
        try:
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=new_topic_id,
                text=text,
                reply_markup=self._open_topic_keyboard(ticket.topic_id),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Failed to send SLA alert to 🔔 Нові: %s", exc)

    async def report_error(
        self,
        bot: Bot,
        *,
        source: str,
        error_text: str,
        now_monotonic: float | None = None,
    ) -> bool:
        """
        Send concise error alert to ⚙️ Система at most once every 5 minutes for the same signature.
        Returns True if sent, False if suppressed by cooldown or topic unavailable.
        """
        signature = f"{source}:{truncate_text(error_text, 120)}"
        now = now_monotonic if now_monotonic is not None else time.monotonic()
        last = self._error_last_sent.get(signature)
        if last is not None and (now - last) < self._error_cooldown:
            return False

        system_topic_id = await self.get_topic_id(bot, "system")
        if system_topic_id is None:
            return False

        self._error_last_sent[signature] = now
        # Keep memory bounded
        if len(self._error_last_sent) > 200:
            oldest_key = min(self._error_last_sent, key=self._error_last_sent.get)  # type: ignore[arg-type]
            self._error_last_sent.pop(oldest_key, None)

        text = t(
            "system.error_alert",
            source=escape_html(source),
            details=escape_html(truncate_text(error_text, 500)),
        )
        try:
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=system_topic_id,
                text=text,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not deliver error alert to ⚙️ Система: %s", exc)
            return False

    async def ensure_pinned_admin_guide(
        self,
        bot: Bot,
        bot_username: str,
        *,
        force_resend: bool = False,
    ) -> int | None:
        """
        Send (or update in place) and pin the admin cheat-sheet message in the General topic
        of the admin supergroup. Saved message_id is persisted in bot_settings so restarts
        update the existing pinned message instead of spamming duplicates.
        """
        if self.settings.admin_group_id == 0:
            return None

        text = t("admin_guide.text", bot_username=escape_html(bot_username))
        saved = await self.db.get_setting("admin_guide_msg_id")

        if saved and saved.isdigit() and not force_resend:
            msg_id = int(saved)
            try:
                await bot.edit_message_text(
                    chat_id=self.settings.admin_group_id,
                    message_id=msg_id,
                    text=text,
                    disable_web_page_preview=True,
                )
                return msg_id
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return msg_id
                logger.info(
                    "Could not edit existing admin guide message %s (%s); sending a new one.",
                    msg_id,
                    exc,
                )
            except TelegramForbiddenError as exc:
                logger.warning("Cannot edit admin guide in group: %s", exc)
                return None

        try:
            sent = await bot.send_message(
                chat_id=self.settings.admin_group_id,
                text=text,
                disable_web_page_preview=True,
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Could not send admin guide message: %s", exc)
            return None

        await self.db.set_setting("admin_guide_msg_id", str(sent.message_id))
        try:
            await bot.pin_chat_message(
                chat_id=self.settings.admin_group_id,
                message_id=sent.message_id,
                disable_notification=True,
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Could not pin admin guide message %s: %s", sent.message_id, exc)
        return sent.message_id
