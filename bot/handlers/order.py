from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.keyboards import build_main_menu_keyboard
from bot.services.novaposhta_service import NovaPoshtaClient
from bot.services.order_service import (
    OrderService,
    OrderStatusAction,
    can_client_cancel,
    format_order_status,
    format_order_summary,
)
from bot.services.ticket_service import TicketService
from bot.utils import (
    build_tracking_url,
    escape_html,
    normalize_phone,
    truncate_text,
)

logger = logging.getLogger(__name__)

menu_router = Router(name="order_menu")
menu_router.message.filter(F.chat.type == ChatType.PRIVATE)

router = Router(name="order")
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)


class OrderStates(StatesGroup):
    confirm_post_product = State()
    choose_brand = State()
    choose_product = State()
    choose_qty = State()
    enter_qty = State()
    reuse_contact = State()
    enter_phone = State()
    confirm_foreign_phone = State()
    enter_recipient = State()
    np_city = State()
    np_warehouse = State()
    enter_delivery = State()
    choose_payment = State()
    enter_comment = State()
    confirm = State()


def _nav_inline_row(*, include_back: bool = True) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if include_back:
        row.append(InlineKeyboardButton(text=t("btn.back"), callback_data="ordw:back"))
    row.append(InlineKeyboardButton(text=t("btn.cancel"), callback_data="ordw:cancel"))
    return row


def _phone_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=t("order.btn_share_phone"), request_contact=True)],
            [KeyboardButton(text=t("btn.back")), KeyboardButton(text=t("btn.cancel"))],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _text_step_keyboard(*, allow_skip: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if allow_skip:
        rows.append([InlineKeyboardButton(text=t("btn.skip"), callback_data="ordw:skip")])
    rows.append(_nav_inline_row(include_back=True))
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _is_verified(db: Database, user_id: int) -> bool:
    profile = await db.get_user(user_id)
    return bool(profile and profile.verify_status == "approved")


async def _show_brands(target: Message, state: FSMContext, catalog: Catalog, *, edit: bool = False) -> None:
    await state.set_state(OrderStates.choose_brand)
    rows: list[list[InlineKeyboardButton]] = []
    brands = catalog.list_brands()
    for i in range(0, len(brands), 2):
        chunk = brands[i : i + 2]
        rows.append(
            [InlineKeyboardButton(text=b, callback_data=f"ordw:brand:{b}") for b in chunk]
        )
    rows.append(_nav_inline_row(include_back=False))
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        await target.edit_text(t("order.choose_brand"), reply_markup=kb)
    else:
        await target.answer(t("order.choose_brand"), reply_markup=kb)


async def _show_products(
    target: Message,
    state: FSMContext,
    catalog: Catalog,
    brand: str,
    *,
    is_verified: bool,
    edit: bool = False,
) -> None:
    await state.set_state(OrderStates.choose_product)
    products = catalog.list_products(brand)
    rows: list[list[InlineKeyboardButton]] = []
    for prod in products:
        label = prod.name
        if is_verified and prod.price:
            label = f"{prod.name} — {prod.price}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ordw:prod:{prod.code}")])
    rows.append(_nav_inline_row(include_back=True))
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    text = t("order.choose_product")
    if not is_verified:
        text = f"{text}\n\n{t('order.product_unverified_note')}"
    if edit:
        await target.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


async def _show_qty(target: Message, state: FSMContext, *, edit: bool = False) -> None:
    await state.set_state(OrderStates.choose_qty)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1", callback_data="ordw:qty:1"),
                InlineKeyboardButton(text="2", callback_data="ordw:qty:2"),
                InlineKeyboardButton(text="3", callback_data="ordw:qty:3"),
                InlineKeyboardButton(text="5", callback_data="ordw:qty:5"),
            ],
            [
                InlineKeyboardButton(
                    text=t("order.qty_other_btn"), callback_data="ordw:qty:other"
                )
            ],
            _nav_inline_row(include_back=True),
        ]
    )
    if edit:
        await target.edit_text(t("order.qty"), reply_markup=kb)
    else:
        await target.answer(t("order.qty"), reply_markup=kb)


async def _show_contact_or_reuse(
    target: Message,
    state: FSMContext,
    db: Database,
    user_id: int,
    *,
    force_manual: bool = False,
) -> None:
    profile = await db.get_user(user_id)
    if (
        not force_manual
        and profile
        and profile.phone
        and profile.last_recipient
        and profile.last_delivery
    ):
        await state.set_state(OrderStates.reuse_contact)
        details = t(
            "order.reuse_details",
            phone=escape_html(profile.phone),
            recipient=escape_html(profile.last_recipient),
            delivery=escape_html(profile.last_delivery),
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("order.btn_reuse"), callback_data="ordw:reuse:yes")],
                [InlineKeyboardButton(text=t("order.btn_enter_new"), callback_data="ordw:reuse:no")],
                _nav_inline_row(include_back=True),
            ]
        )
        await target.answer(f"{t('order.reuse_data')}\n\n{details}", reply_markup=kb)
        return

    await state.set_state(OrderStates.enter_phone)
    await target.answer(t("order.phone"), reply_markup=_phone_reply_keyboard())


async def _show_recipient(target: Message, state: FSMContext) -> None:
    await state.set_state(OrderStates.enter_recipient)
    await target.answer(t("order.recipient"), reply_markup=_text_step_keyboard())


async def _show_delivery(
    target: Message,
    state: FSMContext,
    np_client: NovaPoshtaClient | None = None,
    *,
    settings: Settings | None = None,
    force_manual: bool = False,
) -> None:
    use_np = (
        not force_manual
        and (settings is None or settings.region == "ua")
        and np_client is not None
        and np_client.is_configured
    )
    if use_np:
        await state.set_state(OrderStates.np_city)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")],
                _nav_inline_row(include_back=True),
            ]
        )
        await target.answer(t("order.np_city_prompt"), reply_markup=kb)
        return

    await state.set_state(OrderStates.enter_delivery)
    await target.answer(t("order.delivery"), reply_markup=_text_step_keyboard())


async def _show_payment(target: Message, state: FSMContext, *, edit: bool = False) -> None:
    await state.set_state(OrderStates.choose_payment)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("order.pay_cod"), callback_data="ordw:pay:cod")],
            [InlineKeyboardButton(text=t("order.pay_invoice"), callback_data="ordw:pay:invoice")],
            _nav_inline_row(include_back=True),
        ]
    )
    if edit:
        await target.edit_text(t("order.payment"), reply_markup=kb)
    else:
        await target.answer(t("order.payment"), reply_markup=kb)


async def _show_comment(target: Message, state: FSMContext, *, edit: bool = False) -> None:
    await state.set_state(OrderStates.enter_comment)
    kb = _text_step_keyboard(allow_skip=True)
    if edit:
        await target.edit_text(t("order.comment"), reply_markup=kb)
    else:
        await target.answer(t("order.comment"), reply_markup=kb)


async def _show_summary(
    target: Message,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
    user_id: int,
    *,
    edit: bool = False,
) -> None:
    await state.set_state(OrderStates.confirm)
    data = await state.get_data()
    verified = await _is_verified(db, user_id)
    summary_text = format_order_summary(data, is_verified=verified, catalog=catalog)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn.confirm"), callback_data="ordw:confirm")],
            [
                InlineKeyboardButton(text=t("btn.edit"), callback_data="ordw:edit"),
                InlineKeyboardButton(text=t("btn.cancel"), callback_data="ordw:cancel"),
            ],
            [InlineKeyboardButton(text=t("btn.back"), callback_data="ordw:back")],
        ]
    )
    if edit:
        await target.edit_text(summary_text, reply_markup=kb)
    else:
        await target.answer(summary_text, reply_markup=kb)


async def start_order_flow(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    catalog: Catalog,
    ticket_service: TicketService,
    *,
    post_id: int | None = None,
    channel_id: int | None = None,
    brand: str | None = None,
    source: str | None = None,
    post_excerpt: str | None = None,
) -> None:
    """Entry point for the 8-step order wizard (from /order, main menu, or post deep link)."""
    if not settings.orders_enabled:
        await message.answer(t("order.disabled"))
        return

    assert message.from_user is not None
    existing = await db.get_ticket_by_user(message.from_user.id)
    if existing and existing.is_banned:
        return

    await ticket_service.ensure_topic(
        bot,
        message.from_user,
        source_channel_id=channel_id,
        source_post_id=post_id,
        intent="order",
        brand=brand,
        source=source,
    )
    await state.clear()

    matched_product = catalog.match_product_in_text(post_excerpt, brand=brand) if post_excerpt else None
    proposed_name: str | None = None
    proposed_code: str | None = None
    if matched_product is not None:
        proposed_name = matched_product.name
        proposed_code = matched_product.code
        brand = brand or matched_product.brand
    elif post_id is not None and post_excerpt:
        proposed_name = truncate_text(post_excerpt, 80)

    init_data: dict[str, Any] = {
        "post_id": post_id,
        "channel_id": channel_id,
        "brand": brand,
        "source": source,
        "proposed_product_name": proposed_name,
        "proposed_product_code": proposed_code,
    }
    await state.set_data(init_data)

    if proposed_name:
        await state.set_state(OrderStates.confirm_post_product)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=t("order.btn_yes_this"), callback_data="ordw:post:yes"),
                    InlineKeyboardButton(text=t("order.btn_other"), callback_data="ordw:post:other"),
                ],
                _nav_inline_row(include_back=False),
            ]
        )
        await message.answer(
            t("order.product_from_post", product=escape_html(proposed_name)),
            reply_markup=kb,
        )
        return

    if brand and catalog.list_products(brand):
        verified = await _is_verified(db, message.from_user.id)
        await _show_products(message, state, catalog, brand, is_verified=verified)
        return

    await _show_brands(message, state, catalog)


@menu_router.message(Command("order"))
async def cmd_order(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    catalog: Catalog,
    ticket_service: TicketService,
) -> None:
    await start_order_flow(message, state, bot, settings, db, catalog, ticket_service)


@menu_router.message(F.text.func(lambda text: text == t("menu.order")))
async def menu_order(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    catalog: Catalog,
    ticket_service: TicketService,
) -> None:
    await start_order_flow(message, state, bot, settings, db, catalog, ticket_service)


@router.callback_query(F.data.startswith("ordw:repeat:"))
async def cb_repeat_order(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    catalog: Catalog,
    ticket_service: TicketService,
) -> None:
    if not settings.orders_enabled:
        await callback.answer(t("order.disabled"), show_alert=True)
        return
    await callback.answer()
    assert callback.data is not None
    order_id = callback.data.split("ordw:repeat:", 1)[1]
    order = await db.get_order(order_id)
    if order is None or order.user_id != callback.from_user.id:
        if callback.message:
            await start_order_flow(
                callback.message, state, bot, settings, db, catalog, ticket_service
            )
        return

    matched = catalog.match_product_in_text(order.product, brand=order.brand)
    await state.clear()
    await state.set_data(
        {
            "post_id": order.post_id,
            "channel_id": None,
            "brand": order.brand or (matched.brand if matched else None),
            "product_code": matched.code if matched else None,
            "product_name": order.product,
            "source": "repeat_reminder",
            "from_post_confirmed": False,
        }
    )
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(t("reorder.started", product=escape_html(order.product)))
        await _show_qty(callback.message, state, edit=False)


# --- Cancel / Back handlers across all steps ---


@router.callback_query(StateFilter(OrderStates), F.data == "ordw:cancel")
async def cb_order_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    await state.clear()
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            t("order.cancelled_draft"),
            reply_markup=build_main_menu_keyboard(
                orders_enabled=settings.orders_enabled,
                verify_enabled=settings.verify_enabled,
            ),
        )


@router.message(StateFilter(OrderStates), F.text.func(lambda text: text == t("btn.cancel")))
async def msg_order_cancel(
    message: Message,
    state: FSMContext,
    settings: Settings,
) -> None:
    await state.clear()
    await message.answer(
        t("order.cancelled_draft"),
        reply_markup=build_main_menu_keyboard(
            orders_enabled=settings.orders_enabled,
            verify_enabled=settings.verify_enabled,
        ),
    )


async def _go_back(
    target: Message,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
    user_id: int,
    *,
    edit: bool = False,
) -> None:
    current = await state.get_state()
    data = await state.get_data()

    if current == OrderStates.choose_product.state:
        await _show_brands(target, state, catalog, edit=edit)
    elif current == OrderStates.choose_qty.state:
        brand = data.get("brand")
        if data.get("from_post_confirmed") and data.get("proposed_product_name"):
            await state.set_state(OrderStates.confirm_post_product)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=t("order.btn_yes_this"), callback_data="ordw:post:yes"),
                        InlineKeyboardButton(text=t("order.btn_other"), callback_data="ordw:post:other"),
                    ],
                    _nav_inline_row(include_back=False),
                ]
            )
            txt = t("order.product_from_post", product=escape_html(str(data["proposed_product_name"])))
            if edit:
                await target.edit_text(txt, reply_markup=kb)
            else:
                await target.answer(txt, reply_markup=kb)
        elif brand and catalog.list_products(str(brand)):
            verified = await _is_verified(db, user_id)
            await _show_products(target, state, catalog, str(brand), is_verified=verified, edit=edit)
        else:
            await _show_brands(target, state, catalog, edit=edit)
    elif current == OrderStates.enter_qty.state:
        await _show_qty(target, state, edit=edit)
    elif current in (OrderStates.reuse_contact.state, OrderStates.enter_phone.state):
        await _show_qty(target, state, edit=False)
    elif current == OrderStates.confirm_foreign_phone.state:
        await _show_contact_or_reuse(target, state, db, user_id, force_manual=True)
    elif current == OrderStates.enter_recipient.state:
        await _show_contact_or_reuse(target, state, db, user_id, force_manual=True)
    elif current in (OrderStates.np_city.state, OrderStates.enter_delivery.state):
        await _show_recipient(target, state)
    elif current == OrderStates.np_warehouse.state:
        await state.set_state(OrderStates.np_city)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")],
                _nav_inline_row(include_back=True),
            ]
        )
        await target.answer(t("order.np_city_prompt"), reply_markup=kb)
    elif current == OrderStates.choose_payment.state:
        if data.get("reused_contact"):
            await _show_contact_or_reuse(target, state, db, user_id, force_manual=False)
        else:
            await _show_delivery(target, state, force_manual=True)
    elif current == OrderStates.enter_comment.state:
        await _show_payment(target, state, edit=edit)
    elif current == OrderStates.confirm.state:
        await _show_comment(target, state, edit=edit)
    else:
        await _show_brands(target, state, catalog, edit=edit)


@router.callback_query(StateFilter(OrderStates), F.data == "ordw:back")
async def cb_order_back(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
) -> None:
    await callback.answer()
    if callback.message:
        await _go_back(callback.message, state, db, catalog, callback.from_user.id, edit=False)


@router.message(StateFilter(OrderStates), F.text.func(lambda text: text == t("btn.back")))
async def msg_order_back(
    message: Message,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
) -> None:
    assert message.from_user is not None
    await _go_back(message, state, db, catalog, message.from_user.id, edit=False)


# --- Step 1: Post product / Brand / Product ---


@router.callback_query(OrderStates.confirm_post_product, F.data == "ordw:post:yes")
async def cb_post_product_yes(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.update_data(
        product_name=data.get("proposed_product_name"),
        product_code=data.get("proposed_product_code"),
        from_post_confirmed=True,
    )
    if callback.message:
        await _show_qty(callback.message, state, edit=True)


@router.callback_query(OrderStates.confirm_post_product, F.data == "ordw:post:other")
async def cb_post_product_other(
    callback: CallbackQuery,
    state: FSMContext,
    catalog: Catalog,
) -> None:
    await callback.answer()
    await state.update_data(from_post_confirmed=False)
    if callback.message:
        await _show_brands(callback.message, state, catalog, edit=True)


@router.callback_query(OrderStates.choose_brand, F.data.startswith("ordw:brand:"))
async def cb_choose_brand(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
) -> None:
    await callback.answer()
    assert callback.data is not None
    brand = callback.data.split("ordw:brand:", 1)[1]
    await state.update_data(brand=brand)
    if callback.message:
        verified = await _is_verified(db, callback.from_user.id)
        await _show_products(callback.message, state, catalog, brand, is_verified=verified, edit=True)


@router.callback_query(OrderStates.choose_product, F.data.startswith("ordw:prod:"))
async def cb_choose_product(
    callback: CallbackQuery,
    state: FSMContext,
    catalog: Catalog,
) -> None:
    await callback.answer()
    assert callback.data is not None
    code = callback.data.split("ordw:prod:", 1)[1]
    prod = catalog.get_product(code)
    if prod is None:
        return
    await state.update_data(
        brand=prod.brand,
        product_code=prod.code,
        product_name=prod.name,
        from_post_confirmed=False,
    )
    if callback.message:
        await _show_qty(callback.message, state, edit=True)


# --- Step 2: Quantity ---


@router.callback_query(OrderStates.choose_qty, F.data.startswith("ordw:qty:"))
async def cb_choose_qty(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await callback.answer()
    assert callback.data is not None
    val = callback.data.split("ordw:qty:", 1)[1]
    if val == "other":
        await state.set_state(OrderStates.enter_qty)
        if callback.message:
            await callback.message.edit_text(t("order.qty_other"), reply_markup=_text_step_keyboard())
        return
    qty = int(val)
    await state.update_data(qty=qty)
    if callback.message:
        await _show_contact_or_reuse(callback.message, state, db, callback.from_user.id)


@router.message(OrderStates.enter_qty)
async def msg_enter_qty(message: Message, state: FSMContext, db: Database) -> None:
    assert message.from_user is not None
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) <= 0 or int(raw) > 10000:
        await message.answer(t("order.qty_invalid"), reply_markup=_text_step_keyboard())
        return
    await state.update_data(qty=int(raw))
    await _show_contact_or_reuse(message, state, db, message.from_user.id)


# --- Step 3/4/5: Reuse previous contact OR manual Phone -> Recipient -> Delivery ---


@router.callback_query(OrderStates.reuse_contact, F.data == "ordw:reuse:yes")
async def cb_reuse_yes(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await callback.answer()
    profile = await db.get_user(callback.from_user.id)
    if not profile or not profile.phone or not profile.last_recipient or not profile.last_delivery:
        if callback.message:
            await _show_contact_or_reuse(
                callback.message, state, db, callback.from_user.id, force_manual=True
            )
        return
    await state.update_data(
        phone=profile.phone,
        recipient=profile.last_recipient,
        delivery=profile.last_delivery,
        reused_contact=True,
    )
    if callback.message:
        await _show_payment(callback.message, state, edit=True)


@router.callback_query(OrderStates.reuse_contact, F.data == "ordw:reuse:no")
async def cb_reuse_no(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
) -> None:
    await callback.answer()
    await state.update_data(reused_contact=False)
    if callback.message:
        await _show_contact_or_reuse(
            callback.message, state, db, callback.from_user.id, force_manual=True
        )


@router.message(OrderStates.enter_phone)
async def msg_enter_phone(message: Message, state: FSMContext, settings: Settings) -> None:
    raw_phone = message.contact.phone_number if message.contact else message.text
    parsed = normalize_phone(
        raw_phone,
        default_region=settings.region,
        from_contact=bool(message.contact),
    )
    if parsed is None:
        await message.answer(t("order.phone_invalid"), reply_markup=_phone_reply_keyboard())
        return

    menu_kb = build_main_menu_keyboard(
        orders_enabled=settings.orders_enabled,
        verify_enabled=settings.verify_enabled,
    )

    if parsed.country_mismatch:
        await state.update_data(
            pending_phone=parsed.phone,
            pending_phone_country=parsed.country_badge,
            reused_contact=False,
        )
        await state.set_state(OrderStates.confirm_foreign_phone)
        await message.answer(f"🌍 {escape_html(parsed.phone)}", reply_markup=menu_kb)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t("order.btn_phone_confirm"),
                        callback_data="ordw:phone:confirm",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=t("order.btn_phone_reenter"),
                        callback_data="ordw:phone:reenter",
                    )
                ],
                _nav_inline_row(include_back=False),
            ]
        )
        await message.answer(
            t(
                "order.phone_foreign_check",
                phone=escape_html(parsed.phone),
                country=escape_html(parsed.country_badge),
            ),
            reply_markup=kb,
        )
        return

    await state.update_data(phone=parsed.phone, reused_contact=False)
    # Restore main menu keyboard quietly before inline-controlled text step
    await message.answer(
        f"✅ {escape_html(parsed.phone)}",
        reply_markup=menu_kb,
    )
    await _show_recipient(message, state)


@router.callback_query(OrderStates.confirm_foreign_phone, F.data == "ordw:phone:confirm")
async def cb_foreign_phone_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    phone = data.get("pending_phone")
    if not phone:
        await state.set_state(OrderStates.enter_phone)
        if callback.message:
            await callback.message.answer(t("order.phone"), reply_markup=_phone_reply_keyboard())
        return
    await state.update_data(phone=str(phone), foreign_phone=True, reused_contact=False)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await _show_recipient(callback.message, state)


@router.callback_query(OrderStates.confirm_foreign_phone, F.data == "ordw:phone:reenter")
async def cb_foreign_phone_reenter(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(OrderStates.enter_phone)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(t("order.phone"), reply_markup=_phone_reply_keyboard())


@router.message(OrderStates.enter_recipient)
async def msg_enter_recipient(
    message: Message,
    state: FSMContext,
    settings: Settings,
    np_client: NovaPoshtaClient | None = None,
) -> None:
    text = (message.text or "").strip()
    if len(text) < 2:
        await message.answer(t("order.recipient_invalid"), reply_markup=_text_step_keyboard())
        return
    await state.update_data(recipient=text)
    await _show_delivery(message, state, np_client=np_client, settings=settings)


@router.callback_query(StateFilter(OrderStates.np_city, OrderStates.np_warehouse), F.data == "ordw:np:manual")
async def cb_np_manual_fallback(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _show_delivery(callback.message, state, force_manual=True)


@router.message(OrderStates.np_city)
async def msg_np_city(
    message: Message,
    state: FSMContext,
    np_client: NovaPoshtaClient,
) -> None:
    query = (message.text or "").strip()
    cities = await np_client.search_cities(query, limit=8)
    if not cities:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")],
                _nav_inline_row(include_back=True),
            ]
        )
        await message.answer(t("order.np_city_not_found"), reply_markup=kb)
        return

    city_choices = [{"ref": c.delivery_city_ref, "label": c.label} for c in cities]
    await state.update_data(np_cities=city_choices)
    rows = [
        [InlineKeyboardButton(text=c["label"][:60], callback_data=f"ordw:npc:{idx}")]
        for idx, c in enumerate(city_choices)
    ]
    rows.append([InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")])
    rows.append(_nav_inline_row(include_back=True))
    await message.answer(t("order.np_city_choose"), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(OrderStates.np_city, F.data.startswith("ordw:npc:"))
async def cb_np_city_selected(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    assert callback.data is not None
    idx = int(callback.data.split("ordw:npc:", 1)[1])
    data = await state.get_data()
    choices = data.get("np_cities") or []
    if idx < 0 or idx >= len(choices):
        return
    selected = choices[idx]
    await state.update_data(np_city_ref=selected["ref"], np_city_name=selected["label"])
    await state.set_state(OrderStates.np_warehouse)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")],
            _nav_inline_row(include_back=True),
        ]
    )
    if callback.message:
        await callback.message.edit_text(
            t("order.np_warehouse_prompt", city=escape_html(selected["label"])),
            reply_markup=kb,
        )


@router.message(OrderStates.np_warehouse)
async def msg_np_warehouse(
    message: Message,
    state: FSMContext,
    np_client: NovaPoshtaClient,
) -> None:
    data = await state.get_data()
    city_ref = str(data.get("np_city_ref") or "")
    city_name = str(data.get("np_city_name") or "")
    query = (message.text or "").strip()

    warehouses = await np_client.search_warehouses(city_ref, query=query, limit=10)
    if not warehouses:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")],
                _nav_inline_row(include_back=True),
            ]
        )
        await message.answer(t("order.np_warehouse_not_found"), reply_markup=kb)
        return

    wh_choices = [{"desc": w.description} for w in warehouses]
    await state.update_data(np_warehouses=wh_choices)
    rows = [
        [InlineKeyboardButton(text=w["desc"][:60], callback_data=f"ordw:npw:{idx}")]
        for idx, w in enumerate(wh_choices)
    ]
    rows.append([InlineKeyboardButton(text=t("order.np_btn_manual"), callback_data="ordw:np:manual")])
    rows.append(_nav_inline_row(include_back=True))
    await message.answer(
        t("order.np_warehouse_choose", city=escape_html(city_name)),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(OrderStates.np_warehouse, F.data.startswith("ordw:npw:"))
async def cb_np_warehouse_selected(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    assert callback.data is not None
    idx = int(callback.data.split("ordw:npw:", 1)[1])
    data = await state.get_data()
    choices = data.get("np_warehouses") or []
    if idx < 0 or idx >= len(choices):
        return
    city_name = str(data.get("np_city_name") or "")
    wh_desc = str(choices[idx]["desc"])
    full_delivery = f"{city_name}, {wh_desc}" if city_name and city_name not in wh_desc else wh_desc
    await state.update_data(delivery=full_delivery)
    if callback.message:
        await _show_payment(callback.message, state, edit=True)


@router.message(OrderStates.enter_delivery)
async def msg_enter_delivery(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if len(text) < 3:
        await message.answer(t("order.delivery_invalid"), reply_markup=_text_step_keyboard())
        return
    await state.update_data(delivery=text)
    await _show_payment(message, state)


# --- Step 6: Payment ---


@router.callback_query(OrderStates.choose_payment, F.data.startswith("ordw:pay:"))
async def cb_choose_payment(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    assert callback.data is not None
    method = callback.data.split("ordw:pay:", 1)[1]
    await state.update_data(payment=method)
    if callback.message:
        await _show_comment(callback.message, state, edit=True)


# --- Step 7: Comment ---


@router.callback_query(OrderStates.enter_comment, F.data == "ordw:skip")
async def cb_skip_comment(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
) -> None:
    await callback.answer()
    await state.update_data(comment=None)
    if callback.message:
        await _show_summary(
            callback.message, state, db, catalog, callback.from_user.id, edit=True
        )


@router.message(OrderStates.enter_comment)
async def msg_enter_comment(
    message: Message,
    state: FSMContext,
    db: Database,
    catalog: Catalog,
) -> None:
    assert message.from_user is not None
    comment = (message.text or "").strip() or None
    await state.update_data(comment=comment)
    await _show_summary(message, state, db, catalog, message.from_user.id)


# --- Step 8: Confirm / Edit ---


@router.callback_query(OrderStates.confirm, F.data == "ordw:edit")
async def cb_order_edit(
    callback: CallbackQuery,
    state: FSMContext,
    catalog: Catalog,
) -> None:
    await callback.answer()
    if callback.message:
        await _show_brands(callback.message, state, catalog, edit=True)


@router.callback_query(OrderStates.confirm, F.data == "ordw:confirm")
async def cb_order_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    order_service: OrderService,
) -> None:
    data = await state.get_data()
    if not data.get("product_name") or not data.get("phone"):
        await callback.answer(t("order.expired"), show_alert=True)
        await state.clear()
        return

    await callback.answer()
    order = await order_service.create_and_publish_order(bot, callback.from_user, data)
    await state.clear()

    menu_kb = build_main_menu_keyboard(
        orders_enabled=settings.orders_enabled,
        verify_enabled=settings.verify_enabled,
    )
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            t("order.created", id=escape_html(order.id)),
            reply_markup=menu_kb,
        )

        # Offer quick verification right after first order if user is not yet verified
        if settings.verify_enabled:
            profile = await db.get_user(callback.from_user.id)
            if profile is None or profile.verify_status == "none":
                verify_offer_kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=t("order.btn_verify_now"),
                                callback_data="ver:start",
                            ),
                            InlineKeyboardButton(
                                text=t("order.btn_verify_later"),
                                callback_data="ver:later",
                            ),
                        ]
                    ]
                )
                await callback.message.answer(
                    t("order.offer_verify"),
                    reply_markup=verify_offer_kb,
                )


# --- Client /orders command & pre-shipment self-cancel ---


async def _render_client_orders(
    message: Message,
    db: Database,
    user_id: int,
    *,
    region: str = "ua",
) -> None:
    orders = await db.list_user_orders(user_id, limit=5)
    if not orders:
        await message.answer(t("orders.empty"))
        return

    lines: list[str] = [t("orders.list_header"), ""]
    cancel_buttons: list[list[InlineKeyboardButton]] = []
    for order in orders:
        lines.append(
            t(
                "orders.list_item",
                id=escape_html(order.id),
                product=escape_html(order.product),
                qty=order.qty,
                status=format_order_status(order.status),
            )
        )
        if order.ttn:
            lines.append(
                t(
                    "orders.list_item_ttn",
                    ttn=escape_html(order.ttn),
                    url=build_tracking_url(order.ttn, region=region),
                )
            )
        if can_client_cancel(order.status):
            cancel_buttons.append(
                [
                    InlineKeyboardButton(
                        text=t("order.btn_client_cancel", id=order.id),
                        callback_data=OrderStatusAction(
                            action="client_cancel", order_id=order.id
                        ).pack(),
                    )
                ]
            )

    kb = InlineKeyboardMarkup(inline_keyboard=cancel_buttons) if cancel_buttons else None
    await message.answer("\n".join(lines), reply_markup=kb, disable_web_page_preview=True)


@menu_router.message(Command("orders"))
async def cmd_orders(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    assert message.from_user is not None
    await state.clear()
    await _render_client_orders(message, db, message.from_user.id, region=settings.region)


@menu_router.message(F.text.func(lambda text: text == t("menu.orders")))
async def menu_orders(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    assert message.from_user is not None
    await state.clear()
    await _render_client_orders(message, db, message.from_user.id, region=settings.region)


@router.callback_query(OrderStatusAction.filter(F.action == "client_cancel"))
async def cb_client_cancel_order(
    callback: CallbackQuery,
    callback_data: OrderStatusAction,
    bot: Bot,
    db: Database,
    order_service: OrderService,
) -> None:
    order = await db.get_order(callback_data.order_id)
    if order is None or order.user_id != callback.from_user.id:
        await callback.answer(t("order.not_found"), show_alert=True)
        return

    ok, feedback, _ = await order_service.transition_order_status(
        bot,
        order.id,
        target_status="cancelled",
        by_client=True,
    )
    await callback.answer(feedback, show_alert=not ok)
    if ok and callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
