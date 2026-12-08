from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web
from aiogram import Bot
from aiogram.types import User

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.utils import escape_html

if TYPE_CHECKING:
    from bot.services.ticket_service import TicketService

logger = logging.getLogger(__name__)

META_GRAPH_API_URL = "https://graph.facebook.com/v21.0/me/messages"


@dataclass
class InstagramMessageEvent:
    sender_id: str
    mid: str | None = None
    text: str | None = None
    attachments: list[str] = field(default_factory=list)
    sender_name: str | None = None
    sender_username: str | None = None


def verify_meta_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Verify Meta X-Hub-Signature-256 HMAC header."""
    if not app_secret:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def parse_instagram_webhook_events(payload: dict[str, Any]) -> list[InstagramMessageEvent]:
    """Extract non-echo Instagram Direct message events from a Meta webhook JSON payload."""
    events: list[InstagramMessageEvent] = []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return events

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        messaging_list = entry.get("messaging")
        if not isinstance(messaging_list, list):
            continue
        for item in messaging_list:
            if not isinstance(item, dict):
                continue
            msg = item.get("message")
            if not isinstance(msg, dict) or msg.get("is_echo"):
                continue
            sender = item.get("sender")
            if not isinstance(sender, dict) or not sender.get("id"):
                continue
            sender_id = str(sender["id"])
            text = str(msg["text"]).strip() if isinstance(msg.get("text"), str) else None
            attachments: list[str] = []
            raw_atts = msg.get("attachments")
            if isinstance(raw_atts, list):
                for att in raw_atts:
                    if isinstance(att, dict):
                        att_payload = att.get("payload")
                        if isinstance(att_payload, dict) and isinstance(att_payload.get("url"), str):
                            attachments.append(att_payload["url"])
            if text or attachments:
                events.append(
                    InstagramMessageEvent(
                        sender_id=sender_id,
                        mid=str(msg.get("mid")) if msg.get("mid") else None,
                        text=text,
                        attachments=attachments,
                    )
                )
    return events


class InstagramBridgeService:
    """
    Receives Meta Instagram Direct webhook events and bridges them into the same
    admin Forum Topics (with source='Instagram'), plus relays admin replies back to IG.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        ticket_service: TicketService,
        *,
        graph_api_url: str = META_GRAPH_API_URL,
    ) -> None:
        self.db = db
        self.settings = settings
        self.ticket_service = ticket_service
        self._graph_url = graph_api_url
        self._runner: web.AppRunner | None = None

    async def handle_incoming_event(
        self,
        bot: Bot,
        event: InstagramMessageEvent,
    ) -> int | None:
        """Create or update client's Forum Topic with source='Instagram' and post message."""
        display_name = event.sender_name or f"Instagram {event.sender_id[-6:]}"
        identity = await self.db.get_or_create_external_identity(
            platform="instagram",
            external_id=event.sender_id,
            display_name=display_name,
            username=event.sender_username,
        )

        synthetic_user = User(
            id=identity.synthetic_user_id,
            is_bot=False,
            first_name=identity.display_name or display_name,
            username=identity.username,
        )

        ticket, created, reopened = await self.ticket_service.ensure_topic(
            bot,
            synthetic_user,
            intent="ask",
            source="Instagram",
        )
        if ticket.is_banned or ticket.topic_id is None:
            return None

        parts = [t("instagram.incoming_prefix")]
        if event.text:
            parts.append(escape_html(event.text))
        for url in event.attachments:
            parts.append(t("instagram.attachment_label", url=escape_html(url)))

        await bot.send_message(
            chat_id=self.settings.admin_group_id,
            message_thread_id=ticket.topic_id,
            text="\n".join(parts),
            disable_web_page_preview=False,
        )

        if created or reopened:
            await self.db.mark_ticket_reopened_for_sla(
                identity.synthetic_user_id, text=event.text
            )
        else:
            await self.db.mark_ticket_user_message(
                identity.synthetic_user_id, text=event.text
            )

        return ticket.topic_id

    async def send_reply(self, external_id: str, text: str) -> tuple[bool, str | None]:
        """Send an admin text reply back to an Instagram Direct recipient via Meta Graph API."""
        token = self.settings.ig_page_access_token
        if not token:
            return False, t("instagram.reply_not_configured")

        payload = {
            "recipient": {"id": external_id},
            "message": {"text": text},
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.post(self._graph_url, json=payload, headers=headers) as resp:
                    if resp.status >= 400:
                        body = await resp.text()
                        return False, t("instagram.reply_failed", error=escape_html(body[:200]))
                    return True, None
        except Exception as exc:  # noqa: BLE001
            return False, t("instagram.reply_failed", error=escape_html(str(exc)))

    def build_web_app(self, bot: Bot) -> web.Application:
        app = web.Application()

        async def handle_health(_request: web.Request) -> web.Response:
            return web.json_response({"ok": True})

        async def handle_verify(request: web.Request) -> web.Response:
            mode = request.query.get("hub.mode")
            token = request.query.get("hub.verify_token")
            challenge = request.query.get("hub.challenge", "")
            if (
                mode == "subscribe"
                and self.settings.ig_verify_token
                and token == self.settings.ig_verify_token
            ):
                return web.Response(text=challenge, status=200)
            return web.Response(text="Forbidden", status=403)

        async def handle_webhook(request: web.Request) -> web.Response:
            raw_body = await request.read()
            sig = request.headers.get("X-Hub-Signature-256")
            if not verify_meta_signature(raw_body, sig, self.settings.ig_app_secret):
                return web.Response(text="Invalid signature", status=403)
            try:
                payload = await request.json()
            except Exception:  # noqa: BLE001
                return web.Response(text="Bad JSON", status=400)

            events = parse_instagram_webhook_events(payload if isinstance(payload, dict) else {})
            for ev in events:
                try:
                    await self.handle_incoming_event(bot, ev)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Error processing Instagram event %s: %s", ev.mid, exc)
            return web.Response(text="OK", status=200)

        app.router.add_get("/health", handle_health)
        app.router.add_get("/webhooks/instagram", handle_verify)
        app.router.add_post("/webhooks/instagram", handle_webhook)
        return app

    async def start_server(self, bot: Bot) -> None:
        if not self.settings.ig_webhook_enabled:
            return
        app = self.build_web_app(bot)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(
            self._runner,
            host=self.settings.ig_webhook_host,
            port=self.settings.ig_webhook_port,
        )
        await site.start()
        logger.info(
            "Instagram Direct webhook listening on http://%s:%d/webhooks/instagram",
            self.settings.ig_webhook_host,
            self.settings.ig_webhook_port,
        )

    async def stop_server(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
