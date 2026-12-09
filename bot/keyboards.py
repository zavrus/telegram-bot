from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from bot.database import Ticket
from bot.i18n import t
from bot.utils import PostButtonMode, build_bot_deep_link, build_intent_deep_link


class TicketAction(CallbackData, prefix="tk"):
    action: str  # claim, unclaim, direct, close, reopen, ban, unban
    user_id: int


def build_main_menu_keyboard(
    *,
    orders_enabled: bool = True,
    verify_enabled: bool = True,
) -> ReplyKeyboardMarkup:
    """Build Ukrainian main menu ReplyKeyboard for private user chats (clean 2-column grid)."""
    rows: list[list[KeyboardButton]] = []
    first_row: list[KeyboardButton] = []
    if orders_enabled:
        first_row.append(KeyboardButton(text=t("menu.order")))
    first_row.append(KeyboardButton(text=t("menu.ask")))
    rows.append(first_row)

    rows.append(
        [
            KeyboardButton(text=t("menu.catalogs")),
            KeyboardButton(text=t("menu.protocols")),
        ]
    )

    third_row: list[KeyboardButton] = []
    if verify_enabled:
        third_row.append(KeyboardButton(text=t("menu.price")))
    if orders_enabled:
        third_row.append(KeyboardButton(text=t("menu.orders")))
    if third_row:
        rows.append(third_row)

    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def build_welcome_inline_keyboard(
    *,
    orders_enabled: bool = True,
    verify_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """Quick-action inline buttons right below the /start welcome message."""
    rows: list[list[InlineKeyboardButton]] = []
    if orders_enabled:
        rows.append([InlineKeyboardButton(text=t("menu.order"), callback_data="quick:order")])
    rows.append(
        [
            InlineKeyboardButton(text=t("menu.catalogs"), callback_data="quick:catalogs"),
            InlineKeyboardButton(text=t("menu.protocols"), callback_data="quick:protocols"),
        ]
    )
    bottom: list[InlineKeyboardButton] = []
    if verify_enabled:
        bottom.append(InlineKeyboardButton(text=t("menu.price"), callback_data="quick:price"))
    bottom.append(InlineKeyboardButton(text=t("menu.ask"), callback_data="quick:ask"))
    rows.append(bottom)
    rows.append([InlineKeyboardButton(text=t("menu.work"), callback_data="quick:work")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_channel_pinned_nav_keyboard(
    *,
    bot_username: str,
    orders_enabled: bool = True,
    verify_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """All-in-one navigation keyboard for the pinned welcome post in the main channel."""
    base = f"https://t.me/{bot_username}?start="
    rows: list[list[InlineKeyboardButton]] = []

    top: list[InlineKeyboardButton] = []
    if orders_enabled:
        top.append(InlineKeyboardButton(text=t("menu.order"), url=f"{base}order_channel_pin"))
    top.append(InlineKeyboardButton(text=t("menu.ask"), url=f"{base}ask_channel_pin"))
    rows.append(top)

    rows.append(
        [
            InlineKeyboardButton(text=t("menu.catalogs"), url=f"{base}catalog_channel_pin"),
            InlineKeyboardButton(text=t("menu.protocols"), url=f"{base}protocol_channel_pin"),
        ]
    )

    if verify_enabled:
        rows.append(
            [InlineKeyboardButton(text=t("menu.price"), url=f"{base}price_channel_pin")]
        )

    rows.append(
        [InlineKeyboardButton(text=t("menu.work"), url=f"{base}work_channel_pin")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_channel_contact_keyboard(
    *,
    bot_username: str,
    channel_id: int,
    message_id: int,
    button_text: str,
    existing_markup: InlineKeyboardMarkup | None = None,
) -> InlineKeyboardMarkup | None:
    """
    Append our contact button to an existing channel post inline keyboard (or create a new one).
    Returns None if a link to this bot is already present on the post.
    """
    deep_link = build_bot_deep_link(bot_username, channel_id, message_id)
    bot_url_prefix = f"https://t.me/{bot_username.lower()}"

    rows: list[list[InlineKeyboardButton]] = []
    if existing_markup and existing_markup.inline_keyboard:
        for row in existing_markup.inline_keyboard:
            for btn in row:
                if btn.url and btn.url.lower().startswith(bot_url_prefix):
                    return None
            rows.append(list(row))

    rows.append([InlineKeyboardButton(text=button_text, url=deep_link)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_channel_intent_keyboard(
    *,
    bot_username: str,
    post_id: int,
    mode: PostButtonMode,
    include_order: bool = True,
    include_ask: bool = True,
    include_price: bool = True,
    existing_markup: InlineKeyboardMarkup | None = None,
) -> InlineKeyboardMarkup | None:
    """
    Build intent-based inline buttons for a channel post:
    - mode == 'none' (#nobuttons) -> returns None
    - mode == 'contact' (#info / #навчання) -> 1 button '💬 Зв'язатися'
    - mode == 'intent' -> up to 3 buttons (Замовити, Консультація, Ціни для фахівців)
    Preserves existing rows and returns None if a link to this bot is already present.
    """
    if mode == "none":
        return None

    bot_url_prefix = f"https://t.me/{bot_username.lower()}"
    rows: list[list[InlineKeyboardButton]] = []
    if existing_markup and existing_markup.inline_keyboard:
        for row in existing_markup.inline_keyboard:
            for btn in row:
                if btn.url and btn.url.lower().startswith(bot_url_prefix):
                    return None
            rows.append(list(row))

    if mode == "contact":
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("post.btn_contact"),
                    url=build_intent_deep_link(bot_username, "contact", post_id),
                )
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    if mode == "protocol":
        proto_row = [
            InlineKeyboardButton(
                text=t("post.btn_protocol"),
                url=build_intent_deep_link(bot_username, "protocol", post_id),
            )
        ]
        if include_ask:
            proto_row.append(
                InlineKeyboardButton(
                    text=t("post.btn_ask"),
                    url=build_intent_deep_link(bot_username, "ask", post_id),
                )
            )
        rows.append(proto_row)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    top_row: list[InlineKeyboardButton] = []
    if include_order:
        top_row.append(
            InlineKeyboardButton(
                text=t("post.btn_order"),
                url=build_intent_deep_link(bot_username, "order", post_id),
            )
        )
    if include_ask:
        top_row.append(
            InlineKeyboardButton(
                text=t("post.btn_ask"),
                url=build_intent_deep_link(bot_username, "ask", post_id),
            )
        )
    if top_row:
        rows.append(top_row)

    if include_price:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("post.btn_price"),
                    url=build_intent_deep_link(bot_username, "price", post_id),
                )
            ]
        )

    if not top_row and not include_price:
        return None

    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_ticket_card_keyboard(
    ticket: Ticket,
    *,
    direct_enabled: bool = False,
    ai_draft_enabled: bool = False,
) -> InlineKeyboardMarkup:
    """Build inline controls attached to the pinned card inside an admin topic."""
    rows: list[list[InlineKeyboardButton]] = []

    if ticket.assigned_admin_id is None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn.claim"),
                    callback_data=TicketAction(action="claim", user_id=ticket.user_id).pack(),
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn.reclaim"),
                    callback_data=TicketAction(action="claim", user_id=ticket.user_id).pack(),
                ),
                InlineKeyboardButton(
                    text=t("btn.unclaim"),
                    callback_data=TicketAction(action="unclaim", user_id=ticket.user_id).pack(),
                ),
            ]
        )

    extra_row: list[InlineKeyboardButton] = []
    if ai_draft_enabled:
        extra_row.append(
            InlineKeyboardButton(
                text=t("btn.draft"),
                callback_data=TicketAction(action="draft", user_id=ticket.user_id).pack(),
            )
        )
    if direct_enabled:
        extra_row.append(
            InlineKeyboardButton(
                text=t("btn.direct"),
                callback_data=TicketAction(action="direct", user_id=ticket.user_id).pack(),
            )
        )
    if extra_row:
        rows.append(extra_row)

    bottom_row: list[InlineKeyboardButton] = []
    if ticket.status == "closed":
        bottom_row.append(
            InlineKeyboardButton(
                text=t("btn.reopen"),
                callback_data=TicketAction(action="reopen", user_id=ticket.user_id).pack(),
            )
        )
    else:
        bottom_row.append(
            InlineKeyboardButton(
                text=t("btn.close"),
                callback_data=TicketAction(action="close", user_id=ticket.user_id).pack(),
            )
        )

    if ticket.is_banned:
        bottom_row.append(
            InlineKeyboardButton(
                text=t("btn.unban"),
                callback_data=TicketAction(action="unban", user_id=ticket.user_id).pack(),
            )
        )
    else:
        bottom_row.append(
            InlineKeyboardButton(
                text=t("btn.ban"),
                callback_data=TicketAction(action="ban", user_id=ticket.user_id).pack(),
            )
        )

    rows.append(bottom_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_direct_user_keyboard(
    *,
    button_text: str,
    contact_url: str,
) -> InlineKeyboardMarkup:
    """Inline button sent to the user to open a direct 1-on-1 chat with the admin."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=button_text, url=contact_url)]]
    )


def build_direct_admin_keyboard(
    *,
    user_id: int,
    user_profile_url: str | None,
) -> InlineKeyboardMarkup:
    """Inline buttons sent in the admin topic when transitioning to 1-on-1."""
    rows: list[list[InlineKeyboardButton]] = []
    if user_profile_url:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn.open_user_profile"),
                    url=user_profile_url,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t("btn.close"),
                callback_data=TicketAction(action="close", user_id=user_id).pack(),
            ),
            InlineKeyboardButton(
                text=t("btn.reopen"),
                callback_data=TicketAction(action="reopen", user_id=user_id).pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_direct_request_keyboard(user_id: int) -> InlineKeyboardMarkup:
    """Quick button shown in the admin topic when a user requests a 1-on-1 contact."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn.share_contact"),
                    callback_data=TicketAction(action="direct", user_id=user_id).pack(),
                )
            ]
        ]
    )
