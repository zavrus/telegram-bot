from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import Message, ReplyParameters, User

from bot.config import Settings
from bot.database import Database, Ticket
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


@dataclass(slots=True)
class DirectHandoffResult:
    ok: bool
    message: str


@dataclass(slots=True)
class UserRelayResult:
    ticket: Ticket
    is_banned: bool
    opened_now: bool


class TicketService:
    """Coordinates user tickets, Telegram Forum Topics, pinned control cards, and 1-on-1 handoffs."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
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

        card_msg = await bot.send_message(
            chat_id=self.settings.admin_group_id,
            message_thread_id=topic_id,
            text=render_ticket_card(ticket, post),
            reply_markup=build_ticket_card_keyboard(ticket),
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

        card_text = render_ticket_card(ticket, post)
        card_markup = build_ticket_card_keyboard(ticket)

        # Update topic title to reflect status/name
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

        # Update or resend pinned card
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

        # Resend fresh card if requested or old card was deleted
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
            )

            if ticket.topic_id is None:
                ticket = await self._create_topic_and_card(bot, ticket)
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
                        text="🔄 <b>Пользователь снова написал — тема переоткрыта.</b>",
                    )
                except TelegramBadRequest:
                    pass

            return ticket, False, reopened

    async def relay_user_message(self, bot: Bot, message: Message) -> UserRelayResult:
        """
        Forward/copy a user's private message into their admin Forum Topic.
        """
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

        # Keep card fresh if user updated their profile name/username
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
            text=(
                "🤝 <b>Пользователь запросил переход в личный контакт 1-на-1.</b>\n"
                "Нажмите кнопку ниже, чтобы отправить ему ваш прямой контакт:"
            ),
            reply_markup=build_direct_request_keyboard(user.id),
        )
        return ticket

    async def relay_admin_message(
        self,
        bot: Bot,
        message: Message,
        ticket: Ticket,
    ) -> bool:
        """
        Copy an admin's message from the Forum Topic to the user.
        Returns True if delivered, False if failed (e.g., user blocked bot).
        """
        assert message.from_user is not None
        admin = message.from_user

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
            await message.reply(
                "⚠️ <b>Не удалось доставить сообщение:</b> пользователь заблокировал бота."
            )
            return False
        except TelegramBadRequest as exc:
            await message.reply(
                f"⚠️ <b>Не удалось доставить сообщение пользователю:</b> <code>{escape_html(str(exc))}</code>"
            )
            return False

        await self.db.save_message_link(
            user_id=ticket.user_id,
            user_msg_id=copied.message_id,
            topic_msg_id=message.message_id,
        )

        # Auto-claim if enabled and ticket is currently unassigned or new/closed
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
                text=f"✋ {admin_label} взял(а) обращение в работу.",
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
                text=f"↩️ {admin_label} снял(а) назначение с обращения.",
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
                text=f"✅ Обращение закрыто ({admin_label}). Если пользователь напишет снова, тема откроется автоматически.",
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
                text=f"🔓 Тема переоткрыта ({admin_label}).",
            )
        return updated

    async def set_banned(self, bot: Bot, ticket: Ticket, admin: User, *, ban: bool) -> Ticket:
        updated = await self.db.set_banned(ticket.user_id, ban)
        await self.refresh_card_and_topic(bot, updated)
        if updated.topic_id is not None:
            admin_label = format_person_label(admin.full_name, admin.username, admin.id)
            if ban:
                text = f"🚫 Пользователь заблокирован ({admin_label}). Его новые сообщения игнорируются."
            else:
                text = f"✅ Пользователь разблокирован ({admin_label})."
            await bot.send_message(
                chat_id=self.settings.admin_group_id,
                message_thread_id=updated.topic_id,
                text=text,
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
        """
        Hand off the ticket to a 1-on-1 direct chat between `admin` and `ticket.user_id`.
        """
        contact_username: str | None = None
        if override_username:
            if not is_valid_telegram_username(override_username):
                return DirectHandoffResult(
                    ok=False,
                    message="Некорректный @username. Пример: /direct @my_work_account",
                )
            contact_username = normalize_username(override_username)
        else:
            saved_contact = await self.db.get_admin_contact(admin.id)
            if saved_contact:
                contact_username = saved_contact.contact_username
            elif admin.username:
                contact_username = admin.username

        if contact_username:
            admin_contact_url = f"https://t.me/{contact_username}"
            user_btn_text = f"✉️ Написать @{contact_username} в ЛС"
            admin_handle_text = f"@{escape_html(contact_username)}"
        else:
            admin_contact_url = f"tg://user?id={admin.id}"
            user_btn_text = f"✉️ Написать {admin.first_name} в ЛС"
            admin_handle_text = escape_html(admin.full_name)

        user_notice = (
            f"🤝 <b>Переход в личный чат с администратором</b>\n\n"
            f"Администратор <b>{escape_html(admin.full_name)}</b> ({admin_handle_text}) "
            f"приглашает вас продолжить общение лично один на один.\n\n"
            f"Нажмите кнопку ниже, чтобы открыть личный диалог:"
        )

        # 1. Send direct link button to the user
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
            return DirectHandoffResult(
                ok=False,
                message="Пользователь заблокировал бота — отправить ему контакт не удалось.",
            )
        except TelegramBadRequest as exc:
            if any(err in str(exc).lower() for err in _PRIVACY_ERRORS):
                return DirectHandoffResult(
                    ok=False,
                    message=(
                        "У вас нет @username, а настройки приватности Telegram запрещают "
                        "переход по вашему ID. Установите @username в Telegram или задайте "
                        "рабочий аккаунт командой /setcontact @username (либо /direct @username)."
                    ),
                )
            return DirectHandoffResult(
                ok=False,
                message=f"Ошибка Telegram при отправке контакта пользователю: {exc}",
            )

        # 2. Update ticket status & assignee
        updated = await self.db.update_ticket_status(
            ticket.user_id,
            status="direct",
            assigned_admin_id=admin.id,
            assigned_admin_name=admin.full_name,
            assigned_admin_username=contact_username or admin.username,
        )
        await self.refresh_card_and_topic(bot, updated)

        # 3. Send direct profile link to the admin topic (handling user privacy safely)
        if updated.topic_id is not None:
            user_url = build_user_profile_url(updated.user_id, updated.user_username)
            admin_label = format_person_label(
                admin.full_name, contact_username or admin.username, admin.id
            )
            user_label = format_person_label(
                updated.user_full_name, updated.user_username, updated.user_id
            )

            topic_lines = [
                "🤝 <b>Диалог переведён в личный контакт 1-на-1</b>",
                "",
                f"<b>Администратор:</b> {admin_label}",
                f"<b>Пользователь:</b> {user_label} (<code>{updated.user_id}</code>)",
                "",
                "Пользователю отправлена кнопка для перехода к вам в ЛС.",
            ]
            if not updated.user_username:
                topic_lines.append(
                    "<i>ℹ️ У пользователя нет @username — если профиль не открывается напрямую, "
                    "он сам сможет написать вам первым по отправленной кнопке.</i>"
                )
            if not contact_username:
                topic_lines.append(
                    "<i>💡 Совет: задайте рабочий @username через /setcontact @username, "
                    "чтобы ссылка всегда открывалась на любых устройствах.</i>"
                )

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
                    # Retry without the tg://user button if the user restricts profile links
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

        return DirectHandoffResult(
            ok=True,
            message="Контакт отправлен пользователю, диалог переведён в 1-на-1.",
        )
