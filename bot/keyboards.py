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
from bot.utils import build_bot_deep_link


class TicketAction(CallbackData, prefix="tk"):
    action: str  # claim, unclaim, direct, close, reopen, ban, unban
    user_id: int


def build_main_menu_keyboard(
    *,
    orders_enabled: bool = True,
    verify_enabled: bool = True,
) -> ReplyKeyboardMarkup:
    """Build Ukrainian main menu ReplyKeyboard for private user chats."""
    rows: list[list[KeyboardButton]] = []
    first_row: list[KeyboardButton] = []
    if orders_enabled:
        first_row.append(KeyboardButton(text=t("menu.order")))
    first_row.append(KeyboardButton(text=t("menu.ask")))
    rows.append(first_row)

    second_row: list[KeyboardButton] = []
    if verify_enabled:
        second_row.append(KeyboardButton(text=t("menu.price")))
    if orders_enabled:
        second_row.append(KeyboardButton(text=t("menu.orders")))
    if second_row:
        rows.append(second_row)

    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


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


def build_ticket_card_keyboard(
    ticket: Ticket,
    *,
    direct_enabled: bool = False,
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

    if direct_enabled:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn.direct"),
                    callback_data=TicketAction(action="direct", user_id=ticket.user_id).pack(),
                )
            ]
        )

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
