from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from bot.i18n import t

if TYPE_CHECKING:
    from bot.database import ChannelPost, Ticket, TicketStatus

PostButtonMode = Literal["none", "contact", "protocol", "intent"]


@dataclass
class StartPayload:
    intent: str | None = None  # order | ask | price | contact
    post_id: int | None = None
    channel_id: int | None = None
    source: str | None = None  # e.g., site_korus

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
    "catalog": "intent.catalog",
    "protocol": "intent.protocol",
    "price": "intent.price",
    "work": "intent.work",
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
_INTENT_POST_RE = re.compile(r"^(order|ask|catalog|protocol|price|work|contact)_(\d+)$")
_INTENT_SOURCE_RE = re.compile(
    r"^(order|ask|catalog|protocol|price|work|contact)_([A-Za-z][A-Za-z0-9_-]{1,48})$"
)
_SOURCE_ONLY_RE = re.compile(r"^((?:site|ig|fb|utm|qr|src)_[A-Za-z0-9_-]{1,48})$", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"#([^\s#.,!?;:()\[\]{}\"'«»]+)", re.UNICODE)
_UA_PHONE_RE = re.compile(r"^\+380\d{9}$")
_INTL_PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_TTN_RE = re.compile(r"^[A-Za-z0-9\-]{6,32}$")

# Longest-prefix-first calling code table -> (ISO2, flag)
_CALLING_CODE_COUNTRIES: tuple[tuple[str, str, str], ...] = (
    ("+380", "UA", "🇺🇦"),
    ("+420", "CZ", "🇨🇿"),
    ("+421", "SK", "🇸🇰"),
    ("+370", "LT", "🇱🇹"),
    ("+371", "LV", "🇱🇻"),
    ("+372", "EE", "🇪🇪"),
    ("+373", "MD", "🇲🇩"),
    ("+359", "BG", "🇧🇬"),
    ("+351", "PT", "🇵🇹"),
    ("+358", "FI", "🇫🇮"),
    ("+353", "IE", "🇮🇪"),
    ("+385", "HR", "🇭🇷"),
    ("+386", "SI", "🇸🇮"),
    ("+352", "LU", "🇱🇺"),
    ("+357", "CY", "🇨🇾"),
    ("+356", "MT", "🇲🇹"),
    ("+972", "IL", "🇮🇱"),
    ("+971", "AE", "🇦🇪"),
    ("+48", "PL", "🇵🇱"),
    ("+49", "DE", "🇩🇪"),
    ("+44", "GB", "🇬🇧"),
    ("+33", "FR", "🇫🇷"),
    ("+39", "IT", "🇮🇹"),
    ("+34", "ES", "🇪🇸"),
    ("+31", "NL", "🇳🇱"),
    ("+32", "BE", "🇧🇪"),
    ("+43", "AT", "🇦🇹"),
    ("+41", "CH", "🇨🇭"),
    ("+36", "HU", "🇭🇺"),
    ("+40", "RO", "🇷🇴"),
    ("+46", "SE", "🇸🇪"),
    ("+47", "NO", "🇳🇴"),
    ("+45", "DK", "🇩🇰"),
    ("+30", "GR", "🇬🇷"),
    ("+90", "TR", "🇹🇷"),
    ("+1", "US/CA", "🇺🇸"),
)


@dataclass(frozen=True)
class PhoneParseResult:
    phone: str
    country_code: str  # e.g. "UA", "PL", "DE", "INTL"
    country_flag: str  # e.g. "🇺🇦", "🇵🇱", "🌍"
    is_ukraine: bool
    country_mismatch: bool

    @property
    def country_badge(self) -> str:
        return f"{self.country_flag} {self.country_code}"


def detect_phone_country(phone: str | None) -> tuple[str, str]:
    """Return (ISO code, flag emoji) for a normalized E.164 phone number."""
    if not phone:
        return "INTL", "🌍"
    cleaned = phone.strip()
    for prefix, iso, flag in _CALLING_CODE_COUNTRIES:
        if cleaned.startswith(prefix):
            return iso, flag
    return "INTL", "🌍"


def is_foreign_phone_for_region(phone: str | None, *, region: str = "ua") -> bool:
    """Return True when a Ukrainian-region bot receives a non-Ukrainian phone number."""
    if not phone or region != "ua":
        return False
    return not phone.strip().startswith("+380")


def normalize_ua_phone(raw: str | None) -> str | None:
    """
    Validate and normalize a Ukrainian mobile/landline phone number to +380XXXXXXXXX.
    Accepts formats like '+380671234567', '+38 (067) 123-45-67', '380671234567', '0671234567'.
    Returns None if invalid.
    """
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-\(\)\.]+", "", raw.strip())
    if cleaned.startswith("0") and len(cleaned) == 10 and cleaned.isdigit():
        cleaned = f"+38{cleaned}"
    elif cleaned.startswith("380") and len(cleaned) == 12 and cleaned.isdigit():
        cleaned = f"+{cleaned}"
    if _UA_PHONE_RE.match(cleaned):
        return cleaned
    return None


def normalize_phone(
    raw: str | None,
    *,
    default_region: str = "ua",
    from_contact: bool = False,
) -> PhoneParseResult | None:
    """
    Validate and normalize Ukrainian or international E.164 phone numbers.
    - Ukrainian local formats ('0671234567', '380671234567', '+380671234567') always normalize to +380XXXXXXXXX.
    - International numbers with '+' or '00' prefix (or bare digits from Telegram Contact sharing) normalize to +<E.164>.
    - When default_region == 'ua', non-+380 numbers are accepted with country_mismatch=True so the bot can
      ask for an extra confirmation step and flag the order card for admins.
    """
    if not raw:
        return None

    ua = normalize_ua_phone(raw)
    if ua is not None:
        return PhoneParseResult(
            phone=ua,
            country_code="UA",
            country_flag="🇺🇦",
            is_ukraine=True,
            country_mismatch=False,
        )

    cleaned = re.sub(r"[\s\-\(\)\.]+", "", raw.strip())
    if cleaned.startswith("00") and len(cleaned) >= 9 and cleaned[2:].isdigit():
        cleaned = f"+{cleaned[2:]}"
    elif from_contact and cleaned.isdigit() and 7 <= len(cleaned) <= 15:
        cleaned = f"+{cleaned}"

    if not _INTL_PHONE_RE.match(cleaned):
        return None

    iso, flag = detect_phone_country(cleaned)
    is_ua = cleaned.startswith("+380")
    return PhoneParseResult(
        phone=cleaned,
        country_code=iso,
        country_flag=flag,
        is_ukraine=is_ua,
        country_mismatch=(default_region == "ua" and not is_ua),
    )


def normalize_ttn(raw: str | None) -> str | None:
    """Validate shipment tracking number (6..32 alphanumeric/dash chars) or tracking URL."""
    if not raw:
        return None
    stripped = raw.strip()
    if stripped.startswith(("http://", "https://")) and " " not in stripped and len(stripped) <= 256:
        return stripped
    cleaned = re.sub(r"\s+", "", stripped)
    if _TTN_RE.match(cleaned):
        return cleaned
    return None


def build_novaposhta_tracking_url(ttn: str) -> str:
    return f"https://tracking.novaposhta.ua/#/uk?id={ttn}"


def build_tracking_url(tracking_number: str, *, region: str = "ua") -> str:
    """Return Nova Poshta link for UA, direct URL if provided, or universal 17TRACK link for EU."""
    if tracking_number.startswith(("http://", "https://")):
        return tracking_number
    if region == "eu":
        return f"https://t.17track.net/en#nums={tracking_number}"
    return build_novaposhta_tracking_url(tracking_number)


def extract_hashtags(text: str | None) -> set[str]:
    """Return lowercase hashtags including leading '#' found in text."""
    if not text:
        return set()
    return {f"#{m.group(1).lower()}" for m in _HASHTAG_RE.finditer(text)}


def detect_post_button_mode(text: str | None) -> PostButtonMode:
    """
    Determine which buttons should be attached to a channel post based on hashtags:
    - #nobuttons -> 'none' (do not edit post)
    - #протокол or #protocol -> 'protocol' ('📄 Отримати протокол' + '💬 Консультація')
    - #info or #навчання -> 'contact' (single button '💬 Зв'язатися')
    - otherwise -> 'intent' (3 intent buttons: Замовити / Консультація / Ціни)
    """
    tags = extract_hashtags(text)
    if "#nobuttons" in tags:
        return "none"
    if "#протокол" in tags or "#protocol" in tags:
        return "protocol"
    if "#info" in tags or "#навчання" in tags or "#training" in tags:
        return "contact"
    return "intent"


def parse_start_payload(payload: str | None) -> StartPayload:
    """
    Parse Telegram /start deep link payload into structured StartPayload.
    Supported formats:
      - order_123, ask_123, price_123, contact_123
      - order_site_korus, ask_site_pressensa, ...
      - site_korus, site_pressensa, site_tbtc
      - legacy: p_<channel>_<post_id>
    """
    if not payload or not payload.strip():
        return StartPayload()

    raw = payload.strip()

    legacy = decode_start_payload(raw)
    if legacy is not None:
        return StartPayload(intent="contact", channel_id=legacy[0], post_id=legacy[1])

    m_post = _INTENT_POST_RE.match(raw)
    if m_post:
        return StartPayload(intent=m_post.group(1), post_id=int(m_post.group(2)))

    m_src_intent = _INTENT_SOURCE_RE.match(raw)
    if m_src_intent:
        return StartPayload(intent=m_src_intent.group(1), source=m_src_intent.group(2).lower())

    m_src = _SOURCE_ONLY_RE.match(raw)
    if m_src:
        return StartPayload(source=m_src.group(1).lower())

    return StartPayload()


_KNOWN_BRAND_DISPLAY: dict[str, str] = {
    "korus": "Korus",
    "vector": "Vector",
    "pressensa": "Pressensa",
    "tbtc": "TBTC",
}


def format_source_label(source: str | None, *, has_post: bool = False) -> str:
    """Format a source tag like 'site_korus' into a readable Ukrainian label 'Сайт (Korus)'."""
    if not source:
        return t("source.channel") if has_post else t("source.direct_bot")

    raw = source.strip()
    lowered = raw.lower()
    if lowered == "channel_pin":
        return t("source.channel_pin")
    for prefix, locale_key in (
        ("site_", "source.site_prefix"),
        ("ig_", "source.instagram"),
        ("fb_", "source.facebook"),
    ):
        if lowered.startswith(prefix):
            suffix = raw[len(prefix) :]
            pretty = _KNOWN_BRAND_DISPLAY.get(suffix.lower(), suffix)
            return f"{t(locale_key)} ({escape_html(pretty)})"

    return escape_html(raw)


def build_intent_deep_link(bot_username: str, intent: str, post_id: int) -> str:
    return f"https://t.me/{bot_username}?start={intent}_{post_id}"


def build_album_footer_html(
    *,
    bot_username: str,
    post_id: int,
    mode: PostButtonMode,
    include_order: bool = True,
    include_ask: bool = True,
    include_price: bool = True,
) -> tuple[str, int] | None:
    """
    Build HTML footer links and plain-text length for a media group album caption.
    Returns (html_str, plain_len) or None if no links should be added.
    """
    if mode == "none":
        return None

    if mode == "contact":
        label = t("post.btn_contact")
        url = build_intent_deep_link(bot_username, "contact", post_id)
        return f'<a href="{url}">{escape_html(label)}</a>', len(label)

    if mode == "protocol":
        proto_lbl = t("post.album_protocol")
        proto_url = build_intent_deep_link(bot_username, "protocol", post_id)
        parts_html = [f'<a href="{proto_url}">{escape_html(proto_lbl)}</a>']
        parts_plain = [proto_lbl]
        if include_ask:
            ask_lbl = t("post.album_ask")
            ask_url = build_intent_deep_link(bot_username, "ask", post_id)
            parts_html.append(f'<a href="{ask_url}">{escape_html(ask_lbl)}</a>')
            parts_plain.append(ask_lbl)
        sep = " · "
        return sep.join(parts_html), len(sep.join(parts_plain))

    parts_html: list[str] = []
    parts_plain: list[str] = []
    if include_order:
        lbl = t("post.album_order")
        parts_html.append(f'<a href="{build_intent_deep_link(bot_username, "order", post_id)}">{escape_html(lbl)}</a>')
        parts_plain.append(lbl)
    if include_ask:
        lbl = t("post.album_ask")
        parts_html.append(f'<a href="{build_intent_deep_link(bot_username, "ask", post_id)}">{escape_html(lbl)}</a>')
        parts_plain.append(lbl)
    if include_price:
        lbl = t("post.album_price")
        parts_html.append(f'<a href="{build_intent_deep_link(bot_username, "price", post_id)}">{escape_html(lbl)}</a>')
        parts_plain.append(lbl)

    if not parts_html:
        return None

    sep = " · "
    return sep.join(parts_html), len(sep.join(parts_plain))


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
    source_val = format_source_label(source_raw, has_post=(ticket.source_post_id is not None))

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
