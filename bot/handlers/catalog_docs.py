from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.database import CatalogFile, Database
from bot.i18n import t
from bot.services.ticket_service import TicketService
from bot.utils import escape_html

logger = logging.getLogger(__name__)

# High-priority menu router so 📚 Каталоги / /catalog work even mid-FSM
menu_router = Router(name="catalog_docs_menu")
menu_router.message.filter(F.chat.type == ChatType.PRIVATE)

# Callbacks & admin upload commands
router = Router(name="catalog_docs")

# Standard preset catalog & protocol slots: slug -> (brand_or_none_for_general, title_locale_key)
CATALOG_PRESET_KEYS: dict[str, tuple[str | None, str]] = {
    "vector_threads": ("Vector", "catalog_docs.preset_vector_threads"),
    "vector_pn": ("Vector", "catalog_docs.preset_vector_pn"),
    "vector_protocol": ("Vector", "catalog_docs.preset_vector_protocol"),
    "tbtc_layout": ("TBTC", "catalog_docs.preset_tbtc_layout"),
    "tbtc_protocol": ("TBTC", "catalog_docs.preset_tbtc_protocol"),
    "pressensa": ("Pressensa", "catalog_docs.preset_pressensa"),
    "pressensa_protocol": ("Pressensa", "catalog_docs.preset_pressensa_protocol"),
    "korus": ("Korus", "catalog_docs.preset_korus"),
    "korus_protocol": ("Korus", "catalog_docs.preset_korus_protocol"),
    "all": (None, "catalog_docs.preset_all"),
}


def is_protocol_item(item: CatalogFile) -> bool:
    return (
        "protocol" in item.slug.lower()
        or "протокол" in item.title.lower()
        or "protocol" in item.title.lower()
    )


_BRAND_BUTTON_KEYS: list[tuple[str, str]] = [
    ("Vector", "catalog_docs.btn_vector"),
    ("TBTC", "catalog_docs.btn_tbtc"),
    ("Pressensa", "catalog_docs.btn_pressensa"),
    ("Korus", "catalog_docs.btn_korus"),
]


def resolve_catalog_preset(slug: str, custom_title: str | None = None) -> tuple[str, str]:
    """Return (brand, title) for a preset or custom catalog slug."""
    clean = slug.strip().lower()
    general_brand = t("catalog_docs.general_brand")
    if clean in CATALOG_PRESET_KEYS:
        brand_raw, title_key = CATALOG_PRESET_KEYS[clean]
        brand = brand_raw if brand_raw is not None else general_brand
        default_title = t(title_key)
        return brand, (custom_title.strip() if custom_title and custom_title.strip() else default_title)

    # Infer brand from prefix if admin creates a custom slug like 'vector_new'
    for prefix, brand in (
        ("vector", "Vector"),
        ("tbtc", "TBTC"),
        ("pressensa", "Pressensa"),
        ("korus", "Korus"),
    ):
        if clean.startswith(prefix):
            title = custom_title.strip() if custom_title and custom_title.strip() else f"{brand} — {clean}"
            return brand, title

    title = custom_title.strip() if custom_title and custom_title.strip() else clean
    return general_brand, title


async def build_catalog_brands_keyboard(db: Database) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=t(label_key), callback_data=f"cat:brand:{brand}")]
        for brand, label_key in _BRAND_BUTTON_KEYS
    ]
    general_brand = t("catalog_docs.general_brand")
    general_files = await db.list_catalog_files(brand=general_brand)
    if general_files:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("catalog_docs.btn_general"),
                    callback_data=f"cat:brand:{general_brand}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_catalog_item(bot: Bot, chat_id: int, item: CatalogFile) -> None:
    caption = item.caption or f"📚 {item.title}"
    try:
        if item.file_type == "photo":
            await bot.send_photo(chat_id=chat_id, photo=item.file_id, caption=escape_html(caption))
        else:
            await bot.send_document(
                chat_id=chat_id, document=item.file_id, caption=escape_html(caption)
            )
    except TelegramBadRequest as exc:
        logger.warning("Failed to send catalog file %s to %s: %s", item.slug, chat_id, exc)


async def show_catalogs_menu(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
    *,
    brand: str | None = None,
) -> None:
    """Open catalogs menu (available to all users without verification)."""
    assert message.from_user is not None
    await state.clear()
    existing = await db.get_ticket_by_user(message.from_user.id)
    if existing and existing.is_banned:
        return

    await ticket_service.ensure_topic(bot, message.from_user, intent="catalog", brand=brand)

    if brand:
        files = await db.list_catalog_files(brand=brand)
        if len(files) == 1:
            await _send_catalog_item(bot, message.chat.id, files[0])
            return
        if len(files) > 1:
            await message.answer(
                t("catalog_docs.choose_doc", brand=escape_html(brand)),
                reply_markup=_brand_docs_keyboard(brand, files),
            )
            return

    kb = await build_catalog_brands_keyboard(db)
    await message.answer(t("catalog_docs.choose_brand"), reply_markup=kb)


def _brand_docs_keyboard(brand: str, files: list[CatalogFile]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=f"📄 {f.title}", callback_data=f"cat:file:{f.slug}")]
        for f in files
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=t("catalog_docs.btn_all_brand", brand=brand),
                callback_data=f"cat:all:{brand}",
            )
        ]
    )
    rows.append([InlineKeyboardButton(text=t("btn.back"), callback_data="cat:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@menu_router.message(Command("catalog", "catalogs"))
async def cmd_user_catalog(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    await show_catalogs_menu(message, state, bot, db, ticket_service)


@menu_router.message(F.text.func(lambda text: text == t("menu.catalogs")))
async def menu_user_catalog(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    await show_catalogs_menu(message, state, bot, db, ticket_service)


async def show_protocols_menu(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
    *,
    brand: str | None = None,
) -> None:
    """Send or list procedure protocols (available to all users without verification)."""
    assert message.from_user is not None
    await state.clear()
    existing = await db.get_ticket_by_user(message.from_user.id)
    if existing and existing.is_banned:
        return

    await ticket_service.ensure_topic(bot, message.from_user, intent="protocol", brand=brand)

    all_files = await db.list_catalog_files(brand=brand) if brand else await db.list_catalog_files()
    protocols = [f for f in all_files if is_protocol_item(f)]

    if brand:
        if len(protocols) == 1:
            await _send_catalog_item(bot, message.chat.id, protocols[0])
            return
        if len(protocols) > 1:
            rows = [
                [InlineKeyboardButton(text=f"📄 {p.title}", callback_data=f"cat:file:{p.slug}")]
                for p in protocols
            ]
            await message.answer(
                t("catalog_docs.protocols_choose"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            )
            return
        await message.answer(
            t("catalog_docs.protocol_brand_not_ready", brand=escape_html(brand))
        )
        return

    if not protocols:
        await message.answer(t("catalog_docs.protocols_empty"))
        return

    if len(protocols) == 1:
        await _send_catalog_item(bot, message.chat.id, protocols[0])
        return

    rows = [
        [InlineKeyboardButton(text=f"📄 {p.title}", callback_data=f"cat:file:{p.slug}")]
        for p in protocols
    ]
    await message.answer(
        t("catalog_docs.protocols_choose"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@menu_router.message(Command("protocols", "protocol"))
async def cmd_user_protocols(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    await show_protocols_menu(message, state, bot, db, ticket_service)


@menu_router.message(F.text.func(lambda text: text == t("menu.protocols")))
async def menu_user_protocols(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    ticket_service: TicketService,
) -> None:
    await show_protocols_menu(message, state, bot, db, ticket_service)


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data == "cat:back")
async def cb_catalog_back(callback: CallbackQuery, db: Database) -> None:
    await callback.answer()
    if callback.message:
        kb = await build_catalog_brands_keyboard(db)
        await callback.message.edit_text(t("catalog_docs.choose_brand"), reply_markup=kb)


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.startswith("cat:brand:"))
async def cb_catalog_brand(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    assert callback.data is not None
    brand = callback.data.split("cat:brand:", 1)[1]
    files = await db.list_catalog_files(brand=brand)

    if not files:
        await callback.answer()
        if callback.message:
            await callback.message.answer(t("catalog_docs.not_ready", brand=escape_html(brand)))
        return

    if len(files) == 1:
        await callback.answer(t("catalog_docs.sent_toast"))
        await _send_catalog_item(bot, callback.from_user.id, files[0])
        return

    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            t("catalog_docs.choose_doc", brand=escape_html(brand)),
            reply_markup=_brand_docs_keyboard(brand, files),
        )


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.startswith("cat:file:"))
async def cb_catalog_file(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    assert callback.data is not None
    slug = callback.data.split("cat:file:", 1)[1]
    item = await db.get_catalog_file(slug)
    if item is None:
        await callback.answer(t("catalog_docs.not_found"), show_alert=True)
        return
    await callback.answer(t("catalog_docs.sent_toast"))
    await _send_catalog_item(bot, callback.from_user.id, item)


@router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.startswith("cat:all:"))
async def cb_catalog_brand_all(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    assert callback.data is not None
    brand = callback.data.split("cat:all:", 1)[1]
    files = await db.list_catalog_files(brand=brand)
    if not files:
        await callback.answer(t("catalog_docs.not_found"), show_alert=True)
        return
    await callback.answer(t("catalog_docs.sent_toast"))
    for item in files:
        await _send_catalog_item(bot, callback.from_user.id, item)


# --- Admin commands: /setcatalog, /catalogs, /delcatalog ---


def _is_admin_group(message: Message, settings: Settings) -> bool:
    return (
        message.chat.id == settings.admin_group_id
        and message.from_user is not None
        and not message.from_user.is_bot
        and settings.is_admin_allowed(message.from_user.id)
    )


@router.message(Command("setcatalog"))
async def cmd_setcatalog(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_admin_group(message, settings) or message.from_user is None:
        return

    raw_args = (command.args or "").strip()
    if not raw_args:
        await message.reply(t("catalog_docs.set_usage"))
        return

    parts = raw_args.split(maxsplit=1)
    slug = parts[0].strip().lower()
    custom_title = parts[1].strip() if len(parts) > 1 else None

    file_id: str | None = None
    file_type = "document"
    if message.document:
        file_id = message.document.file_id
        file_type = "document"
    elif message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    elif message.reply_to_message:
        rep = message.reply_to_message
        if rep.document:
            file_id = rep.document.file_id
            file_type = "document"
        elif rep.photo:
            file_id = rep.photo[-1].file_id
            file_type = "photo"

    if not file_id:
        await message.reply(t("catalog_docs.set_usage"))
        return

    brand, title = resolve_catalog_preset(slug, custom_title)
    item = await db.set_catalog_file(
        slug=slug,
        brand=brand,
        title=title,
        file_id=file_id,
        file_type=file_type,
        caption=f"📚 {title}",
        updated_by=message.from_user.id,
    )
    await message.reply(
        t("catalog_docs.set_ok", title=escape_html(item.title), slug=escape_html(item.slug))
    )


@router.message(Command("catalogs"))
async def cmd_admin_catalogs(
    message: Message,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_admin_group(message, settings):
        return

    uploaded = {item.slug: item for item in await db.list_catalog_files()}
    lines = [t("catalog_docs.list_title"), ""]

    for slug, (_brand, title_key) in CATALOG_PRESET_KEYS.items():
        if slug in uploaded:
            item = uploaded.pop(slug)
            lines.append(
                f"• <code>{escape_html(slug)}</code> — {escape_html(item.title)} ({t('catalog_docs.status_loaded')})"
            )
        else:
            lines.append(
                f"• <code>{escape_html(slug)}</code> — {escape_html(t(title_key))} ({t('catalog_docs.status_missing')})"
            )

    for slug, item in sorted(uploaded.items()):
        lines.append(
            f"• <code>{escape_html(slug)}</code> — {escape_html(item.title)} ({t('catalog_docs.status_loaded')})"
        )

    lines.extend(["", t("catalog_docs.list_hint")])
    await message.reply("\n".join(lines))


@router.message(Command("delcatalog"))
async def cmd_delcatalog(
    message: Message,
    command: CommandObject,
    settings: Settings,
    db: Database,
) -> None:
    if not _is_admin_group(message, settings):
        return
    slug = (command.args or "").strip().split()[0].lower() if (command.args and command.args.strip()) else ""
    if not slug:
        await message.reply(t("catalog_docs.del_usage"))
        return
    deleted = await db.delete_catalog_file(slug)
    if deleted:
        await message.reply(t("catalog_docs.del_ok", slug=escape_html(slug)))
    else:
        await message.reply(t("catalog_docs.del_not_found", slug=escape_html(slug)))
