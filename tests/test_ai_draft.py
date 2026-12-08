from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Database, Ticket
from bot.handlers.admin_topic import _post_ai_draft_in_topic
from bot.i18n import t
from bot.keyboards import build_ticket_card_keyboard
from bot.services.ai_draft_service import AIDraftService


def _make_settings(
    db_path: Path,
    *,
    enabled: bool = True,
    api_url: str = "",
) -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
        topic_new_id=101,
        topic_orders_id=202,
        topic_verify_id=303,
        topic_system_id=404,
        work_hours="09:00-19:00",
        work_days="1-5",
        timezone="Europe/Kyiv",
        sla_minutes=30,
        direct_enabled=False,
        orders_enabled=True,
        verify_enabled=True,
        reserve_copy_enabled=False,
        nova_poshta_api_key="",
        post_btn_order=True,
        post_btn_ask=True,
        post_btn_price=True,
        album_caption_fallback=True,
        auto_sign_channel_posts=True,
        allowed_admin_ids=frozenset(),
        auto_claim_on_reply=True,
        database_path=db_path,
        locale_path=Path("locales/uk.yaml"),
        brands_path=Path("config/brands.yaml"),
        catalog_path=Path("config/catalog.yaml"),
        log_level="INFO",
        ai_draft_enabled=enabled,
        ai_draft_api_url=api_url,
        ai_draft_api_key="test_key",
    )


class AIDraftTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "ai.db"
        self.db = Database(self.db_path)
        await self.db.connect()
        self.catalog = Catalog()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    def _sample_ticket(self) -> Ticket:
        return Ticket(
            user_id=5050,
            topic_id=808,
            card_message_id=809,
            user_full_name="Марина Коваль",
            user_username="marina_k",
            status="new",
            assigned_admin_id=None,
            assigned_admin_name=None,
            assigned_admin_username=None,
            source_channel_id=None,
            source_post_id=None,
            is_banned=False,
            created_at="",
            updated_at="",
            brand="Vector",
            intent="ask",
            last_user_text="Скільки коштує Vector PN Premium?",
        )

    def test_draft_button_respects_feature_flag(self) -> None:
        tk = self._sample_ticket()
        kb_off = build_ticket_card_keyboard(tk, ai_draft_enabled=False)
        self.assertNotIn(t("btn.draft"), [b.text for r in kb_off.inline_keyboard for b in r])
        kb_on = build_ticket_card_keyboard(tk, ai_draft_enabled=True)
        self.assertIn(t("btn.draft"), [b.text for r in kb_on.inline_keyboard for b in r])

    async def test_fallback_hides_prices_for_unverified_and_shows_for_verified(self) -> None:
        settings = _make_settings(self.db_path, enabled=True, api_url="")
        svc = AIDraftService(settings, self.catalog)
        tk = self._sample_ticket()

        draft_unver = await svc.generate_draft(
            question="Скільки коштує Vector PN Premium?", ticket=tk, is_verified=False
        )
        assert draft_unver is not None
        self.assertNotIn("3200", draft_unver)
        self.assertIn("верифікації", draft_unver)

        draft_ver = await svc.generate_draft(
            question="Скільки коштує Vector PN Premium?", ticket=tk, is_verified=True
        )
        assert draft_ver is not None
        self.assertIn("3200", draft_ver)

    async def test_external_creofriendbot_and_openai_endpoints_and_never_autosends(self) -> None:
        tk = self._sample_ticket()

        # 1. CreoFriendBot KB JSON format
        s_kb = _make_settings(self.db_path, enabled=True, api_url="https://kb.example/api/draft")
        svc_kb = AIDraftService(s_kb, self.catalog)
        with patch.object(svc_kb, "_post_json", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = {"answer": "Рекомендований курс Vector PN Premium — 3 процедури."}
            res = await svc_kb.generate_draft(question="Який курс?", ticket=tk, is_verified=True)
            self.assertEqual(res, "Рекомендований курс Vector PN Premium — 3 процедури.")

        # 2. OpenAI chat/completions format + verify _post_ai_draft_in_topic ONLY sends to admin_group_id!
        s_oai = _make_settings(
            self.db_path, enabled=True, api_url="https://api.openai.com/v1/chat/completions"
        )
        svc_oai = AIDraftService(s_oai, self.catalog)
        bot = AsyncMock()
        with patch.object(svc_oai, "_post_json", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = {
                "choices": [{"message": {"content": "Вітаємо! Відповідаємо на ваш запит."}}]
            }
            ok, _ = await _post_ai_draft_in_topic(
                bot=bot,
                settings=s_oai,
                db=self.db,
                ai_draft_service=svc_oai,
                ticket=tk,
            )
            self.assertTrue(ok)

        bot.send_message.assert_awaited_once()
        sent_chat_id = bot.send_message.await_args.kwargs["chat_id"]
        self.assertEqual(sent_chat_id, s_oai.admin_group_id)
        self.assertNotEqual(sent_chat_id, tk.user_id)


if __name__ == "__main__":
    unittest.main()
