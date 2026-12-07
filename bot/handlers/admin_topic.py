from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, ContentType, Message

from bot.config import Settings
from bot.database import Database, Ticket
from bot.keyboards import TicketAction
from bot.services.ticket_service import TicketService
from bot.utils import is_internal_note

logger = logging.getLogger(__name__)

router = Router(name="admin_topic")

_ADMIN_RELAYABLE_TYPES = {
    ContentType.TEXT,
    ContentType.PHOTO,
    ContentType.VIDEO,
    ContentType.ANIMATION,
    ContentType.DOCUMENT,
    ContentType.AUDIO,
    ContentType.VOICE,
    ContentType.VIDEO_NOTE,
    ContentType.STICKER,
    ContentType.LOCATION,
    ContentType.VENUE,
    ContentType.CONTACT,
    ContentType.POLL,
}


async def _get_topic_ticket(message: Message, settings: Settings, db: Database) -> Ticket | None:
    if message.chat.id != settings.admin_group_id:
        return None
    if message.message_thread_id is None:
        return None
    if message.from_user is None or message.from_user.is_bot:
        return None
    if not settings.is_admin_allowed(message.from_user.id):
        return None
    return await db.get_ticket_by_topic(message.message_thread_id)


# === Inline button callbacks on ticket cards & handoff notices ===


@router.callback_query(TicketAction.filter())
async def handle_ticket_callback(
    callback: CallbackQuery,
    callback_data: TicketAction,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer("Недоступно в этом чате.", show_alert=True)
        return

    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer("У вас нет прав администратора.", show_alert=True)
        return

    ticket = await db.get_ticket_by_user(callback_data.user_id)
    if ticket is None:
        await callback.answer("Обращение не найдено в базе.", show_alert=True)
        return

    action = callback_data.action
    admin = callback.from_user

    if action == "claim":
        await ticket_service.claim_ticket(bot, ticket, admin)
        await callback.answer("Вы взяли обращение в работу.")
    elif action == "unclaim":
        await ticket_service.unclaim_ticket(bot, ticket, admin)
        await callback.answer("Назначение снято.")
    elif action == "direct":
        res = await ticket_service.initiate_direct_contact(bot, ticket, admin)
        await callback.answer(res.message, show_alert=not res.ok)
    elif action == "close":
        await ticket_service.close_ticket(bot, ticket, admin)
        await callback.answer("Тема закрыта.")
    elif action == "reopen":
        await ticket_service.reopen_ticket(bot, ticket, admin)
        await callback.answer("Тема переоткрыта.")
    elif action == "ban":
        await ticket_service.set_banned(bot, ticket, admin, ban=True)
        await callback.answer("Пользователь заблокирован.")
    elif action == "unban":
        await ticket_service.set_banned(bot, ticket, admin, ban=False)
        await callback.answer("Пользователь разблокирован.")
    else:
        await callback.answer("Неизвестное действие.")


# === Topic slash commands ===


@router.message(Command("claim"))
async def cmd_claim(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.claim_ticket(bot, ticket, message.from_user)


@router.message(Command("unclaim"))
async def cmd_unclaim(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.unclaim_ticket(bot, ticket, message.from_user)


@router.message(Command("direct"))
async def cmd_direct(
    message: Message,
    command: CommandObject,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    override_username = command.args.strip().split()[0] if command.args and command.args.strip() else None
    res = await ticket_service.initiate_direct_contact(
        bot,
        ticket,
        message.from_user,
        override_username=override_username,
    )
    if not res.ok:
        await message.reply(f"⚠️ {res.message}")


@router.message(Command("close"))
async def cmd_close(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.close_ticket(bot, ticket, message.from_user)


@router.message(Command("reopen"))
async def cmd_reopen(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.reopen_ticket(bot, ticket, message.from_user)


@router.message(Command("ban"))
async def cmd_ban(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.set_banned(bot, ticket, message.from_user, ban=True)


@router.message(Command("unban"))
async def cmd_unban(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return
    await ticket_service.set_banned(bot, ticket, message.from_user, ban=False)


@router.message(Command("info"))
async def cmd_info(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None:
        return
    await ticket_service.refresh_card_and_topic(bot, ticket, resend_card=True)


# === Admin message relay (Topic -> User) ===


@router.message(F.content_type.in_(_ADMIN_RELAYABLE_TYPES))
async def handle_admin_topic_message(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    if message.chat.id != settings.admin_group_id:
        return
    if message.message_thread_id is None:
        return
    if message.from_user is None or message.from_user.is_bot:
        return
    if not settings.is_admin_allowed(message.from_user.id):
        return

    # Ignore commands (any unrecognized /cmd) and internal admin notes (# or !)
    raw_text = message.text or message.caption or ""
    if raw_text.lstrip().startswith("/") or is_internal_note(raw_text):
        return

    ticket = await db.get_ticket_by_topic(message.message_thread_id)
    if ticket is None:
        # Not a user support topic (e.g., an internal admin discussion topic) — ignore
        return

    try:
        await ticket_service.relay_admin_message(bot, message, ticket)
    except TelegramBadRequest as exc:
        logger.exception("Unexpected error relaying admin message in topic %s: %s", ticket.topic_id, exc)
