from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import ContentType, Message

from bot.config import Settings
from bot.database import Database
from bot.services.ticket_service import TicketService
from bot.utils import build_post_link, decode_start_payload, escape_html, truncate_text

logger = logging.getLogger(__name__)

router = Router(name="user")
router.message.filter(F.chat.type == ChatType.PRIVATE)

_USER_RELAYABLE_TYPES = {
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


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    bot: Bot,
    settings: Settings,
    db: Database,
    ticket_service: TicketService,
) -> None:
    assert message.from_user is not None
    user = message.from_user

    parsed = decode_start_payload(command.args)
    src_channel_id = parsed[0] if parsed else None
    src_post_id = parsed[1] if parsed else None

    ticket = await db.upsert_user_profile(
        user_id=user.id,
        user_full_name=user.full_name,
        user_username=user.username,
        source_channel_id=src_channel_id,
        source_post_id=src_post_id,
    )

    if ticket.is_banned:
        return

    # If returning user already has a topic and came from a specific post, log context in their topic
    if ticket.topic_id is not None and src_channel_id is not None and src_post_id is not None:
        post = await db.get_channel_post(src_channel_id, src_post_id)
        post_url = build_post_link(
            src_channel_id,
            src_post_id,
            post.channel_username if post else None,
        )
        note_lines = [f'📌 Пользователь перешёл с <a href="{post_url}">поста #{src_post_id}</a>.']
        if post and post.preview_text:
            note_lines.append(f"<i>«{escape_html(truncate_text(post.preview_text, 120))}»</i>")
        try:
            await bot.send_message(
                chat_id=settings.admin_group_id,
                message_thread_id=ticket.topic_id,
                text="\n".join(note_lines),
                disable_web_page_preview=True,
            )
            await ticket_service.refresh_card_and_topic(bot, ticket)
        except TelegramBadRequest as exc:
            logger.debug("Could not post source-post update to topic %s: %s", ticket.topic_id, exc)

    if src_post_id is not None:
        greeting = settings.welcome_from_post_text
    else:
        greeting = settings.welcome_text

    await message.answer(
        f"{escape_html(greeting)}\n\n"
        "<i>Если хотите пообщаться с администратором лично один на один, отправьте команду /direct.</i>"
    )


@router.message(Command("direct"))
async def cmd_user_direct(
    message: Message,
    bot: Bot,
    ticket_service: TicketService,
) -> None:
    assert message.from_user is not None
    ticket = await ticket_service.notify_user_direct_request(bot, message.from_user)
    if ticket is None:
        return
    await message.answer(
        "🤝 Запрос на переход в личный чат отправлен администраторам. "
        "Как только администратор подключится, вам придёт кнопка для перехода в личные сообщения."
    )


@router.message(Command("help"))
async def cmd_user_help(message: Message) -> None:
    await message.answer(
        "<b>Как связаться с администрацией:</b>\n\n"
        "• Просто отправьте сюда текст, фото, видео, голосовое или файл — "
        "ваше сообщение сразу попадёт команде администраторов.\n"
        "• Ответы администраторов придут прямо в этот чат.\n"
        "• Команда /direct — запросить переход в личный контакт 1-на-1 с администратором."
    )


@router.message(F.content_type.in_(_USER_RELAYABLE_TYPES))
async def handle_user_message(
    message: Message,
    bot: Bot,
    ticket_service: TicketService,
) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return

    result = await ticket_service.relay_user_message(bot, message)
    if result.is_banned:
        return

    if result.opened_now:
        await message.answer(
            "✅ Ваше сообщение передано администрации. Мы ответим вам здесь в ближайшее время."
        )
