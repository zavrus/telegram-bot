from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from bot.database import Ticket
from bot.i18n import LocaleStore, t
from bot.keyboards import build_main_menu_keyboard, build_ticket_card_keyboard
from bot.utils import render_ticket_card

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = PROJECT_ROOT / "bot"
LOCALE_PATH = PROJECT_ROOT / "locales" / "uk.yaml"

# Characters uniquely Russian in Cyrillic (absent in Ukrainian alphabet)
_RUSSIAN_ONLY_CHARS_RE = re.compile(r"[ыэъёЫЭЪЁ]")


def _extract_t_keys_from_bot() -> set[str]:
    keys: set[str] = set()
    for py_file in BOT_DIR.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "t" and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        keys.add(first.value)
    return keys


class I18nAndStep11Tests(unittest.TestCase):
    def test_all_keys_referenced_in_code_exist_in_uk_yaml(self) -> None:
        store = LocaleStore(LOCALE_PATH)
        used_keys = _extract_t_keys_from_bot()
        self.assertGreater(len(used_keys), 20)
        missing = sorted(k for k in used_keys if not store.has_key(k))
        self.assertEqual(missing, [], f"Missing keys in locales/uk.yaml: {missing}")

    def test_no_russian_characters_in_uk_locale(self) -> None:
        store = LocaleStore(LOCALE_PATH)
        offenders: list[tuple[str, str]] = []
        for key, value in store.all_values():
            if _RUSSIAN_ONLY_CHARS_RE.search(value):
                offenders.append((key, value))
        self.assertEqual(offenders, [], f"Russian-only chars found in uk.yaml: {offenders}")

    def test_required_tz_keys_present(self) -> None:
        store = LocaleStore(LOCALE_PATH)
        required = [
            "start.welcome",
            "menu.order",
            "menu.ask",
            "menu.price",
            "menu.orders",
            "menu.contact",
            "ask.prompt",
            "ask.received",
            "order.product_from_post",
            "order.btn_yes_this",
            "order.btn_other",
            "order.choose_brand",
            "order.choose_product",
            "order.qty",
            "order.qty_other",
            "order.phone",
            "order.btn_share_phone",
            "order.phone_invalid",
            "order.recipient",
            "order.delivery",
            "order.payment",
            "order.pay_cod",
            "order.pay_invoice",
            "order.comment",
            "order.summary",
            "order.reuse_data",
            "btn.confirm",
            "btn.edit",
            "btn.cancel",
            "btn.back",
            "btn.skip",
            "order.created",
            "order.confirmed",
            "order.shipped",
            "order.delivered",
            "order.cancelled",
            "verify.intro",
            "verify.role_doctor",
            "verify.role_cosmetologist",
            "verify.role_clinic",
            "verify.city",
            "verify.document",
            "verify.pending",
            "verify.approved",
            "verify.rejected",
            "verify.need_more",
            "offhours.reply",
            "orders.empty",
            "error.generic",
            "post.btn_order",
            "post.btn_ask",
            "post.btn_price",
            "post.btn_contact",
            "card.title",
            "card.fields",
            "status.new",
            "status.in_work",
            "status.direct",
            "status.closed",
            "btn.claim",
            "btn.direct",
            "btn.close",
            "btn.ban",
            "order.card",
            "order.ask_ttn",
            "notify.new_ticket",
            "notify.new_order",
            "notify.sla",
            "verify.card",
            "verify.btn_approve",
            "verify.btn_reject",
            "verify.btn_more",
        ]
        missing = [k for k in required if not store.has_key(k)]
        self.assertEqual(missing, [])

    def test_main_menu_keyboard_respects_feature_flags(self) -> None:
        full = build_main_menu_keyboard(orders_enabled=True, verify_enabled=True)
        texts = [btn.text for row in full.keyboard for btn in row]
        self.assertEqual(
            texts,
            [
                t("menu.order"),
                t("menu.ask"),
                t("menu.catalogs"),
                t("menu.protocols"),
                t("menu.price"),
                t("menu.orders"),
            ],
        )

        minimal = build_main_menu_keyboard(orders_enabled=False, verify_enabled=False)
        texts_min = [btn.text for row in minimal.keyboard for btn in row]
        self.assertEqual(texts_min, [t("menu.ask"), t("menu.catalogs"), t("menu.protocols")])

    def test_ticket_card_keyboard_direct_flag(self) -> None:
        ticket = Ticket(
            user_id=42,
            topic_id=10,
            card_message_id=11,
            user_full_name="Олена Коваль",
            user_username="olena_k",
            status="new",
            assigned_admin_id=None,
            assigned_admin_name=None,
            assigned_admin_username=None,
            source_channel_id=None,
            source_post_id=None,
            is_banned=False,
            created_at="2026-12-08T10:00:00+00:00",
            updated_at="2026-12-08T10:00:00+00:00",
        )
        kb_off = build_ticket_card_keyboard(ticket, direct_enabled=False)
        texts_off = [btn.text for row in kb_off.inline_keyboard for btn in row]
        self.assertNotIn(t("btn.direct"), texts_off)

        kb_on = build_ticket_card_keyboard(ticket, direct_enabled=True)
        texts_on = [btn.text for row in kb_on.inline_keyboard for btn in row]
        self.assertIn(t("btn.direct"), texts_on)

        card_html = render_ticket_card(ticket)
        self.assertIn("Олена Коваль", card_html)
        self.assertIn("Намір:", card_html)
        self.assertIn("Бренд:", card_html)


if __name__ == "__main__":
    unittest.main()
