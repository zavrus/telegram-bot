from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, User

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database, UserProfile
from bot.i18n import t
from bot.services.ticket_service import TicketService
from bot.utils import build_topic_link, escape_html, format_person_label

if TYPE_CHECKING:
    from bot.services.topics_service import ServiceTopicsManager

logger = logging.getLogger(__name__)


class VerifyAction(CallbackData, prefix="ver"):
    action: str  # approve, reject, more
    user_id: int


_ROLE_LOCALE_KEYS: dict[str, str] = {
    "doctor": "verify.role_doctor",
    "cosmetologist": "verify.role_cosmetologist",
    "clinic": "verify.role_clinic",
}


def format_role_label(role: str | None) -> str:
    if not role:
        return "—"
    key = _ROLE_LOCALE_KEYS.get(role)
    return t(key) if key else escape_html(role)


def render_verify_card(profile: UserProfile) -> str:
    name = format_person_label(profile.full_name, profile.username, profile.user_id)
    text = t(
        "verify.card",
        name=name,
        role=format_role_label(profile.role),
        city=escape_html(profile.city or "—"),
    )
    text += t("verify.card_extra", user_id=profile.user_id)
    return text


def build_verify_admin_keyboard(
    user_id: int,
    *,
    topic_url: str | None = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=t("verify.btn_approve"),
                callback_data=VerifyAction(action="approve", user_id=user_id).pack(),
            ),
            InlineKeyboardButton(
                text=t("verify.btn_reject"),
                callback_data=VerifyAction(action="reject", user_id=user_id).pack(),
            ),
        ],
        [
            InlineKeyboardButton(
                text=t("verify.btn_more"),
                callback_data=VerifyAction(action="more", user_id=user_id).pack(),
            )
        ],
    ]
    if topic_url:
        rows.append([InlineKeyboardButton(text=t("btn.open_topic"), url=topic_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_price_chooser_keyboard() -> InlineKeyboardMarkup:
    """Two-price selector shown strictly to verified specialists."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("verify.price_btn_korus"),
                    callback_data="price:get:korus",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("verify.price_btn_pressensa"),
                    callback_data="price:get:pressensa",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("verify.price_btn_both"),
                    callback_data="price:get:both",
                )
            ],
        ]
    )


def map_brand_to_price_group(brand: str | None) -> str | None:
    """Map any brand name to one of the two price lists: 'pressensa' or 'korus'."""
    if not brand:
        return None
    low = brand.strip().lower()
    if low == "pressensa":
        return "pressensa"
    if low in {"korus", "vector", "tbtc"}:
        return "korus"
    return None


class VerifyService:
    """Manages B2B specialist verification and price list delivery."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        catalog: Catalog,
        ticket_service: TicketService,
        topics_service: ServiceTopicsManager | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.catalog = catalog
        self.ticket_service = ticket_service
        self.topics_service = topics_service

    async def is_verified(self, user_id: int) -> bool:
        profile = await self.db.get_user(user_id)
        return bool(profile and profile.verify_status == "approved")

    async def submit_verification(
        self,
        bot: Bot,
        user: User,
        *,
        role: str,
        city: str,
        doc_file_id: str,
        doc_is_photo: bool = True,
    ) -> UserProfile:
        """Persist file_id-only verification submission and post card to Verification topic."""
        profile = await self.db.set_user_verification_submission(
            user.id,
            full_name=user.full_name,
            username=user.username,
            role=role,
            city=city,
            doc_file_id=doc_file_id,
        )

        ticket, _, _ = await self.ticket_service.ensure_topic(
            bot,
            user,
            intent="price",
        )
        await self.ticket_service.refresh_card_and_topic(bot, ticket)

        target_thread_id: int | None = None
        if self.topics_service is not None:
            target_thread_id = await self.topics_service.get_topic_id(bot, "verify")
        if target_thread_id is None:
            target_thread_id = ticket.topic_id

        topic_url = (
            build_topic_link(self.settings.admin_group_id, ticket.topic_id)
            if ticket.topic_id is not None
            else None
        )
        card_text = render_verify_card(profile)
        kb = build_verify_admin_keyboard(user.id, topic_url=topic_url)

        sent_msg = None
        if target_thread_id is not None:
            try:
                if doc_is_photo:
                    sent_msg = await bot.send_photo(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=target_thread_id,
                        photo=doc_file_id,
                        caption=card_text,
                        reply_markup=kb,
                    )
                else:
                    sent_msg = await bot.send_document(
                        chat_id=self.settings.admin_group_id,
                        message_thread_id=target_thread_id,
                        document=doc_file_id,
                        caption=card_text,
                        reply_markup=kb,
                    )
            except TelegramBadRequest as exc:
                logger.warning("Could not attach doc preview in verify topic: %s", exc)
                sent_msg = await bot.send_message(
                    chat_id=self.settings.admin_group_id,
                    message_thread_id=target_thread_id,
                    text=card_text,
                    reply_markup=kb,
                )

        if sent_msg is not None:
            await self.db.set_user_verify_card_msg_id(user.id, sent_msg.message_id)
            profile.verify_card_msg_id = sent_msg.message_id

        if self.topics_service is not None and ticket.topic_id is not None:
            new_topic_id = await self.topics_service.get_topic_id(bot, "new")
            if new_topic_id is not None and new_topic_id != target_thread_id:
                await self.topics_service.notify_new_verification(
                    bot,
                    profile=profile,
                    role_label=format_role_label(role),
                    client_topic_id=ticket.topic_id,
                )

        return profile

    async def approve(self, bot: Bot, user_id: int, admin: User) -> UserProfile | None:
        profile = await self.db.set_user_verify_status(user_id, "approved")
        if profile is None:
            return None

        ticket = await self.db.get_ticket_by_user(user_id)
        if ticket is not None:
            await self.ticket_service.refresh_card_and_topic(bot, ticket)

        try:
            await bot.send_message(chat_id=user_id, text=t("verify.approved"))
            await bot.send_message(
                chat_id=user_id,
                text=t("verify.price_choose"),
                reply_markup=build_price_chooser_keyboard(),
            )
            await self.send_price_list(bot, user_id, brand=ticket.brand if ticket else None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not send approval/prices to user %s: %s", user_id, exc)

        return profile

    async def reject(self, bot: Bot, user_id: int, admin: User) -> UserProfile | None:
        profile = await self.db.set_user_verify_status(user_id, "rejected")
        if profile is None:
            return None

        ticket = await self.db.get_ticket_by_user(user_id)
        if ticket is not None:
            await self.ticket_service.refresh_card_and_topic(bot, ticket)

        try:
            await bot.send_message(chat_id=user_id, text=t("verify.rejected"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not send rejection notice to user %s: %s", user_id, exc)

        return profile

    async def request_more_info(self, bot: Bot, user_id: int, note: str) -> None:
        await bot.send_message(
            chat_id=user_id,
            text=t("verify.need_more", note=escape_html(note)),
        )

    def render_catalog_prices_text(
        self,
        brand: str | None = None,
        *,
        group: str | None = None,
    ) -> str | None:
        all_brands = self.catalog.list_brands()
        effective_group = group or map_brand_to_price_group(brand)

        if effective_group == "pressensa":
            brands_to_show = [b for b in all_brands if b.lower() == "pressensa"]
        elif effective_group == "korus":
            brands_to_show = [b for b in all_brands if b.lower() != "pressensa"]
        elif brand and self.catalog.list_products(brand):
            brands_to_show = [brand]
        else:
            brands_to_show = all_brands

        lines: list[str] = [t("verify.price_header")]
        has_any = False
        for b in brands_to_show:
            products = self.catalog.list_products(b)
            priced = [p for p in products if p.price]
            if not priced:
                continue
            has_any = True
            lines.append(f"\n<b>{escape_html(b)}</b>")
            for p in priced:
                lines.append(f"• {escape_html(p.name)} — <b>{escape_html(p.price or '')}</b>")
        return "\n".join(lines) if has_any else None

    async def send_price_list(
        self,
        bot: Bot,
        user_id: int,
        *,
        brand: str | None = None,
        group: str | None = None,
    ) -> bool:
        """
        Deliver price files and/or catalog prices ONLY to verified specialists.
        Supports two canonical price groups:
          - 'korus' (Korus, Vector, TBTC — everything except Pressensa)
          - 'pressensa' (Pressensa only)
          - 'both' / None (all uploaded price lists)
        Returns True if prices were sent, False if user is not verified.
        """
        if not await self.is_verified(user_id):
            return False

        effective_group = (
            group.strip().lower()
            if group and group.strip().lower() in {"korus", "pressensa", "both"}
            else map_brand_to_price_group(brand)
        )

        uploaded = await self.db.list_prices()
        sent_any = False

        if uploaded:
            if effective_group == "pressensa":
                selected = [p for p in uploaded if p.brand.lower() == "pressensa"]
            elif effective_group == "korus":
                selected = [p for p in uploaded if p.brand.lower() != "pressensa"]
            else:
                selected = uploaded

            for item in selected:
                low_b = item.brand.lower()
                default_cap = (
                    t("verify.price_label_pressensa")
                    if low_b == "pressensa"
                    else (
                        t("verify.price_label_korus")
                        if low_b == "korus"
                        else t("verify.price_label_generic", brand=item.brand)
                    )
                )
                caption = item.caption or default_cap
                try:
                    if item.file_id:
                        await bot.send_document(
                            chat_id=user_id,
                            document=item.file_id,
                            caption=escape_html(caption),
                        )
                        sent_any = True
                    elif item.caption:
                        await bot.send_message(chat_id=user_id, text=escape_html(item.caption))
                        sent_any = True
                except TelegramBadRequest as exc:
                    logger.warning("Failed to send price document for %s: %s", item.brand, exc)

        catalog_text = self.render_catalog_prices_text(
            brand=brand,
            group=None if effective_group == "both" else effective_group,
        )
        if catalog_text:
            await bot.send_message(chat_id=user_id, text=catalog_text)
            sent_any = True

        if not sent_any:
            await bot.send_message(chat_id=user_id, text=t("verify.price_empty"))

        return True
