from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING

from bot.i18n import t

if TYPE_CHECKING:
    from bot.database import ChannelPost, Ticket, TicketStatus

# Telegram Forum Topic allowed icon_color values
TOPIC_COLOR_BLUE = 0x6FB9F0
TOPIC_COLOR_YELLOW = 0xFFD67E
TOPIC_COLOR_VIOLET = 0xCB86DB
TOPIC_COLOR_GREEN = 0x8EEE98
TOPIC_COLOR_RED = 0xFB6F5F

STATUS_TOPIC_PREFIX: dict[str, str] = {
    "new": "🆕",
    "in_progress": "🛠",
    "direct": "🤝",
    "closed": "✅",
}

_STATUS_LOCALE_KEYS: dict[str, str] = {
    "new": "status.new",
    "in_progress": "status.in_work",
    "direct": "status.direct",
    "closed": "status.closed",
}

_INTENT_LOCALE_KEYS: dict[str, str] = {
    "order": "intent.order",
    "ask": "intent.ask",
    "price": "intent.price",
    "contact": "intent.contact",
}

_VERIFY_LOCALE_KEYS: dict[str, str] = {
    "none": "verify_status.none",
    "pending": "verify_status.pending",
    "approved": "verify_status.approved",
    "rejected": "verify_status.rejected",
}

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_START_PAYLOAD_RE = re.compile(r"^p_(\d+)_(\d+)$")


def escape_html(text: str) -> str:
    return html.escape(text, quote=True)


def truncate_text(text: str, max_len: int) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def is_valid_telegram_username(username: str) -> bool:
    clean = username.strip().lstrip("@")
    return bool(_USERNAME_RE.match(clean))


def normalize_username(username: str) -> str:
    return username.strip().lstrip("@")


def strip_channel_prefix(channel_id: int) -> str:
    """Convert Telegram channel id like -1001234567890 into '1234567890'."""
    raw = str(channel_id)
    if raw.startswith("-100"):
        return raw[4:]
    return raw.lstrip("-")


def encode_start_payload(channel_id: int, message_id: int) -> str:
    """Encode legacy channel post reference into Telegram /start payload (<= 64 chars)."""
    return f"p_{strip_channel_prefix(channel_id)}_{message_id}"


def decode_start_payload(payload: str | None) -> tuple[int, int] | None:
    """Decode legacy /start payload 'p_<channel>_<msg>' back to (-100<channel>, <msg>)."""
    if not payload:
        return None
    match = _START_PAYLOAD_RE.match(payload.strip())
    if not match:
        return None
    channel_num, msg_num = match.groups()
    return int(f"-100{channel_num}"), int(msg_num)


def build_bot_deep_link(bot_username: str, channel_id: int, message_id: int) -> str:
    payload = encode_start_payload(channel_id, message_id)
    return f"https://t.me/{bot_username}?start={payload}"


def build_post_link(
    channel_id: int,
    message_id: int,
    channel_username: str | None = None,
) -> str:
    if channel_username:
        return f"https://t.me/{channel_username}/{message_id}"
    return f"https://t.me/c/{strip_channel_prefix(channel_id)}/{message_id}"


def build_topic_link(admin_group_id: int, topic_id: int) -> str:
    return f"https://t.me/c/{strip_channel_prefix(admin_group_id)}/{topic_id}"


def build_user_profile_url(user_id: int, username: str | None) -> str:
    if username:
        return f"https://t.me/{username}"
    return f"tg://user?id={user_id}"


def format_person_label(full_name: str, username: str | None, user_id: int | None = None) -> str:
    safe_name = escape_html(full_name or "—")
    if username:
        return f"{safe_name} (@{escape_html(username)})"
    if user_id is not None:
        return f'<a href="tg://user?id={user_id}">{safe_name}</a>'
    return safe_name


def format_status_label(status: str) -> str:
    key = _STATUS_LOCALE_KEYS.get(status)
    return t(key) if key else status


def format_intent_label(intent: str | None) -> str:
    if not intent:
        return t("intent.unknown")
    key = _INTENT_LOCALE_KEYS.get(intent)
    return t(key) if key else escape_html(intent)


def format_verify_status(verify_status: str | None) -> str:
    key = _VERIFY_LOCALE_KEYS.get(verify_status or "none", "verify_status.none")
    return t(key)


def build_topic_name(
    *,
    full_name: str,
    username: str | None,
    user_id: int,
    status: TicketStatus,
    is_banned: bool = False,
) -> str:
    """Build a Telegram-safe Forum Topic title (1..128 chars)."""
    prefix = "🚫" if is_banned else STATUS_TOPIC_PREFIX.get(status, "💬")
    clean_name = " ".join((full_name or "").split()) or f"User {user_id}"
    if username:
        base = f"{prefix} {clean_name} (@{username})"
    else:
        base = f"{prefix} {clean_name} [{user_id}]"
    if len(base) > 128:
        base = base[:127].rstrip() + "…"
    return base


def is_internal_note(text: str | None) -> bool:
    """Messages starting with '#' or '!' are internal admin notes, never sent to the user."""
    if not text:
        return False
    stripped = text.lstrip()
    return stripped.startswith("#") or stripped.startswith("!")


def render_ticket_card(
    ticket: Ticket,
    post: ChannelPost | None = None,
    *,
    verify_status: str = "none",
) -> str:
    """Render HTML text for the pinned control card inside a user's admin topic."""
    status_label = format_status_label(ticket.status)
    if ticket.is_banned:
        status_label = f"{status_label} • {t('card.banned_badge')}"

    safe_name = escape_html(ticket.user_full_name or "—")
    if ticket.user_username:
        title_line = f"<b>{t('card.title', name=safe_name, username=escape_html(ticket.user_username))}</b>"
    else:
        title_line = f"<b>{t('card.title_no_username', name=safe_name)}</b>"

    intent_val = format_intent_label(getattr(ticket, "intent", None))
    brand_raw = getattr(ticket, "brand", None)
    brand_val = escape_html(brand_raw) if brand_raw else t("brand.unknown")
    source_raw = getattr(ticket, "source", None)
    if source_raw:
        source_val = escape_html(source_raw)
    elif ticket.source_post_id is not None:
        source_val = t("source.channel")
    else:
        source_val = t("source.direct_bot")

    fields_line = t(
        "card.fields",
        intent=intent_val,
        brand=brand_val,
        source=source_val,
        verify_status=format_verify_status(verify_status),
        status=status_label,
    )

    lines: list[str] = [
        title_line,
        fields_line,
        "",
        t("card.id_line", user_id=ticket.user_id),
    ]

    if ticket.assigned_admin_id is not None:
        admin_label = format_person_label(
            ticket.assigned_admin_name or "—",
            ticket.assigned_admin_username,
            ticket.assigned_admin_id,
        )
        lines.append(t("card.assignee_line", admin=admin_label))
    else:
        lines.append(t("card.assignee_none"))

    if ticket.source_channel_id is not None and ticket.source_post_id is not None:
        post_url = build_post_link(
            ticket.source_channel_id,
            ticket.source_post_id,
            post.channel_username if post else None,
        )
        channel_title = (
            f" ({escape_html(post.channel_title)})"
            if post and post.channel_title
            else ""
        )
        lines.append(
            t(
                "card.post_line",
                url=post_url,
                post_id=ticket.source_post_id,
                channel_title=channel_title,
            )
        )
        preview = getattr(post, "preview_text", None) or getattr(post, "excerpt", None)
        if post and preview:
            lines.append(f"<i>«{escape_html(truncate_text(preview, 140))}»</i>")

    lines.extend(["", t("card.hint_reply"), t("card.hint_notes")])
    return "\n".join(lines)
