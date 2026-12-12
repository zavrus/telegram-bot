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
    ErrorEvent,
)

from bot.catalog import BrandRegistry, Catalog
from bot.config import Settings, load_settings
from bot.database import Database
from bot.fsm_storage import SQLiteFSMStorage
from bot.handlers import register_routers
from bot.i18n import init_locale_store, t
from bot.services.ai_draft_service import AIDraftService
from bot.services.backup_service import BackupService
from bot.services.broadcast_service import BroadcastService
from bot.services.export_service import ExportService
from bot.services.instagram_service import InstagramBridgeService
from bot.services.n8n_webhook_service import N8NWebhookService
from bot.services.novaposhta_service import NovaPoshtaClient
from bot.services.order_service import OrderService
from bot.services.reserve_service import ReserveCopyService
from bot.services.schedule_service import ScheduleService
from bot.services.ticket_service import TicketService
from bot.services.topics_service import ServiceTopicsManager
from bot.services.verify_service import VerifyService
from bot.templates import TemplateRegistry

logger = logging.getLogger(__name__)


async def _configure_bot_commands(bot: Bot, settings: Settings) -> None:
    private_commands = [
        BotCommand(command="start", description=t("commands.private.start")),
        BotCommand(command="order", description=t("commands.private.order")),
        BotCommand(command="orders", description=t("commands.private.orders")),
        BotCommand(command="catalog", description=t("commands.private.catalog")),
        BotCommand(command="protocols", description=t("commands.private.protocols")),
        BotCommand(command="price", description=t("commands.private.price")),
        BotCommand(command="work", description=t("commands.private.work")),
        BotCommand(command="help", description=t("commands.private.help")),
    ]
    if settings.direct_enabled:
        private_commands.append(
            BotCommand(command="direct", description=t("commands.private.direct"))
        )

    admin_commands = [
        BotCommand(command="claim", description=t("commands.admin.claim")),
        BotCommand(command="unclaim", description=t("commands.admin.unclaim")),
        BotCommand(command="close", description=t("commands.admin.close")),
        BotCommand(command="reopen", description=t("commands.admin.reopen")),
        BotCommand(command="info", description=t("commands.admin.info")),
        BotCommand(command="ban", description=t("commands.admin.ban")),
        BotCommand(command="unban", description=t("commands.admin.unban")),
        BotCommand(command="setprice", description=t("commands.admin.setprice")),
        BotCommand(command="setcatalog", description=t("commands.admin.setcatalog")),
        BotCommand(command="catalogs", description=t("commands.admin.catalogs")),
        BotCommand(command="delcatalog", description=t("commands.admin.delcatalog")),
        BotCommand(command="t", description=t("commands.admin.t")),
        BotCommand(command="templates", description=t("commands.admin.templates")),
        BotCommand(command="broadcast", description=t("commands.admin.broadcast")),
        BotCommand(command="export", description=t("commands.admin.export")),
        BotCommand(command="backup", description=t("commands.admin.backup")),
        BotCommand(command="stats", description=t("commands.admin.stats")),
        BotCommand(command="status", description=t("commands.admin.status")),
        BotCommand(command="guide", description=t("commands.admin.guide")),
        BotCommand(command="channelpost", description=t("commands.admin.channelpost")),
        BotCommand(command="chatid", description=t("commands.admin.chatid")),
        BotCommand(command="adminhelp", description=t("commands.admin.adminhelp")),
    ]
    if settings.ai_draft_enabled:
        admin_commands.append(BotCommand(command="draft", description=t("commands.admin.draft")))
    if settings.direct_enabled:
        admin_commands.insert(
            2, BotCommand(command="direct", description=t("commands.admin.direct"))
        )
        admin_commands.append(
            BotCommand(command="setcontact", description=t("commands.admin.setcontact"))
        )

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
    # Initialize locale store from configured path (locales/uk.yaml for UA, locales/en.yaml for EU)
    init_locale_store(settings.locale_path)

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
    storage = SQLiteFSMStorage(db=db, ttl_hours=24)
    dp = Dispatcher(storage=storage)

    brand_registry = BrandRegistry(settings.brands_path)
    catalog = Catalog(settings.catalog_path)
    template_registry = TemplateRegistry(settings.templates_path)
    topics_service = ServiceTopicsManager(db=db, settings=settings)
    ticket_service = TicketService(db=db, settings=settings, topics_service=topics_service)
    instagram_service = InstagramBridgeService(
        db=db, settings=settings, ticket_service=ticket_service
    )
    ticket_service.instagram_service = instagram_service
    export_service = ExportService(settings=settings, topics_service=topics_service)
    order_service = OrderService(
        db=db,
        settings=settings,
        ticket_service=ticket_service,
        topics_service=topics_service,
        export_service=export_service,
    )
    verify_service = VerifyService(
        db=db,
        settings=settings,
        catalog=catalog,
        ticket_service=ticket_service,
        topics_service=topics_service,
    )

    np_client = NovaPoshtaClient(settings.nova_poshta_api_key)
    reserve_service = ReserveCopyService(settings=settings)
    n8n_webhook_service = N8NWebhookService(
        db=db,
        settings=settings,
        brand_registry=brand_registry,
        reserve_service=reserve_service,
    )
    backup_service = BackupService(db=db, settings=settings, topics_service=topics_service)
    broadcast_service = BroadcastService(rate_per_second=25.0)
    ai_draft_service = AIDraftService(settings=settings, catalog=catalog)
    schedule_service = ScheduleService(
        db=db,
        settings=settings,
        topics_service=topics_service,
        np_client=np_client,
        order_service=order_service,
        backup_service=backup_service,
        catalog=catalog,
    )

    @dp.errors()
    async def handle_unhandled_error(event: ErrorEvent) -> None:
        logger.exception("Unhandled error in update %s: %s", event.update.update_id, event.exception)
        await topics_service.report_error(
            bot,
            source=type(event.exception).__name__,
            error_text=str(event.exception),
        )

    try:
        me = await bot.get_me()
        if not me.username:
            raise RuntimeError("Bot account must have a username.")

        logger.info("Starting bot @%s (id=%s)", me.username, me.id)

        dp["settings"] = settings
        dp["db"] = db
        dp["topics_service"] = topics_service
        dp["ticket_service"] = ticket_service
        dp["order_service"] = order_service
        dp["verify_service"] = verify_service
        dp["schedule_service"] = schedule_service
        dp["np_client"] = np_client
        dp["reserve_service"] = reserve_service
        dp["backup_service"] = backup_service
        dp["broadcast_service"] = broadcast_service
        dp["ai_draft_service"] = ai_draft_service
        dp["export_service"] = export_service
        dp["brand_registry"] = brand_registry
        dp["catalog"] = catalog
        dp["template_registry"] = template_registry
        dp["bot_username"] = me.username

        register_routers(dp)
        await _configure_bot_commands(bot, settings)
        await topics_service.ensure_all_topics(bot, include_cases=True)
        await topics_service.ensure_pinned_admin_guide(bot, me.username)
        if settings.ig_webhook_enabled and settings.n8n_webhook_enabled and settings.ig_webhook_port == settings.webhook_port:
            shared_app = instagram_service.build_web_app(bot)
            n8n_webhook_service.register_routes(shared_app, bot, me.username)
            await n8n_webhook_service.start_server(bot, me.username, app=shared_app)
        else:
            await instagram_service.start_server(bot)
            await n8n_webhook_service.start_server(bot, me.username)
        schedule_service.start(bot)

        await dp.start_polling(
            bot,
            allowed_updates=["message", "channel_post", "callback_query"],
        )
    finally:
        await instagram_service.stop_server()
        await n8n_webhook_service.stop_server()
        await reserve_service.close()
        await schedule_service.stop()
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
