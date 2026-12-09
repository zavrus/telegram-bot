from __future__ import annotations

import logging

from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatMemberAdministrator,
    ChatMemberOwner,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageOriginChannel,
)

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.keyboards import build_channel_pinned_nav_keyboard
from bot.services.backup_service import BackupService
from bot.services.export_service import build_orders_csv_bytes
from bot.services.topics_service import ServiceTopicsManager
from bot.templates import TemplateRegistry
from bot.utils import (
    build_post_link,
    escape_html,
    is_valid_telegram_username,
    normalize_username,
    truncate_text,
)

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
    if settings.admin_group_id != 0 and message.chat.id != settings.admin_group_id:
        return
    if message.from_user is None or message.from_user.is_bot:
        return
    if settings.admin_group_id != 0 and not settings.is_admin_allowed(message.from_user.id):
        return

    lines = [
        t("admin.chatid_chat", chat_id=message.chat.id),
        t("admin.chatid_type", chat_type=escape_html(str(message.chat.type))),
    ]
    if message.message_thread_id is not None:
        lines.append(t("admin.chatid_thread", thread_id=message.message_thread_id))

    reply = message.reply_to_message
    if reply is not None and isinstance(reply.forward_origin, MessageOriginChannel):
        ch = reply.forward_origin.chat
        lines.extend(
            [
                "",
                t(
                    "admin.chatid_forwarded",
                    title=escape_html(ch.title or "—"),
                    channel_id=ch.id,
                ),
            ]
        )
    else:
        lines.append("\n" + t("admin.chatid_hint"))

    await message.reply("\n".join(lines))


@router.message(Command("setcontact"))
async def cmd_setcontact(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_authorized_admin_group(message, settings) or message.from_user is None:
        return

    if not settings.direct_enabled:
        await message.reply(t("direct.disabled"))
        return

    arg = (command.args or "").strip()
    if not arg:
        saved = await db.get_admin_contact(message.from_user.id)
        if saved:
            current = t("admin.setcontact_manual", username=escape_html(saved.contact_username))
        elif message.from_user.username:
            current = t(
                "admin.setcontact_profile", username=escape_html(message.from_user.username)
            )
        else:
            current = t("admin.setcontact_none")
        await message.reply(t("admin.setcontact_current", current=current))
        return

    if arg.lower() in {"clear", "reset", "none", "-"}:
        await db.clear_admin_contact(message.from_user.id)
        await message.reply(t("admin.setcontact_cleared"))
        return

    token = arg.split()[0]
    if not is_valid_telegram_username(token):
        await message.reply(t("admin.setcontact_invalid"))
        return

    clean = normalize_username(token)
    await db.set_admin_contact(
        admin_id=message.from_user.id,
        contact_username=clean,
        display_name=message.from_user.full_name,
    )
    await message.reply(t("admin.setcontact_saved", username=escape_html(clean)))


async def _format_posts_stats_section(
    db: Database,
    settings: Settings,
    *,
    days: int,
    limit: int = 10,
) -> list[str]:
    rows = await db.get_top_posts_stats(days=days, limit=limit)
    lines = [t("admin.stats_posts_title", limit=limit, days=days)]
    if not rows:
        lines.append(t("admin.stats_posts_empty", days=days))
        return lines

    for idx, item in enumerate(rows, start=1):
        ch_id = item.channel_id or settings.primary_channel_id
        if ch_id is not None:
            url = build_post_link(ch_id, item.post_id, item.channel_username)
            link_html = f'<a href="{url}">#{item.post_id}</a>'
        else:
            link_html = f"#{item.post_id}"
        brand = escape_html(item.brand) if item.brand else t("brand.unknown")
        line = t(
            "admin.stats_posts_row",
            rank=idx,
            link=link_html,
            brand=brand,
            inquiries=item.inquiries,
            orders=item.orders,
            conversion=item.conversion_pct,
        )
        if item.excerpt:
            line += f"\n   <i>{escape_html(truncate_text(item.excerpt, 65))}</i>"
        lines.append(line)
    return lines


@router.message(Command("stats"))
async def cmd_stats(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return

    args = (command.args or "").strip().lower().split()
    if args and args[0] == "posts":
        if len(args) >= 2 and args[1].isdigit() and int(args[1]) in {7, 30}:
            periods = [int(args[1])]
        else:
            periods = [7, 30]
        blocks: list[str] = []
        for days in periods:
            section = await _format_posts_stats_section(db, settings, days=days, limit=10)
            blocks.append("\n".join(section))
        blocks.append(t("admin.stats_posts_hint"))
        await message.reply("\n\n".join(blocks), disable_web_page_preview=True)
        return

    stats = await db.get_stats()
    lines = [
        t("admin.stats_title"),
        "",
        t(
            "admin.stats_body",
            total=stats.total,
            new=stats.new,
            in_progress=stats.in_progress,
            direct=stats.direct,
            closed=stats.closed,
            banned=stats.banned,
        ),
        t(
            "admin.stats_orders",
            orders_total=stats.orders_total,
            orders_new=stats.orders_new,
        ),
    ]
    if stats.by_admin:
        lines.append("\n" + t("admin.stats_by_admin"))
        for label, count in stats.by_admin:
            lines.append(f"• {escape_html(label)}: <b>{count}</b>")

    await message.reply("\n".join(lines))


@router.message(Command("status"))
async def cmd_status(
    message: Message,
    bot: Bot,
    settings: Settings,
    topics_service: ServiceTopicsManager,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return

    me = await bot.get_me()
    lines = [t("admin.status_title"), ""]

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
        lines.append(t("admin.status_group", title=escape_html(group.title or str(group.id))))
        lines.append("  " + (t("admin.status_forum_ok") if is_forum else t("admin.status_forum_fail")))
        lines.append(
            "  " + (t("admin.status_topics_ok") if can_manage_topics else t("admin.status_topics_fail"))
        )
        lines.append("  " + (t("admin.status_pin_ok") if can_pin else t("admin.status_pin_warn")))
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        lines.append(t("admin.status_group_err", error=escape_html(str(exc))))

    lines.append("")
    if not settings.channel_ids:
        lines.append(t("admin.status_channels_empty"))
    else:
        lines.append(t("admin.status_channels_title", count=len(settings.channel_ids)))
        for ch_id in sorted(settings.channel_ids):
            try:
                ch = await bot.get_chat(ch_id)
                member = await bot.get_chat_member(ch_id, me.id)
                can_edit = isinstance(member, ChatMemberOwner) or (
                    isinstance(member, ChatMemberAdministrator) and bool(member.can_edit_messages)
                )
                title = escape_html(ch.title or str(ch_id))
                detail = t("admin.status_channel_ok") if can_edit else t("admin.status_channel_fail")
                lines.append(f"  {'✅' if can_edit else '❌'} {title} (<code>{ch_id}</code>) — {detail}")
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                lines.append(
                    "  " + t("admin.status_channel_err", channel_id=ch_id, error=escape_html(str(exc)))
                )

    # Reserve channel check
    lines.append("")
    lines.append(t("admin.status_reserve_title"))
    if settings.reserve_channel_id is None:
        lines.append("  " + t("admin.status_reserve_none"))
    else:
        try:
            rch = await bot.get_chat(settings.reserve_channel_id)
            rmember = await bot.get_chat_member(settings.reserve_channel_id, me.id)
            can_post = isinstance(rmember, ChatMemberOwner) or (
                isinstance(rmember, ChatMemberAdministrator) and bool(rmember.can_post_messages)
            )
            rtitle = escape_html(rch.title or str(settings.reserve_channel_id))
            key = "admin.status_reserve_ok" if can_post else "admin.status_reserve_fail"
            lines.append("  " + t(key, title=rtitle, channel_id=settings.reserve_channel_id))
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            lines.append(
                "  "
                + t(
                    "admin.status_channel_err",
                    channel_id=settings.reserve_channel_id,
                    error=escape_html(str(exc)),
                )
            )

    # Service topics check
    lines.append("")
    lines.append(t("admin.status_service_topics_title"))
    topic_map = await topics_service.inspect_topics()
    for kind, label_key in (
        ("new", "topics.new"),
        ("orders", "topics.orders"),
        ("system", "topics.system"),
    ):
        tid = topic_map.get(kind)  # type: ignore[arg-type]
        icon = "✅" if tid is not None else "❌"
        tid_str = f"<code>{tid}</code>" if tid is not None else "—"
        lines.append(f"  {icon} {t(label_key)}: {tid_str}")
    for opt_kind, label_key in (("verify", "topics.verify"), ("cases", "topics.cases")):
        if opt_kind in topic_map:
            lines.append(f"  ✅ {t(label_key)}: <code>{topic_map[opt_kind]}</code>")

    lines.extend(
        [
            "",
            t(
                "admin.status_flags",
                orders=t("admin.flag_on") if settings.orders_enabled else t("admin.flag_off"),
                verify=t("admin.flag_on") if settings.verify_enabled else t("admin.flag_off"),
                direct=t("admin.flag_on") if settings.direct_enabled else t("admin.flag_off"),
                autosign=t("admin.flag_on")
                if settings.auto_sign_channel_posts
                else t("admin.flag_off"),
                work_hours=escape_html(settings.work_hours),
                timezone=escape_html(settings.timezone),
            ),
        ]
    )

    await message.reply("\n".join(lines))


@router.message(Command("templates"))
async def cmd_templates(
    message: Message,
    settings: Settings,
    template_registry: TemplateRegistry,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return

    items = template_registry.list_all()
    if not items:
        await message.reply(t("templates.empty"))
        return

    lines = [t("templates.list_title"), ""]
    for code, body in items:
        lines.append(f"• <code>/t {escape_html(code)}</code> — {escape_html(truncate_text(body, 90))}")
    lines.extend(["", t("templates.list_hint")])
    await message.reply("\n".join(lines))


@router.message(Command("export"))
async def cmd_export(
    message: Message,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return
    orders = await db.list_all_orders(limit=1000)
    if not orders:
        await message.reply(t("export.empty"))
        return
    csv_bytes = build_orders_csv_bytes(orders)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    doc = BufferedInputFile(csv_bytes, filename=f"korus_orders_{stamp}.csv")
    await message.reply_document(
        document=doc,
        caption=t("export.csv_caption", count=len(orders)),
    )


@router.message(Command("backup"))
async def cmd_backup(
    message: Message,
    bot: Bot,
    settings: Settings,
    backup_service: BackupService,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return
    path = await backup_service.run_backup(bot)
    if path is not None:
        await message.reply(t("system.backup_done"))
    else:
        await message.reply(t("system.backup_failed"))


@router.message(Command("guide"))
async def cmd_guide(
    message: Message,
    bot: Bot,
    settings: Settings,
    topics_service: ServiceTopicsManager,
    bot_username: str,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return
    msg_id = await topics_service.ensure_pinned_admin_guide(
        bot, bot_username, force_resend=True
    )
    if msg_id is not None:
        await message.reply(t("admin_guide.updated_toast"))
    else:
        await message.reply(t("error.generic"))


@router.message(Command("channelpost"))
async def cmd_channelpost(
    message: Message,
    settings: Settings,
    bot_username: str,
) -> None:
    if not _is_authorized_admin_group(message, settings):
        return
    if settings.primary_channel_id is None:
        await message.reply(t("channel_pin.no_channel"))
        return

    nav_kb = build_channel_pinned_nav_keyboard(
        bot_username=bot_username,
        orders_enabled=settings.orders_enabled,
        verify_enabled=settings.verify_enabled,
    )
    await message.answer(
        t("channel_pin.text"),
        reply_markup=nav_kb,
        disable_web_page_preview=True,
    )
    confirm_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("channel_pin.btn_publish"),
                    callback_data="chpost:publish",
                )
            ],
            [InlineKeyboardButton(text=t("btn.cancel"), callback_data="chpost:cancel")],
        ]
    )
    await message.reply(t("channel_pin.preview_note"), reply_markup=confirm_kb)


@router.callback_query(F.data == "chpost:publish")
async def cb_channelpost_publish(
    callback: CallbackQuery,
    bot: Bot,
    settings: Settings,
    bot_username: str,
) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return
    if settings.primary_channel_id is None:
        await callback.answer(t("channel_pin.no_channel"), show_alert=True)
        return

    await callback.answer()
    nav_kb = build_channel_pinned_nav_keyboard(
        bot_username=bot_username,
        orders_enabled=settings.orders_enabled,
        verify_enabled=settings.verify_enabled,
    )
    try:
        sent = await bot.send_message(
            chat_id=settings.primary_channel_id,
            text=t("channel_pin.text"),
            reply_markup=nav_kb,
            disable_web_page_preview=True,
        )
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning("Could not publish navigation post to channel: %s", exc)
        await callback.message.edit_text(
            t("channel_pin.publish_failed", error=escape_html(str(exc)))
        )
        return

    pinned = False
    try:
        await bot.pin_chat_message(
            chat_id=settings.primary_channel_id,
            message_id=sent.message_id,
            disable_notification=True,
        )
        pinned = True
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.info("Published channel post %s but could not auto-pin: %s", sent.message_id, exc)

    await callback.message.edit_text(
        t("channel_pin.published_pinned") if pinned else t("channel_pin.published_no_pin")
    )


@router.callback_query(F.data == "chpost:cancel")
async def cb_channelpost_cancel(callback: CallbackQuery, settings: Settings) -> None:
    if callback.message is None or callback.message.chat.id != settings.admin_group_id:
        await callback.answer(t("admin.wrong_chat"), show_alert=True)
        return
    if not settings.is_admin_allowed(callback.from_user.id):
        await callback.answer(t("admin.no_permission"), show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text(t("channel_pin.cancelled"))


@router.message(Command("adminhelp"))
async def cmd_admin_help(message: Message, settings: Settings) -> None:
    if not _is_authorized_admin_group(message, settings):
        return
    await message.reply(t("admin.help_text"))
