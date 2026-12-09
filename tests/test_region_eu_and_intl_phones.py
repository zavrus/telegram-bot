from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey

from bot.catalog import Catalog
from bot.config import Settings, load_settings
from bot.database import Database, Order
from bot.fsm_storage import SQLiteFSMStorage
from bot.handlers.catalog_docs import resolve_catalog_preset
from bot.handlers.order import OrderStates, cb_foreign_phone_confirm, msg_enter_phone
from bot.i18n import DEFAULT_LOCALE_PATH, LocaleStore, init_locale_store, t
from bot.services.order_service import format_order_summary, render_order_card
from bot.utils import (
    build_tracking_url,
    detect_post_button_mode,
    normalize_phone,
    normalize_ttn,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UK_LOCALE = PROJECT_ROOT / "locales" / "uk.yaml"
EN_LOCALE = PROJECT_ROOT / "locales" / "en.yaml"
EU_CATALOG = PROJECT_ROOT / "config" / "catalog_eu.yaml"
EU_TEMPLATES = PROJECT_ROOT / "templates_en.yaml"

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)(?::[^}]*)?\}")


def _make_settings(db_path: Path, *, region: str = "ua") -> Settings:
    return Settings(
        bot_token="123:test",
        admin_group_id=-100999888,
        channel_ids=frozenset({-100100}),
        reserve_channel_id=None,
        topic_new_id=101,
        topic_orders_id=202,
        topic_verify_id=None,
        topic_system_id=404,
        work_hours="09:00-19:00",
        work_days="1-5",
        timezone="Europe/Berlin" if region == "eu" else "Europe/Kyiv",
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
        locale_path=EN_LOCALE if region == "eu" else UK_LOCALE,
        brands_path=PROJECT_ROOT / "config" / "brands.yaml",
        catalog_path=EU_CATALOG if region == "eu" else PROJECT_ROOT / "config" / "catalog.yaml",
        log_level="INFO",
        region=region,
        currency="EUR" if region == "eu" else "UAH",
    )


class RegionEUAndInternationalPhoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        init_locale_store(DEFAULT_LOCALE_PATH)
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "region.db"
        self.db = Database(self.db_path)
        await self.db.connect()

    async def asyncTearDown(self) -> None:
        init_locale_store(DEFAULT_LOCALE_PATH)
        await self.db.close()
        self._tmp.cleanup()

    def test_en_and_uk_locales_have_exact_key_and_placeholder_parity(self) -> None:
        uk = LocaleStore(UK_LOCALE)
        en = LocaleStore(EN_LOCALE)

        missing_in_en = sorted(uk.all_keys() - en.all_keys())
        extra_in_en = sorted(en.all_keys() - uk.all_keys())
        self.assertEqual(missing_in_en, [], f"Missing keys in locales/en.yaml: {missing_in_en}")
        self.assertEqual(extra_in_en, [], f"Extra keys in locales/en.yaml: {extra_in_en}")

        placeholder_mismatches: list[tuple[str, set[str], set[str]]] = []
        for key in sorted(uk.all_keys()):
            uk_ph = set(_PLACEHOLDER_RE.findall(uk.get(key)))
            en_ph = set(_PLACEHOLDER_RE.findall(en.get(key)))
            if uk_ph != en_ph:
                placeholder_mismatches.append((key, uk_ph, en_ph))
        self.assertEqual(
            placeholder_mismatches,
            [],
            f"Placeholder mismatches between uk.yaml and en.yaml: {placeholder_mismatches}",
        )

    def test_region_config_defaults_to_ua_and_switches_cleanly_to_eu(self) -> None:
        base_env = {
            "BOT_TOKEN": "123:abc",
            "ADMIN_GROUP_ID": "-100123456",
            "CHANNEL_IDS": "-100999",
        }
        with patch.dict(os.environ, base_env, clear=True):
            ua = load_settings(env_path=Path(self._tmp.name) / "nonexistent.env")
            self.assertEqual(ua.region, "ua")
            self.assertEqual(ua.currency, "UAH")
            self.assertEqual(ua.timezone, "Europe/Kyiv")
            self.assertEqual(ua.locale_path.name, "uk.yaml")
            self.assertEqual(ua.catalog_path.name, "catalog.yaml")
            self.assertEqual(ua.templates_path.name, "templates_uk.yaml")

        eu_env = {**base_env, "REGION": "eu"}
        with patch.dict(os.environ, eu_env, clear=True):
            eu = load_settings(env_path=Path(self._tmp.name) / "nonexistent.env")
            self.assertEqual(eu.region, "eu")
            self.assertEqual(eu.currency, "EUR")
            self.assertEqual(eu.timezone, "Europe/Berlin")
            self.assertEqual(eu.locale_path.name, "en.yaml")
            self.assertEqual(eu.catalog_path.name, "catalog_eu.yaml")
            self.assertEqual(eu.templates_path.name, "templates_en.yaml")

    def test_international_phone_parsing_and_country_mismatch(self) -> None:
        # UA bot accepts Ukrainian numbers without mismatch
        p_ua = normalize_phone("067 123-45-67", default_region="ua")
        self.assertIsNotNone(p_ua)
        assert p_ua is not None
        self.assertEqual(p_ua.phone, "+380671234567")
        self.assertEqual(p_ua.country_code, "UA")
        self.assertFalse(p_ua.country_mismatch)

        # UA bot ALSO accepts foreign numbers, flagging country_mismatch=True
        p_pl = normalize_phone("+48 501 234 567", default_region="ua")
        self.assertIsNotNone(p_pl)
        assert p_pl is not None
        self.assertEqual(p_pl.phone, "+48501234567")
        self.assertEqual(p_pl.country_code, "PL")
        self.assertEqual(p_pl.country_flag, "🇵🇱")
        self.assertTrue(p_pl.country_mismatch)

        p_de = normalize_phone("0049 170 1234567", default_region="ua")
        self.assertIsNotNone(p_de)
        assert p_de is not None
        self.assertEqual(p_de.phone, "+491701234567")
        self.assertEqual(p_de.country_code, "DE")
        self.assertTrue(p_de.country_mismatch)

        # Telegram Contact sharing sometimes omits leading '+'
        p_contact = normalize_phone("447700900123", default_region="ua", from_contact=True)
        self.assertIsNotNone(p_contact)
        assert p_contact is not None
        self.assertEqual(p_contact.phone, "+447700900123")
        self.assertEqual(p_contact.country_code, "GB")
        self.assertTrue(p_contact.country_mismatch)

        # EU bot accepts any international number without mismatch
        p_eu_pl = normalize_phone("+48501234567", default_region="eu")
        self.assertIsNotNone(p_eu_pl)
        assert p_eu_pl is not None
        self.assertFalse(p_eu_pl.country_mismatch)

        # Invalid numbers still rejected
        self.assertIsNone(normalize_phone("12345", default_region="ua"))
        self.assertIsNone(normalize_phone("not-a-phone", default_region="eu"))

    async def test_ua_order_wizard_asks_extra_confirmation_for_foreign_phone(self) -> None:
        settings = _make_settings(self.db_path, region="ua")
        storage = SQLiteFSMStorage(self.db, ttl_hours=24)
        key = StorageKey(bot_id=1, chat_id=700, user_id=700)
        state = FSMContext(storage=storage, key=key)
        await state.set_state(OrderStates.enter_phone)

        msg = SimpleNamespace(
            contact=None,
            text="+48 501 234 567",
            answer=AsyncMock(),
        )
        await msg_enter_phone(msg, state, settings)  # type: ignore[arg-type]

        # Must pause in confirm_foreign_phone and show country mismatch warning
        self.assertEqual(await state.get_state(), OrderStates.confirm_foreign_phone.state)
        data = await state.get_data()
        self.assertEqual(data["pending_phone"], "+48501234567")
        self.assertIn("PL", data["pending_phone_country"])
        confirm_prompt = msg.answer.await_args_list[-1].args[0]
        self.assertIn("+48501234567", confirm_prompt)
        self.assertIn("🇵🇱 PL", confirm_prompt)

        # Confirming moves forward to enter_recipient and saves normalized foreign phone
        cb_msg = SimpleNamespace(
            edit_reply_markup=AsyncMock(),
            answer=AsyncMock(),
        )
        cb = SimpleNamespace(
            answer=AsyncMock(),
            message=cb_msg,
        )
        await cb_foreign_phone_confirm(cb, state)  # type: ignore[arg-type]
        self.assertEqual(await state.get_state(), OrderStates.enter_recipient.state)
        data_after = await state.get_data()
        self.assertEqual(data_after["phone"], "+48501234567")
        self.assertTrue(data_after["foreign_phone"])

    def test_order_card_flags_foreign_phone_in_ua_mode_only(self) -> None:
        order_pl = Order(
            id="K-0001",
            user_id=700,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=2,
            recipient="Anna Nowak",
            phone="+48501234567",
            delivery="Київ, НП №12",
            payment="invoice",
            comment=None,
            status="new",
            ttn=None,
            card_msg_ids={},
            created_at="2026-12-09T10:00:00+00:00",
            updated_at="2026-12-09T10:00:00+00:00",
        )
        card_ua = render_order_card(order_pl, region="ua")
        self.assertIn("іноземний номер", card_ua)
        self.assertIn("🇵🇱 PL", card_ua)

        card_eu = render_order_card(order_pl, region="eu")
        self.assertNotIn("іноземний номер", card_eu)

        order_ua = Order(
            id="K-0002",
            user_id=701,
            post_id=None,
            brand="Vector",
            product="Vector PN Premium",
            qty=1,
            recipient="Олена Коваль",
            phone="+380671234567",
            delivery="Київ, НП №5",
            payment="cod",
            comment=None,
            status="new",
            ttn=None,
            card_msg_ids={},
            created_at="2026-12-09T10:00:00+00:00",
            updated_at="2026-12-09T10:00:00+00:00",
        )
        self.assertNotIn("іноземний номер", render_order_card(order_ua, region="ua"))

    def test_eu_catalog_eur_pricing_tracking_and_english_locale(self) -> None:
        init_locale_store(EN_LOCALE)
        eu_catalog = Catalog(EU_CATALOG)
        prod = eu_catalog.get_product("vector_pn_premium")
        self.assertIsNotNone(prod)
        assert prod is not None
        self.assertEqual(prod.price, "€75")

        draft = {
            "product_code": "vector_pn_premium",
            "product_name": "Vector PN Premium",
            "qty": 2,
            "recipient": "Dr. Anna Nowak",
            "phone": "+48501234567",
            "delivery": "Warsaw, 00-001, Marszałkowska 1, Poland",
            "payment": "invoice",
        }
        verified_summary = format_order_summary(draft, is_verified=True, catalog=eu_catalog)
        self.assertIn("€150", verified_summary)
        self.assertIn("SEPA", verified_summary)

        unverified_summary = format_order_summary(draft, is_verified=False, catalog=eu_catalog)
        self.assertNotIn("€150", unverified_summary)
        self.assertIn("verification", unverified_summary.lower())

        # English catalog preset titles
        self.assertEqual(resolve_catalog_preset("vector_threads"), ("Vector", "Vector — Threads"))
        self.assertEqual(resolve_catalog_preset("all"), ("General", "Korus Pro General Catalog"))

        # English hashtag #training works like #info
        self.assertEqual(detect_post_button_mode("Masterclass #training"), "contact")

        # Tracking URLs for UA vs EU vs direct courier link
        self.assertIn("novaposhta.ua", build_tracking_url("20450123456789", region="ua"))
        self.assertIn("17track.net", build_tracking_url("JJD000390007912345", region="eu"))
        self.assertEqual(
            build_tracking_url("https://dhl.com/track/12345", region="eu"),
            "https://dhl.com/track/12345",
        )
        self.assertEqual(
            normalize_ttn("https://dhl.com/track/12345"),
            "https://dhl.com/track/12345",
        )
        self.assertTrue(EU_TEMPLATES.exists())
        self.assertIn("Korus Pro Europe", t("start.welcome"))


if __name__ == "__main__":
    unittest.main()
