from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    ChatMemberAdministrator,
    ChatMemberOwner,
    Message,
    MessageOriginChannel,
)

from bot.config import Settings
from bot.database import Database
from bot.utils import escape_html, is_valid_telegram_username, normalize_username

logger = logging.getLogger(__name__)

router = Router(name="admin_general")


def _is_authorized_admin_group(message: Message, settings: Settings) -> bool:
    if message.chat.id != settings.admin_group_id:
        return False
    if message.from_user is None or message.from_user.is_bot:
        return False
    return settings.is_admin_allowed(message.from_user.id)


@router.message(
    Command("chatid"),
    F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}),
)
async def cmd_chatid(message: Message, settings: Settings) -> None:
    """
    Show current chat ID (and forwarded channel ID when replying to a forwarded channel post).
    Helpful during initial bot setup.
    """
    if settings.admin_group_id != 0 and message.chat.id != settings.admin_group_id:
        return
    if message.from_user is None or message.from_user.is_bot:
        return
    if settings.admin_group_id != 0 and not settings.is_admin_allowed(message.from_user.id):
        return

    lines = [
        f"<b>ID этого чата:</b> <code>{message.chat.id}</code>",
        f"<b>Тип чата:</b> <code>{escape_html(str(message.chat.type))}</code>",
    ]
    if message.message_thread_id is not None:
        lines.append(f"<b>ID темы (thread):</b> <code>{message.message_thread_id}</code>")

    reply = message.reply_to_message
    if reply is not None and isinstance(reply.forward_origin, MessageOriginChannel):
        ch = reply.forward_origin.chat
        lines.extend(
            [
                "",
                "<b>Пересланный канал:</b>",
                f"• Название: {escape_html(ch.title or 'Без названия')}",
                f"• CHANNEL_ID: <code>{ch.id}</code>",
            ]
        )
    else:
        lines.append(
            "\n<i>💡 Чтобы узнать ID канала, перешлите сюда любой пост из канала и ответьте на него командой /chatid.</i>"
        )

    await message.reply("\n".join(lines))


@router.message(Command("setcontact"))
async def cmd_setcontact(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    """Save or clear a custom @username used when this admin transitions a ticket to 1-on-1."""
    if not _is_authorized_admin_group(message, settings) or message.from_user is None:
        return

    arg = (command.args or "").strip()
    if not arg:
        saved = await db.get_admin_contact(message.from_user.id)
        current = (
            f"@{escape_html(saved.contact_username)} (задан вручную)"
            if saved
            else (
                f"@{escape_html(message.from_user.username)} (из профиля Telegram)"
                if message.from_user.username
                else "не задан (у аккаунта нет @username)"
            )
        )
        await message.reply(
            f"<b>Ваш контакт для перехода в ЛС 1-на-1:</b> {current}\n\n"
            "Чтобы задать рабочий @username:\n"
            "<code>/setcontact @ваш_username</code>\n"
            "Чтобы сбросить на стандартный:\n"
            "<code>/setcontact clear</code>"
        )
        return

    if arg.lower() in {"clear", "reset", "none", "-"}:
        await db.clear_admin_contact(message.from_user.id)
        await message.reply("✅ Пользовательский контакт сброшен. Будет использоваться ваш профиль Telegram.")
        return

    token = arg.split()[0]
    if not is_valid_telegram_username(token):
        await message.reply("⚠️ Некорректный @username. Пример: <code>/setcontact @manager_account</code>")
        return

    clean = normalize_username(token)
    await db.set_admin_contact(
        admin_id=message.from_user.id,
        contact_username=clean,
        display_name=message.from_user.full_name,
    )
    await message.reply(
        f"✅ Сохранено! При нажатии «Перейти в ЛС 1-на-1» пользователи получат ссылку на <b>@{escape_html(clean)}</b>."
    )


@router.message(Command("stats"))
async def cmd_stats(
    message: Message,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return

    stats = await db.get_stats()
    lines = [
        "<b>📊 Статистика обращений</b>",
        "",
        f"• Всего тем: <b>{stats.total}</b>",
        f"• 🆕 Новые: <b>{stats.new}</b>",
        f"• 🛠 В работе: <b>{stats.in_progress}</b>",
        f"• 🤝 В личном контакте (1-на-1): <b>{stats.direct}</b>",
        f"• ✅ Закрытые: <b>{stats.closed}</b>",
        f"• 🚫 Заблокированные: <b>{stats.banned}</b>",
    ]
    if stats.by_admin:
        lines.append("\n<b>Активные обращения по админам:</b>")
        for label, count in stats.by_admin:
            lines.append(f"• {escape_html(label)}: <b>{count}</b>")

    await message.reply("\n".join(lines))


@router.message(Command("status"))
async def cmd_status(
    message: Message,
    bot: Bot,
    settings: Settings,
) -> None:
    """Verify Telegram permissions in the admin forum group and monitored channels."""
    if not _is_authorized_admin_group(message, settings):
        return

    me = await bot.get_me()
    lines = ["<b>🩺 Диагностика бота</b>", ""]

    # 1. Check admin group
    try:
        group = await bot.get_chat(settings.admin_group_id)
        member = await bot.get_chat_member(settings.admin_group_id, me.id)
        is_forum = bool(getattr(group, "is_forum", False))
        can_manage_topics = isinstance(member, ChatMemberOwner) or (
            isinstance(member, ChatMemberAdministrator) and bool(member.can_manage_topics)
        )
        can_pin = isinstance(member, ChatMemberOwner) or (
            isinstance(member, ChatMemberAdministrator) and bool(member.can_pin_messages)
        )
        lines.append(f"<b>Админ-группа:</b> {escape_html(group.title or str(group.id))}")
        lines.append(f"  {'✅' if is_forum else '❌'} Режим Тем (Forum Topics)")
        lines.append(f"  {'✅' if can_manage_topics else '❌'} Право управления темами")
        lines.append(f"  {'✅' if can_pin else '⚠️'} Право закрепления сообщений")
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        lines.append(f"❌ <b>Админ-группа:</b> ошибка доступа ({escape_html(str(exc))})")

    # 2. Check channels
    lines.append("")
    if not settings.channel_ids:
        lines.append("⚠️ <b>Каналы:</b> CHANNEL_IDS не задан в .env")
    else:
        lines.append(f"<b>Каналы ({len(settings.channel_ids)}):</b>")
        for ch_id in sorted(settings.channel_ids):
            try:
                ch = await bot.get_chat(ch_id)
                member = await bot.get_chat_member(ch_id, me.id)
                can_edit = isinstance(member, ChatMemberOwner) or (
                    isinstance(member, ChatMemberAdministrator) and bool(member.can_edit_messages)
                )
                title = escape_html(ch.title or str(ch_id))
                lines.append(
                    f"  {'✅' if can_edit else '❌'} {title} (<code>{ch_id}</code>) — "
                    + ("может добавлять кнопку" if can_edit else "нет права редактирования постов!")
                )
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                lines.append(f"  ❌ <code>{ch_id}</code> — нет доступа ({escape_html(str(exc))})")

    lines.extend(
        [
            "",
            f"<b>Кнопка в канале:</b> {escape_html(settings.channel_button_text)}",
            f"<b>Автоподпись постов:</b> {'вкл' if settings.auto_sign_channel_posts else 'выкл'}",
            f"<b>Авто-назначение при ответе:</b> {'вкл' if settings.auto_claim_on_reply else 'выкл'}",
        ]
    )

    await message.reply("\n".join(lines))


@router.message(Command("adminhelp"))
async def cmd_admin_help(message: Message, settings: Settings) -> None:
    if not _is_authorized_admin_group(message, settings):
        return

    await message.reply(
        "<b>🛠 Команды для администраторов</b>\n\n"
        "<b>Внутри темы пользователя:</b>\n"
        "• Обычное сообщение / медиа — отправляется пользователю\n"
        "• <code># текст</code> или <code>! текст</code> — внутренняя заметка (пользователь не увидит)\n"
        "• /claim — взять обращение в работу\n"
        "• /unclaim — снять назначение\n"
        "• /direct [@username] — перевести диалог в ЛС 1-на-1\n"
        "• /close — закрыть тему\n"
        "• /reopen — открыть тему снова\n"
        "• /ban / /unban — заблокировать / разблокировать пользователя\n"
        "• /info — продублировать карточку обращения вниз темы\n\n"
        "<b>Общие команды в админ-группе:</b>\n"
        "• /setcontact @username — задать рабочий @username для перехода в ЛС\n"
        "• /stats — статистика по обращениям и админам\n"
        "• /status — проверка прав бота в группе и каналах\n"
        "• /chatid — узнать ID группы или пересланного канала"
    )
