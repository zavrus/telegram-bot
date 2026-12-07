from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
)

from bot.config import Settings, load_settings
from bot.database import Database
from bot.handlers import register_routers
from bot.services.ticket_service import TicketService

logger = logging.getLogger(__name__)


async def _configure_bot_commands(bot: Bot, settings: Settings) -> None:
    private_commands = [
        BotCommand(command="start", description="Начать диалог с администрацией"),
        BotCommand(command="direct", description="Запросить личный контакт 1-на-1"),
        BotCommand(command="help", description="Как работает связь с администрацией"),
    ]
    admin_commands = [
        BotCommand(command="claim", description="Взять обращение в работу"),
        BotCommand(command="unclaim", description="Снять назначение с обращения"),
        BotCommand(command="direct", description="Перевести диалог в ЛС 1-на-1"),
        BotCommand(command="close", description="Закрыть тему обращения"),
        BotCommand(command="reopen", description="Переоткрыть тему обращения"),
        BotCommand(command="info", description="Показать карточку обращения"),
        BotCommand(command="ban", description="Заблокировать пользователя"),
        BotCommand(command="unban", description="Разблокировать пользователя"),
        BotCommand(command="setcontact", description="Задать свой @username для ЛС"),
        BotCommand(command="stats", description="Статистика обращений"),
        BotCommand(command="status", description="Проверка прав бота в группе и каналах"),
        BotCommand(command="chatid", description="Узнать ID чата или пересланного канала"),
        BotCommand(command="adminhelp", description="Справка по командам админов"),
    ]

    try:
        await bot.set_my_commands(private_commands, scope=BotCommandScopeAllPrivateChats())
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning("Could not set private bot commands: %s", exc)

    if settings.admin_group_id != 0:
        try:
            await bot.set_my_commands(
                admin_commands,
                scope=BotCommandScopeChat(chat_id=settings.admin_group_id),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning(
                "Could not set admin group commands for %s: %s",
                settings.admin_group_id,
                exc,
            )


async def run_bot() -> None:
    settings = load_settings()

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stdout,
    )

    if settings.admin_group_id == 0:
        logger.warning(
            "ADMIN_GROUP_ID is 0! Add the bot to your admin supergroup and send /chatid "
            "to discover the group ID, then set ADMIN_GROUP_ID in .env and restart."
        )
    if not settings.channel_ids:
        logger.warning(
            "CHANNEL_IDS is empty! Channel post auto-signing is idle until CHANNEL_IDS is configured."
        )

    db = Database(settings.database_path)
    await db.connect()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()

    ticket_service = TicketService(db=db, settings=settings)

    try:
        me = await bot.get_me()
        if not me.username:
            raise RuntimeError("Bot account must have a username.")

        logger.info("Starting bot @%s (id=%s)", me.username, me.id)

        dp["settings"] = settings
        dp["db"] = db
        dp["ticket_service"] = ticket_service
        dp["bot_username"] = me.username

        register_routers(dp)
        await _configure_bot_commands(bot, settings)

        await dp.start_polling(
            bot,
            allowed_updates=["message", "channel_post", "callback_query"],
        )
    finally:
        await bot.session.close()
        await db.close()
        logger.info("Bot stopped cleanly.")


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
