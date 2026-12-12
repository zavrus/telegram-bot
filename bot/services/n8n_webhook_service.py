from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass
from typing import Any

from aiohttp import web
from aiogram import Bot

from bot.catalog import BrandRegistry
from bot.config import Settings
from bot.database import Database
from bot.handlers.channel import sign_external_channel_post
from bot.services.reserve_service import ReserveCopyService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class N8NChannelPostPayload:
    channel_id: int
    message_id: int
    text: str
    text_is_html: bool = False
    channel_username: str | None = None
    channel_title: str | None = None
    media_group_id: str | None = None
    album_message_ids: tuple[int, ...] = ()


def _coerce_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.strip().lstrip("-").isdigit():
        return int(val.strip())
    return None


def parse_n8n_channel_payload(
    raw: Any,
    *,
    default_channel_id: int | None = None,
) -> N8NChannelPostPayload | None:
    """
    Parse incoming n8n webhook JSON into N8NChannelPostPayload.
    Accepts:
      1) Raw Telegram Bot API response ({ok: true, result: {...}} or result: [{...}, ...])
      2) Unwrapped Telegram Message object or array of album Message objects
      3) Simple flat JSON: {channel_id?, message_id, text/caption?, is_album?, message_ids?}
    """
    node: Any = raw
    if isinstance(node, dict) and "result" in node and isinstance(node["result"], (dict, list)):
        node = node["result"]

    # Case A: Album array (e.g. direct output of Telegram sendMediaGroup)
    if isinstance(node, list):
        items = [m for m in node if isinstance(m, dict)]
        if not items:
            return None
        first = items[0]
        chat = first.get("chat") if isinstance(first.get("chat"), dict) else {}
        channel_id = (
            _coerce_int(chat.get("id"))
            or _coerce_int(first.get("channel_id"))
            or _coerce_int(first.get("chat_id"))
            or default_channel_id
        )
        msg_ids = [mid for m in items if (mid := _coerce_int(m.get("message_id"))) is not None]
        if channel_id is None or not msg_ids:
            return None
        # Find caption/text from first item that carries one
        text = ""
        for m in items:
            candidate = m.get("caption") or m.get("text")
            if isinstance(candidate, str) and candidate.strip():
                text = candidate
                break
        mg_id = first.get("media_group_id")
        return N8NChannelPostPayload(
            channel_id=channel_id,
            message_id=msg_ids[0],
            text=text,
            text_is_html=bool(first.get("text_is_html", False)),
            channel_username=str(chat["username"]) if chat.get("username") else None,
            channel_title=str(chat["title"]) if chat.get("title") else None,
            media_group_id=str(mg_id) if mg_id else f"n8n_{msg_ids[0]}",
            album_message_ids=tuple(msg_ids),
        )

    if not isinstance(node, dict):
        return None

    chat = node.get("chat") if isinstance(node.get("chat"), dict) else {}
    channel_id = (
        _coerce_int(node.get("channel_id"))
        or _coerce_int(node.get("chat_id"))
        or _coerce_int(chat.get("id"))
        or default_channel_id
    )
    message_id = _coerce_int(node.get("message_id"))

    raw_ids = node.get("message_ids")
    album_ids: list[int] = []
    if isinstance(raw_ids, list):
        album_ids = [mid for x in raw_ids if (mid := _coerce_int(x)) is not None]
        if message_id is None and album_ids:
            message_id = album_ids[0]

    if channel_id is None or message_id is None:
        return None

    raw_text = node.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        raw_text = node.get("caption")
    text = raw_text if isinstance(raw_text, str) else ""

    mg_id_raw = node.get("media_group_id")
    is_album_flag = bool(node.get("is_album", False))
    mg_id = str(mg_id_raw) if mg_id_raw else (f"n8n_{message_id}" if is_album_flag else None)

    return N8NChannelPostPayload(
        channel_id=channel_id,
        message_id=message_id,
        text=text,
        text_is_html=bool(node.get("text_is_html", False)),
        channel_username=(
            str(chat["username"])
            if chat.get("username")
            else (str(node["channel_username"]) if node.get("channel_username") else None)
        ),
        channel_title=(
            str(chat["title"])
            if chat.get("title")
            else (str(node["channel_title"]) if node.get("channel_title") else None)
        ),
        media_group_id=mg_id,
        album_message_ids=tuple(album_ids),
    )


def verify_webhook_token(request: web.Request, expected_token: str) -> bool:
    """Validate secret token via Authorization: Bearer, X-Webhook-Token, or ?token=..."""
    if not expected_token:
        return True
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        supplied = auth[7:].strip()
        if hmac.compare_digest(supplied, expected_token):
            return True
    header_tok = request.headers.get("X-Webhook-Token", "").strip()
    if header_tok and hmac.compare_digest(header_tok, expected_token):
        return True
    query_tok = request.query.get("token", "").strip()
    if query_tok and hmac.compare_digest(query_tok, expected_token):
        return True
    return False


class N8NWebhookService:
    """
    Exposes POST /webhooks/channel_post so external autoposters (e.g. n8n) can notify the bot
    after publishing a channel post, allowing the bot to detect hashtags/brand, save to DB,
    duplicate cleanly to Reserve, and attach intent buttons or album caption links.
    """

    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        brand_registry: BrandRegistry,
        reserve_service: ReserveCopyService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.brand_registry = brand_registry
        self.reserve_service = reserve_service
        self._runner: web.AppRunner | None = None

    def register_routes(self, app: web.Application, bot: Bot, bot_username: str) -> None:
        async def handle_channel_post_webhook(request: web.Request) -> web.Response:
            if not verify_webhook_token(request, self.settings.n8n_webhook_token):
                return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                return web.json_response({"ok": False, "error": "invalid_json"}, status=400)

            parsed = parse_n8n_channel_payload(
                body,
                default_channel_id=self.settings.primary_channel_id,
            )
            if parsed is None:
                return web.json_response(
                    {"ok": False, "error": "missing_channel_id_or_message_id"},
                    status=400,
                )

            result = await sign_external_channel_post(
                bot=bot,
                settings=self.settings,
                db=self.db,
                bot_username=bot_username,
                brand_registry=self.brand_registry,
                channel_id=parsed.channel_id,
                message_id=parsed.message_id,
                text=parsed.text,
                text_is_html=parsed.text_is_html,
                channel_username=parsed.channel_username,
                channel_title=parsed.channel_title,
                media_group_id=parsed.media_group_id,
                album_message_ids=list(parsed.album_message_ids) if parsed.album_message_ids else None,
                reserve_service=self.reserve_service,
            )
            status = 200 if result.get("ok") else 400
            return web.json_response(result, status=status)

        app.router.add_post("/webhooks/channel_post", handle_channel_post_webhook)

    def build_web_app(self, bot: Bot, bot_username: str) -> web.Application:
        app = web.Application()

        async def handle_health(_request: web.Request) -> web.Response:
            return web.json_response({"ok": True})

        app.router.add_get("/health", handle_health)
        self.register_routes(app, bot, bot_username)
        return app

    async def start_server(
        self,
        bot: Bot,
        bot_username: str,
        *,
        app: web.Application | None = None,
    ) -> None:
        if not self.settings.n8n_webhook_enabled:
            return
        if not self.settings.n8n_webhook_token:
            logger.warning(
                "N8N_WEBHOOK_ENABLED=true without N8N_WEBHOOK_TOKEN — endpoint is unauthenticated! "
                "Set N8N_WEBHOOK_TOKEN in .env."
            )
        web_app = app if app is not None else self.build_web_app(bot, bot_username)
        self._runner = web.AppRunner(web_app)
        await self._runner.setup()
        site = web.TCPSite(
            self._runner,
            host=self.settings.webhook_host,
            port=self.settings.webhook_port,
        )
        await site.start()
        logger.info(
            "n8n channel-post webhook listening on http://%s:%d/webhooks/channel_post",
            self.settings.webhook_host,
            self.settings.webhook_port,
        )

    async def stop_server(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
