from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import Message, ReplyParameters, User

from bot.config import Settings
from bot.database import Database, Ticket
from bot.i18n import t
from bot.keyboards import (
    build_direct_admin_keyboard,
    build_direct_request_keyboard,
    build_direct_user_keyboard,
    build_ticket_card_keyboard,
)
from bot.utils import (
    TOPIC_COLOR_BLUE,
    build_topic_name,
    build_user_profile_url,
    escape_html,
    format_person_label,
    is_valid_telegram_username,
    normalize_username,
    render_ticket_card,
)

if TYPE_CHECKING:
    from bot.services.instagram_service import InstagramBridgeService
    from bot.services.topics_service import ServiceTopicsManager

logger = logging.getLogger(__name__)

_DELETED_TOPIC_ERRORS = (
    "message thread not found",
    "topic_deleted",
    "topic_id_invalid",
    "chat_thread_not_found",
)

_PRIVACY_ERRORS = (
    "button_user_privacy_restricted",
    "user_privacy_restricted",
)


@dataclass
class DirectHandoffResult:
    ok: bool
    message: str


@dataclass
class UserRelayResult:
    ticket: Ticket
    is_banned: bool
    opened_now: bool


class TicketService:
    """Coordinates user tickets, Telegram Forum Topics, pinned control cards, and 1-on-1 handoffs."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        topics_service: ServiceTopicsManager | None = None,
        instagram_service: InstagramBridgeService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.topics_service = topics_service
        self.instagram_service = instagram_service
        self._user_locks: dict[int, asyncio.Lock] = {}

    def _get_lock(self, user_id: int) -> asyncio.Lock:
        lock = self._user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[user_id] = lock
        return lock

    async def _create_topic_and_card(self, bot: Bot, ticket: Ticket) -> Ticket:
        topic_name = build_topic_name(
            full_name=ticket.user_full_name,
            username=ticket.user_username,
            user_id=ticket.user_id,
            status=ticket.status,
            is_banned=ticket.is_banned,
        )
        forum_topic = await bot.create_forum_topic(
            chat_id=self.settings.admin_group_id,
            name=topic_name,
            icon_color=TOPIC_COLOR_BLUE,
        )
        topic_id = forum_topic.message_thread_id
        ticket = await self.db.set_ticket_topic(ticket.user_id, topic_id=topic_id, card_message_id=None)

        post = None
        if ticket.source_channel_id and ticket.source_post_id:
            post = await self.db.get_channel_post(ticket.source_channel_id, ticket.source_post_id)

        user_profile = await self.db.get_user(ticket.user_id)
        verify_status = user_profile.verify_status if user_profile else "none"

        card_msg = await bot.send_message(
            chat_id=self.settings.admin_group_id,
            message_thread_id=topic_id,
            text=render_ticket_card(ticket, post, verify_status=verify_status),
            reply_markup=build_ticket_card_keyboard(
                ticket,
                direct_enabled=self.settings.direct_enabled,
                ai_draft_enabled=self.settings.ai_draft_enabled,
            ),
            disable_web_page_preview=True,
        )
        await self.db.set_card_message_id(ticket.user_id, card_msg.message_id)
        ticket.card_message_id = card_msg.message_id

        try:
            await bot.pin_chat_message(
                chat_id=self.settings.admin_group_id,
                message_id=card_msg.message_id,
                disable_notification=True,
            )
        except TelegramBadRequest as exc:
            logger.warning("Could not pin card message in topic %s: %s", topic_id, exc)

        return ticket

    async def refresh_card_and_topic(
        self,
        bot: Bot,
        ticket: Ticket,
        *,
        resend_card: bool = False,
    ) -> None:
        if ticket.topic_id is None:
            return

        post = None
        if ticket.source_channel_id and ticket.source_post_id:
            post = await self.db.get_channel_post(ticket.source_channel_id, ticket.source_post_id)

        user_profile = await self.db.get_user(ticket.user_id)
        verify_status = user_profile.verify_status if user_profile else "none"

        card_text = render_ticket_card(ticket, post, verify_status=verify_status)
        card_markup = build_ticket_card_keyboard(
            ticket,
            direct_enabled=self.settings.direct_enabled,
            ai_draft_enabled=self.settings.ai_draft_enabled,
        )

        topic_name = build_topic_name(
            full_name=ticket.user_full_name,
            username=ticket.user_username,
            user_id=ticket.user_id,
            status=ticket.status,
            is_banned=ticket.is_banned,
        )
        try:
            await bot.edit_forum_topic(
                chat_id=self.settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                name=topic_name,
            )
        except TelegramBadRequest as exc:
            if "topic_not_modified" not in str(exc).lower():
                logger.debug("Could not edit topic title %s: %s", ticket.topic_id, exc)

        if not resend_card and ticket.card_message_id is not None:
            try:
                await bot.edit_message_text(
                    chat_id=self.settings.admin_group_id,
                    message_id=ticket.card_message_id,
                    text=card_text,
                    reply_markup=card_markup,
                    disable_web_page_preview=True,
                )
                return
            except TelegramBadRequest as exc:
                lowered = str(exc).lower()
                if "message is not modified" in lowered:
                    return
                logger.debug("Could not edit card message %s: %s", ticket.card_message_id, exc)

        try:
            card_msg = await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                text=card_text,
                reply_markup=card_markup,
                disable_web_page_preview=True,
            )
            await self.db.set_card_message_id(ticket.user_id, card_msg.message_id)
            ticket.card_message_id = card_msg.message_id
            try:
                await bot.pin_chat_message(
                    chat_id=self.settings.admin_group_id,
                    message_id=card_msg.message_id,
                    disable_notification=True,
                )
            except TelegramBadRequest:
                pass
        except TelegramBadRequest as exc:
            logger.warning("Failed to send refreshed card to topic %s: %s", ticket.topic_id, exc)

    async def ensure_topic(
        self,
        bot: Bot,
        user: User,
        *,
        source_channel_id: int | None = None,
        source_post_id: int | None = None,
        intent: str | None = None,
        brand: str | None = None,
        source: str | None = None,
    ) -> tuple[Ticket, bool, bool]:
        """
        Ensure a user has an active Forum Topic.
        Returns (ticket, created_now, reopened_now).
        """
        lock = self._get_lock(user.id)
        async with lock:
            ticket = await self.db.upsert_user_profile(
                user_id=user.id,
                user_full_name=user.full_name,
                user_username=user.username,
                source_channel_id=source_channel_id,
                source_post_id=source_post_id,
                intent=intent,
                brand=brand,
                source=source,
            )

            if ticket.topic_id is None:
                ticket = await self._create_topic_and_card(bot, ticket)
                if self.topics_service is not None:
                    await self.topics_service.notify_new_ticket(bot, ticket)
                return ticket, True, False

            reopened = False
            if ticket.status == "closed":
                try:
                    await bot.reopen_forum_topic(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                    )
                except TelegramBadRequest as exc:
                    if any(err in str(exc).lower() for err in _DELETED_TOPIC_ERRORS):
                        ticket = await self.db.update_ticket_status(ticket.user_id, status="new")
                        ticket = await self._create_topic_and_card(bot, ticket)
                        if self.topics_service is not None:
                            await self.topics_service.notify_new_ticket(bot, ticket)
                        return ticket, True, False
                    if "topic_not_modified" not in str(exc).lower():
                        logger.debug("Reopen topic notice: %s", exc)

                ticket = await self.db.update_ticket_status(
                    ticket.user_id,
                    status="new",
                    assigned_admin_id=None,
                    assigned_admin_name=None,
                    assigned_admin_username=None,
                )
                reopened = True
                await self.refresh_card_and_topic(bot, ticket)
                try:
                    await bot.send_message(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                        text=t("admin.reopened_by_user"),
                    )
                except TelegramBadRequest:
                    pass
                if self.topics_service is not None:
                    await self.topics_service.notify_new_ticket(bot, ticket)

            return ticket, False, reopened

    async def relay_user_message(self, bot: Bot, message: Message) -> UserRelayResult:
        """Forward/copy a user's private message into their admin Forum Topic."""
        assert message.from_user is not None
        user = message.from_user

        existing = await self.db.get_ticket_by_user(user.id)
        if existing and existing.is_banned:
            return UserRelayResult(ticket=existing, is_banned=True, opened_now=False)

        ticket, created, reopened = await self.ensure_topic(bot, user)
        if ticket.is_banned:
            return UserRelayResult(ticket=ticket, is_banned=True, opened_now=False)

        reply_params: ReplyParameters | None = None
        if message.reply_to_message is not None:
            mapped_topic_msg = await self.db.find_topic_msg_id(
                user.id, message.reply_to_message.message_id
            )
            if mapped_topic_msg is not None:
                reply_params = ReplyParameters(
                    message_id=mapped_topic_msg,
                    allow_sending_without_reply=True,
                )

        assert ticket.topic_id is not None
        try:
            copied = await bot.copy_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
                reply_parameters=reply_params,
            )
        except TelegramBadRequest as exc:
            if any(err in str(exc).lower() for err in _DELETED_TOPIC_ERRORS):
                logger.info(
                    "Topic %s for user %s was deleted; recreating.", ticket.topic_id, user.id
                )
                lock = self._get_lock(user.id)
                async with lock:
                    ticket = await self.db.update_ticket_status(ticket.user_id, status="new")
                    ticket = await self._create_topic_and_card(bot, ticket)
                assert ticket.topic_id is not None
                copied = await bot.copy_message(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=ticket.topic_id,
                    from_chat_id=message.chat.id,
                    message_id=message.message_id,
                )
                created = True
            else:
                raise

        await self.db.save_message_link(
            user_id=user.id,
            user_msg_id=message.message_id,
            topic_msg_id=copied.message_id,
        )

        user_text = (message.text or message.caption or "").strip() or None
        if created or reopened:
            await self.db.mark_ticket_reopened_for_sla(user.id, text=user_text)
        elif ticket.status == "new" and ticket.last_user_message_at is None:
            await self.db.mark_ticket_user_message(user.id, text=user_text)
        elif user_text:
            await self.db.mark_ticket_user_message(user.id, text=user_text)

        if not created:
            await self.refresh_card_and_topic(bot, ticket)

        return UserRelayResult(
            ticket=ticket,
            is_banned=False,
            opened_now=created or reopened,
        )

    async def notify_user_direct_request(self, bot: Bot, user: User) -> Ticket | None:
        """User explicitly asked for a 1-on-1 contact via /direct."""
        existing = await self.db.get_ticket_by_user(user.id)
        if existing and existing.is_banned:
            return None

        ticket, _, _ = await self.ensure_topic(bot, user)
        assert ticket.topic_id is not None
        await bot.send_message(
            chat_id=self.settings.admin_group_id,
            message_thread_id=ticket.topic_id,
            text=t("direct.topic_user_requested"),
            reply_markup=build_direct_request_keyboard(user.id),
        )
        return ticket

    async def relay_admin_message(
        self,
        bot: Bot,
        message: Message,
        ticket: Ticket,
    ) -> bool:
        """Copy an admin's message from the Forum Topic to the user (Telegram or Instagram)."""
        assert message.from_user is not None
        admin = message.from_user

        # External platform client (negative synthetic user_id, e.g. Instagram Direct)
        if ticket.user_id < 0:
            identity = await self.db.get_external_identity_by_synthetic_id(ticket.user_id)
            if identity is None or identity.platform != "instagram" or self.instagram_service is None:
                await message.reply(t("instagram.reply_not_configured"))
                return False
            reply_text = (message.text or message.caption or "").strip()
            if not reply_text:
                await message.reply(t("instagram.reply_text_only"))
                return False
            ok, err = await self.instagram_service.send_reply(identity.external_id, reply_text)
            if not ok:
                await message.reply(err or t("instagram.reply_not_configured"))
                return False
            await self.db.mark_ticket_admin_replied(ticket.user_id)
            if self.settings.auto_claim_on_reply and (
                ticket.assigned_admin_id is None or ticket.status in ("new", "closed")
            ):
                updated = await self.db.update_ticket_status(
                    ticket.user_id,
                    status="in_progress",
                    assigned_admin_id=admin.id,
                    assigned_admin_name=admin.full_name,
                    assigned_admin_username=admin.username,
                )
                await self.refresh_card_and_topic(bot, updated)
            return True

        reply_params: ReplyParameters | None = None
        if (
            message.reply_to_message is not None
            and message.reply_to_message.message_id != message.message_thread_id
        ):
            mapped_user_msg = await self.db.find_user_msg_id(
                ticket.user_id, message.reply_to_message.message_id
            )
            if mapped_user_msg is not None:
                reply_params = ReplyParameters(
                    message_id=mapped_user_msg,
                    allow_sending_without_reply=True,
                )

        try:
            copied = await bot.copy_message(
                chat_id=ticket.user_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
                reply_parameters=reply_params,
            )
        except TelegramForbiddenError:
            await message.reply(t("admin.delivery_blocked"))
            return False
        except TelegramBadRequest as exc:
            await message.reply(t("admin.delivery_failed", error=escape_html(str(exc))))
            return False

        await self.db.save_message_link(
            user_id=ticket.user_id,
            user_msg_id=copied.message_id,
            topic_msg_id=message.message_id,
        )
        await self.db.mark_ticket_admin_replied(ticket.user_id)

        if self.settings.auto_claim_on_reply and (
            ticket.assigned_admin_id is None or ticket.status in ("new", "closed")
        ):
            if ticket.status == "closed" and ticket.topic_id is not None:
                try:
                    await bot.reopen_forum_topic(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                    )
                except TelegramBadRequest:
                    pass
            updated = await self.db.update_ticket_status(
                ticket.user_id,
                status="in_progress",
                assigned_admin_id=admin.id,
                assigned_admin_name=admin.full_name,
                assigned_admin_username=admin.username,
            )
            await self.refresh_card_and_topic(bot, updated)

        return True

    async def send_admin_text_to_user(
        self,
        bot: Bot,
        ticket: Ticket,
        admin: User,
        text: str,
        *,
        source_topic_msg_id: int | None = None,
    ) -> tuple[bool, str | None]:
        """Send a plain/template text message from an admin to the user, updating SLA & claim."""
        if ticket.user_id < 0:
            identity = await self.db.get_external_identity_by_synthetic_id(ticket.user_id)
            if identity is None or identity.platform != "instagram" or self.instagram_service is None:
                return False, t("instagram.reply_not_configured")
            ok, err = await self.instagram_service.send_reply(identity.external_id, text)
            if not ok:
                return False, err
            await self.db.mark_ticket_admin_replied(ticket.user_id)
            return True, None

        try:
            sent = await bot.send_message(
                chat_id=ticket.user_id,
                text=escape_html(text),
            )
        except TelegramForbiddenError:
            return False, t("admin.delivery_blocked")
        except TelegramBadRequest as exc:
            return False, t("admin.delivery_failed", error=escape_html(str(exc)))

        if source_topic_msg_id is not None:
            await self.db.save_message_link(
                user_id=ticket.user_id,
                user_msg_id=sent.message_id,
                topic_msg_id=source_topic_msg_id,
            )
        await self.db.mark_ticket_admin_replied(ticket.user_id)

        if self.settings.auto_claim_on_reply and (
            ticket.assigned_admin_id is None or ticket.status in ("new", "closed")
        ):
            if ticket.status == "closed" and ticket.topic_id is not None:
                try:
                    await bot.reopen_forum_topic(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=ticket.topic_id,
                    )
                except TelegramBadRequest:
                    pass
            updated = await self.db.update_ticket_status(
                ticket.user_id,
                status="in_progress",
                assigned_admin_id=admin.id,
                assigned_admin_name=admin.full_name,
                assigned_admin_username=admin.username,
            )
            await self.refresh_card_and_topic(bot, updated)

        return True, None

    async def claim_ticket(self, bot: Bot, ticket: Ticket, admin: User) -> Ticket:
        new_status = "direct" if ticket.status == "direct" else "in_progress"
        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status=new_status,
            assigned_admin_id=admin.id,
            assigned_admin_name=admin.full_name,
            assigned_admin_username=admin.username,
        )
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=t("admin.claimed", admin=admin_label),
            )
        return updated

    async def unclaim_ticket(self, bot: Bot, ticket: Ticket, admin: User) -> Ticket:
        new_status = "closed" if ticket.status == "closed" else "new"
        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status=new_status,
            assigned_admin_id=None,
            assigned_admin_name=None,
            assigned_admin_username=None,
        )
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=t("admin.unclaimed", admin=admin_label),
            )
        return updated

    async def close_ticket(self, bot: Bot, ticket: Ticket, admin: User) -> Ticket:
        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status="closed",
            keep_assignee=True,
        )
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=t("admin.closed", admin=admin_label),
            )
            try:
                await bot.close_forum_topic(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=updated.topic_id,
                )
            except TelegramBadRequest as exc:
                if "topic_not_modified" not in str(exc).lower():
                    logger.warning("Could not close topic %s: %s", updated.topic_id, exc)
        return updated

    async def reopen_ticket(self, bot: Bot, ticket: Ticket, admin: User) -> Ticket:
        if ticket.topic_id is not None:
            try:
                await bot.reopen_forum_topic(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=ticket.topic_id,
                )
            except TelegramBadRequest as exc:
                if "topic_not_modified" not in str(exc).lower():
                    logger.warning("Could not reopen topic %s: %s", ticket.topic_id, exc)

        next_status = "in_progress" if ticket.assigned_admin_id else "new"
        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status=next_status,
            keep_assignee=True,
        )
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=t("admin.reopened", admin=admin_label),
            )
        return updated

    async def set_banned(self, bot: Bot, ticket: Ticket, admin: User, *, ban: bool) -> Ticket:
        updated = await self.db.set_banned(ticket.user_id, ban)
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            key = "admin.banned" if ban else "admin.unbanned"
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=t(key, admin=admin_label),
            )
        return updated

    async def initiate_direct_contact(
        self,
        bot: Bot,
        ticket: Ticket,
        admin: User,
        *,
        override_username: str | None = None,
    ) -> DirectHandoffResult:
        """Hand off the ticket to a 1-on-1 direct chat between `admin` and `ticket.user_id`."""
        if not self.settings.direct_enabled:
            return DirectHandoffResult(ok=False, message=t("direct.disabled"))

        contact_username: str | None = None
        if override_username:
            if not is_valid_telegram_username(override_username):
                return DirectHandoffResult(ok=False, message=t("direct.err_invalid_username"))
            contact_username = normalize_username(override_username)
        else:
            saved_contact = await self.db.get_admin_contact(admin.id)
            if saved_contact:
                contact_username = saved_contact.contact_username
            elif admin.username:
                contact_username = admin.username

        if contact_username:
            admin_contact_url = f"https://t.me/{contact_username}"
            user_btn_text = t("direct.user_btn_username", username=contact_username)
            admin_handle_text = f"@{escape_html(contact_username)}"
        else:
            admin_contact_url = f"tg://user?id={admin.id}"
            user_btn_text = t("direct.user_btn_name", first_name=admin.first_name)
            admin_handle_text = escape_html(admin.full_name)

        user_notice = t(
            "direct.user_notice",
            admin_name=escape_html(admin.full_name),
            admin_handle=admin_handle_text,
        )

        try:
            await bot.send_message(
                chat_id=ticket.user_id,
                text=user_notice,
                reply_markup=build_direct_user_keyboard(
                    button_text=user_btn_text,
                    contact_url=admin_contact_url,
                ),
            )
        except TelegramForbiddenError:
            return DirectHandoffResult(ok=False, message=t("direct.err_user_blocked"))
        except TelegramBadRequest as exc:
            if any(err in str(exc).lower() for err in _PRIVACY_ERRORS):
                return DirectHandoffResult(ok=False, message=t("direct.err_privacy"))
            return DirectHandoffResult(ok=False, message=t("direct.err_telegram", error=str(exc)))

        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status="direct",
            assigned_admin_id=admin.id,
            assigned_admin_name=admin.full_name,
            assigned_admin_username=contact_username or admin.username,
        )
        await self.refresh_card_and_topic(bot, updated)

        if updated.topic_id is not None:
            user_url = build_user_profile_url(updated.user_id, updated.user_username)
            admin_label = format_person_label(
                admin.full_name, contact_username or admin.username, admin.id
            )
            user_label = format_person_label(
                updated.user_full_name, updated.user_username, updated.user_id
            )

            topic_lines = [
                t("direct.topic_handoff_title"),
                "",
                t("direct.topic_handoff_admin", admin=admin_label),
                t("direct.topic_handoff_user", user=user_label, user_id=updated.user_id),
                "",
                t("direct.topic_handoff_sent"),
            ]
            if not updated.user_username:
                topic_lines.append(t("direct.topic_handoff_no_user_handle"))
            if not contact_username:
                topic_lines.append(t("direct.topic_handoff_tip_setcontact"))

            topic_text = "\n".join(topic_lines)
            try:
                await bot.send_message(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=updated.topic_id,
                    text=topic_text,
                    reply_markup=build_direct_admin_keyboard(
                        user_id=updated.user_id,
                        user_profile_url=user_url,
                    ),
                )
            except TelegramBadRequest as exc:
                if any(err in str(exc).lower() for err in _PRIVACY_ERRORS):
                    await bot.send_message(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=updated.topic_id,
                        text=topic_text,
                        reply_markup=build_direct_admin_keyboard(
                            user_id=updated.user_id,
                            user_profile_url=None,
                        ),
                    )
                else:
                    logger.warning("Failed to post direct handoff notice in topic: %s", exc)

        return DirectHandoffResult(ok=True, message=t("direct.ok_toast"))
