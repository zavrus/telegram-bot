from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, ContentType, Message

from bot.config import Settings
from bot.database import Database, Ticket
from bot.i18n import t
from bot.keyboards import TicketAction
from bot.services.ai_draft_service import AIDraftService
from bot.services.ticket_service import TicketService
from bot.templates import TemplateRegistry
from bot.utils import escape_html, is_internal_note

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


async def _post_ai_draft_in_topic(
    *,
    bot: Bot,
    settings: Settings,
    db: Database,
    ai_draft_service: AIDraftService | None,
    ticket: Ticket,
    override_question: str | None = None,
) -> tuple[bool, str]:
    """Generate and post a draft reply ONLY inside the admin topic (never auto-sends to client)."""
    if not settings.ai_draft_enabled or ai_draft_service is None:
        return False, t("ai_draft.disabled")

    question = (override_question or "").strip() or (ticket.last_user_text or "").strip()
    if not question:
        return False, t("ai_draft.no_context")

    profile = await db.get_user(ticket.user_id)
    is_verified = bool(profile and profile.verify_status == "approved")

    draft = await ai_draft_service.generate_draft(
        question=question,
        ticket=ticket,
        is_verified=is_verified,
    )
    if not draft:
        return False, t("ai_draft.failed")

    if ticket.topic_id is not None:
        await bot.send_message(
            chat_id=settings.admin_group_id,
            message_thread_id=ticket.topic_id,
            text=(
                f"{t('ai_draft.header')}\n\n"
                f"<blockquote>{escape_html(draft)}</blockquote>\n\n"
                f"{t('ai_draft.footer')}"
            ),
        )
    return True, t("ai_draft.generating")


@router.callback_query(TicketAction.filter())
async def handle_ticket_callback(
    callback: CallbackQuery,
    callback_data: TicketAction,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
    ai_draft_service: AIDraftService | None = None,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return

    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return

    ticket = await db.get_ticket_by_user(callback_data.user_id)
    if ticket is None:
        await callback.answer(t("admin.ticket_not_found"), show_alert=True)
        return

    action = callback_data.action
    admin = callback.from_user

    if action == "claim":
        await ticket_service.claim_ticket(bot, ticket, admin)
        await callback.answer(t("admin.claimed_toast"))
    elif action == "unclaim":
        await ticket_service.unclaim_ticket(bot, ticket, admin)
        await callback.answer(t("admin.unclaimed_toast"))
    elif action == "direct":
        res = await ticket_service.initiate_direct_contact(bot, ticket, admin)
        await callback.answer(res.message, show_alert=not res.ok)
    elif action == "close":
        await ticket_service.close_ticket(bot, ticket, admin)
        await callback.answer(t("admin.closed_toast"))
    elif action == "reopen":
        await ticket_service.reopen_ticket(bot, ticket, admin)
        await callback.answer(t("admin.reopened_toast"))
    elif action == "ban":
        await ticket_service.set_banned(bot, ticket, admin, ban=True)
        await callback.answer(t("admin.banned_toast"))
    elif action == "unban":
        await ticket_service.set_banned(bot, ticket, admin, ban=False)
        await callback.answer(t("admin.unbanned_toast"))
    elif action == "draft":
        ok, feedback = await _post_ai_draft_in_topic(
            bot=bot,
            settings=settings,
            db=db,
            ai_draft_service=ai_draft_service,
            ticket=ticket,
        )
        await callback.answer(feedback, show_alert=not ok)
    else:
        await callback.answer(t("admin.unknown_action"))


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
    override_username = (
        command.args.strip().split()[0] if command.args and command.args.strip() else None
    )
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


@router.message(Command("t"))
async def cmd_send_template(
    message: Message,
    command: CommandObject,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
    template_registry: TemplateRegistry,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None or message.from_user is None:
        return

    code = (command.args or "").strip().split()[0] if (command.args and command.args.strip()) else ""
    if not code:
        await message.reply(t("templates.usage"))
        return

    body = template_registry.get(code)
    if body is None:
        await message.reply(t("templates.not_found", code=escape_html(code)))
        return

    ok, err = await ticket_service.send_admin_text_to_user(
        bot,
        ticket,
        message.from_user,
        body,
        source_topic_msg_id=message.message_id,
    )
    if ok:
        await message.reply(t("templates.sent", code=escape_html(code.lower())))
    elif err:
        await message.reply(err)


@router.message(Command("draft"))
async def cmd_ai_draft(
    message: Message,
    command: CommandObject,
    bot: Bot,
    settings: Settings,
    db: Database,
    ai_draft_service: AIDraftService | None = None,
) -> None:
    ticket = await _get_topic_ticket(message, settings, db)
    if ticket is None:
        return
    ok, feedback = await _post_ai_draft_in_topic(
        bot=bot,
        settings=settings,
        db=db,
        ai_draft_service=ai_draft_service,
        ticket=ticket,
        override_question=command.args,
    )
    if not ok:
        await message.reply(feedback)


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

    raw_text = message.text or message.caption or ""
    if raw_text.lstrip().startswith("/") or is_internal_note(raw_text):
        return

    ticket = await db.get_ticket_by_topic(message.message_thread_id)
    if ticket is None:
        return

    try:
        await ticket_service.relay_admin_message(bot, message, ticket)
    except TelegramBadRequest as exc:
        logger.exception(
            "Unexpected error relaying admin message in topic %s: %s", ticket.topic_id, exc
        )
