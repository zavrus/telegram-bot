from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "y"}


def _parse_optional_int(value: str | None) -> int | None:
    if value is None or value.strip() == "":
        return None
    return int(value.strip())


def _parse_int_set(value: str | None) -> frozenset[int]:
    if not value or not value.strip():
        return frozenset()
    result: set[int] = set()
    for chunk in value.split(","):
        item = chunk.strip()
        if not item:
            continue
        result.add(int(item))
    return frozenset(result)


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_group_id: int
    channel_ids: frozenset[int]
    reserve_channel_id: int | None
    topic_new_id: int | None
    topic_orders_id: int | None
    topic_verify_id: int | None
    topic_system_id: int | None
    work_hours: str
    work_days: str
    timezone: str
    sla_minutes: int
    direct_enabled: bool
    orders_enabled: bool
    verify_enabled: bool
    reserve_copy_enabled: bool
    nova_poshta_api_key: str
    post_btn_order: bool
    post_btn_ask: bool
    post_btn_price: bool
    album_caption_fallback: bool
    auto_sign_channel_posts: bool
    allowed_admin_ids: frozenset[int]
    auto_claim_on_reply: bool
    database_path: Path
    locale_path: Path
    brands_path: Path
    catalog_path: Path
    log_level: str
    region: str = "ua"
    currency: str = "UAH"
    np_tracking_interval_hours: int = 3
    backup_enabled: bool = True
    backup_time: str = "03:00"
    backup_retention: int = 14
    templates_path: Path = Path("templates_uk.yaml")
    # Priority 3 settings & feature flags
    topic_cases_id: int | None = None
    cases_enabled: bool = True
    case_followup_days: int = 21
    reorder_reminders_enabled: bool = True
    broadcast_enabled: bool = True
    ai_draft_enabled: bool = False
    ai_draft_api_url: str = ""
    ai_draft_api_key: str = ""
    ai_draft_model: str = "gpt-4o-mini"
    ig_webhook_enabled: bool = False
    ig_webhook_host: str = "0.0.0.0"
    ig_webhook_port: int = 8080
    ig_verify_token: str = ""
    ig_app_secret: str = ""
    ig_page_access_token: str = ""
    export_webhook_enabled: bool = False
    export_webhook_url: str = ""
    export_webhook_token: str = ""
    export_format: str = "generic"
    # n8n / external autoposting webhook
    n8n_webhook_enabled: bool = False
    n8n_webhook_token: str = ""
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8080

    def is_admin_allowed(self, user_id: int) -> bool:
        """Return True if user_id is permitted to act as admin inside ADMIN_GROUP_ID."""
        if not self.allowed_admin_ids:
            return True
        return user_id in self.allowed_admin_ids

    def is_monitored_channel(self, chat_id: int) -> bool:
        """Return True if chat_id is one of the configured informational channels."""
        return chat_id in self.channel_ids

    @property
    def primary_channel_id(self) -> int | None:
        if not self.channel_ids:
            return None
        return min(self.channel_ids)


def load_settings(env_path: str | Path | None = None) -> Settings:
    load_dotenv(dotenv_path=env_path)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("BOT_TOKEN is required in environment / .env file")

    admin_group_raw = os.getenv("ADMIN_GROUP_ID", "").strip()
    if not admin_group_raw:
        raise ValueError("ADMIN_GROUP_ID is required in environment / .env file")
    try:
        admin_group_id = int(admin_group_raw)
    except ValueError as exc:
        raise ValueError(f"ADMIN_GROUP_ID must be an integer, got {admin_group_raw!r}") from exc

    channel_ids = _parse_int_set(os.getenv("CHANNEL_IDS", "").strip())
    allowed_admin_ids = _parse_int_set(os.getenv("ALLOWED_ADMIN_IDS"))

    root_dir = Path(__file__).resolve().parent.parent

    region_raw = (os.getenv("REGION", "ua").strip().lower() or "ua")
    region = "eu" if region_raw in {"eu", "en", "europe"} else "ua"
    default_currency = "EUR" if region == "eu" else "UAH"
    default_tz = "Europe/Berlin" if region == "eu" else "Europe/Kyiv"
    default_locale = root_dir / "locales" / ("en.yaml" if region == "eu" else "uk.yaml")
    default_catalog = root_dir / "config" / ("catalog_eu.yaml" if region == "eu" else "catalog.yaml")
    default_templates = root_dir / ("templates_en.yaml" if region == "eu" else "templates_uk.yaml")

    return Settings(
        bot_token=bot_token,
        admin_group_id=admin_group_id,
        channel_ids=channel_ids,
        reserve_channel_id=_parse_optional_int(os.getenv("RESERVE_CHANNEL_ID")),
        topic_new_id=_parse_optional_int(os.getenv("TOPIC_NEW_ID")),
        topic_orders_id=_parse_optional_int(os.getenv("TOPIC_ORDERS_ID")),
        topic_verify_id=_parse_optional_int(os.getenv("TOPIC_VERIFY_ID")),
        topic_system_id=_parse_optional_int(os.getenv("TOPIC_SYSTEM_ID")),
        work_hours=os.getenv("WORK_HOURS", "09:00-19:00").strip() or "09:00-19:00",
        work_days=os.getenv("WORK_DAYS", "1-5").strip() or "1-5",
        timezone=os.getenv("TIMEZONE", default_tz).strip() or default_tz,
        sla_minutes=int(os.getenv("SLA_MINUTES", "30").strip() or "30"),
        direct_enabled=_parse_bool(os.getenv("DIRECT_ENABLED"), default=False),
        orders_enabled=_parse_bool(os.getenv("ORDERS_ENABLED"), default=True),
        verify_enabled=_parse_bool(os.getenv("VERIFY_ENABLED"), default=True),
        reserve_copy_enabled=_parse_bool(os.getenv("RESERVE_COPY_ENABLED"), default=False),
        nova_poshta_api_key=os.getenv("NOVA_POSHTA_API_KEY", "").strip(),
        region=region,
        currency=os.getenv("CURRENCY", default_currency).strip().upper() or default_currency,
        np_tracking_interval_hours=int(
            os.getenv("NP_TRACKING_INTERVAL_HOURS", "3").strip() or "3"
        ),
        backup_enabled=_parse_bool(os.getenv("BACKUP_ENABLED"), default=True),
        backup_time=os.getenv("BACKUP_TIME", "03:00").strip() or "03:00",
        backup_retention=int(os.getenv("BACKUP_RETENTION", "14").strip() or "14"),
        templates_path=Path(
            os.getenv("TEMPLATES_PATH", str(default_templates)).strip()
            or str(default_templates)
        ),
        topic_cases_id=_parse_optional_int(os.getenv("TOPIC_CASES_ID")),
        cases_enabled=_parse_bool(os.getenv("CASES_ENABLED"), default=True),
        case_followup_days=int(os.getenv("CASE_FOLLOWUP_DAYS", "21").strip() or "21"),
        reorder_reminders_enabled=_parse_bool(
            os.getenv("REORDER_REMINDERS_ENABLED"), default=True
        ),
        broadcast_enabled=_parse_bool(os.getenv("BROADCAST_ENABLED"), default=True),
        ai_draft_enabled=_parse_bool(os.getenv("AI_DRAFT_ENABLED"), default=False),
        ai_draft_api_url=os.getenv("AI_DRAFT_API_URL", "").strip(),
        ai_draft_api_key=os.getenv("AI_DRAFT_API_KEY", "").strip(),
        ai_draft_model=os.getenv("AI_DRAFT_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        ig_webhook_enabled=_parse_bool(os.getenv("IG_WEBHOOK_ENABLED"), default=False),
        ig_webhook_host=os.getenv("IG_WEBHOOK_HOST", "0.0.0.0").strip() or "0.0.0.0",
        ig_webhook_port=int(os.getenv("IG_WEBHOOK_PORT", "8080").strip() or "8080"),
        ig_verify_token=os.getenv("IG_VERIFY_TOKEN", "").strip(),
        ig_app_secret=os.getenv("IG_APP_SECRET", "").strip(),
        ig_page_access_token=os.getenv("IG_PAGE_ACCESS_TOKEN", "").strip(),
        export_webhook_enabled=_parse_bool(os.getenv("EXPORT_WEBHOOK_ENABLED"), default=False),
        export_webhook_url=os.getenv("EXPORT_WEBHOOK_URL", "").strip(),
        export_webhook_token=os.getenv("EXPORT_WEBHOOK_TOKEN", "").strip(),
        export_format=os.getenv("EXPORT_FORMAT", "generic").strip().lower() or "generic",
        n8n_webhook_token=(n8n_tok := os.getenv("N8N_WEBHOOK_TOKEN", "").strip()),
        n8n_webhook_enabled=_parse_bool(
            os.getenv("N8N_WEBHOOK_ENABLED"), default=bool(n8n_tok)
        ),
        webhook_host=(
            os.getenv("WEBHOOK_HOST", "").strip()
            or os.getenv("IG_WEBHOOK_HOST", "0.0.0.0").strip()
            or "0.0.0.0"
        ),
        webhook_port=int(
            os.getenv("WEBHOOK_PORT", "").strip()
            or os.getenv("IG_WEBHOOK_PORT", "8080").strip()
            or "8080"
        ),
        post_btn_order=_parse_bool(os.getenv("POST_BTN_ORDER"), default=True),
        post_btn_ask=_parse_bool(os.getenv("POST_BTN_ASK"), default=True),
        post_btn_price=_parse_bool(os.getenv("POST_BTN_PRICE"), default=True),
        album_caption_fallback=_parse_bool(os.getenv("ALBUM_CAPTION_FALLBACK"), default=True),
        auto_sign_channel_posts=_parse_bool(os.getenv("AUTO_SIGN_CHANNEL_POSTS"), default=True),
        allowed_admin_ids=allowed_admin_ids,
        auto_claim_on_reply=_parse_bool(os.getenv("AUTO_CLAIM_ON_REPLY"), default=True),
        database_path=Path(os.getenv("DATABASE_PATH", "data/bot.db").strip() or "data/bot.db"),
        locale_path=Path(
            os.getenv("LOCALE_PATH", str(default_locale)).strip()
            or str(default_locale)
        ),
        brands_path=Path(
            os.getenv("BRANDS_PATH", str(root_dir / "config" / "brands.yaml")).strip()
            or str(root_dir / "config" / "brands.yaml")
        ),
        catalog_path=Path(
            os.getenv("CATALOG_PATH", str(default_catalog)).strip()
            or str(default_catalog)
        ),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
