from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "y"}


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


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    admin_group_id: int
    channel_ids: frozenset[int]
    channel_button_text: str
    album_caption_fallback: bool
    auto_sign_channel_posts: bool
    welcome_text: str
    welcome_from_post_text: str
    allowed_admin_ids: frozenset[int]
    auto_claim_on_reply: bool
    database_path: Path
    log_level: str

    def is_admin_allowed(self, user_id: int) -> bool:
        """Return True if user_id is permitted to act as admin inside ADMIN_GROUP_ID."""
        if not self.allowed_admin_ids:
            return True
        return user_id in self.allowed_admin_ids

    def is_monitored_channel(self, chat_id: int) -> bool:
        """Return True if chat_id is one of the configured informational channels."""
        return chat_id in self.channel_ids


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

    channel_ids_raw = os.getenv("CHANNEL_IDS", "").strip()
    channel_ids = _parse_int_set(channel_ids_raw)

    allowed_admin_ids = _parse_int_set(os.getenv("ALLOWED_ADMIN_IDS"))

    default_welcome = (
        "Здравствуйте! 👋 Напишите сюда ваш вопрос или сообщение — оно сразу попадёт "
        "к нашей команде администраторов, и мы ответим вам здесь."
    )
    default_welcome_post = (
        "Здравствуйте! 👋 Вы перешли из поста в нашем канале. Напишите ваш вопрос или "
        "комментарий — администраторы сразу увидят, к какому посту он относится, и ответят вам."
    )

    return Settings(
        bot_token=bot_token,
        admin_group_id=admin_group_id,
        channel_ids=channel_ids,
        channel_button_text=os.getenv("CHANNEL_BUTTON_TEXT", "📩 Связаться с администрацией").strip()
        or "📩 Связаться с администрацией",
        album_caption_fallback=_parse_bool(os.getenv("ALBUM_CAPTION_FALLBACK"), default=True),
        auto_sign_channel_posts=_parse_bool(os.getenv("AUTO_SIGN_CHANNEL_POSTS"), default=True),
        welcome_text=os.getenv("WELCOME_TEXT", default_welcome).strip() or default_welcome,
        welcome_from_post_text=os.getenv("WELCOME_FROM_POST_TEXT", default_welcome_post).strip()
        or default_welcome_post,
        allowed_admin_ids=allowed_admin_ids,
        auto_claim_on_reply=_parse_bool(os.getenv("AUTO_CLAIM_ON_REPLY"), default=True),
        database_path=Path(os.getenv("DATABASE_PATH", "data/bot.db").strip() or "data/bot.db"),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
