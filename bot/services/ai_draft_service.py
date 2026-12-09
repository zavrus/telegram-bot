from __future__ import annotations

import logging
from typing import Any

import aiohttp

from bot.catalog import Catalog
from bot.config import Settings
from bot.database import Ticket

logger = logging.getLogger(__name__)


class AIDraftService:
    """
    Generates Ukrainian reply drafts for admins by querying the CreoFriendBot knowledge base
    (or any OpenAI-compatible chat completions endpoint).
    NEVER auto-sends to clients — drafts are shown only to admins for review & editing.
    """

    def __init__(
        self,
        settings: Settings,
        catalog: Catalog,
        *,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.settings = settings
        self.catalog = catalog
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    @property
    def is_enabled(self) -> bool:
        return self.settings.ai_draft_enabled

    def _build_system_prompt(self, *, is_verified: bool, brand: str | None) -> str:
        is_eu = self.settings.region == "eu"
        products_info = ""
        target_brands = [brand] if (brand and self.catalog.list_products(brand)) else self.catalog.list_brands()
        lines: list[str] = []
        for b in target_brands:
            for p in self.catalog.list_products(b):
                if is_verified and p.price:
                    lines.append(f"- {p.name} ({b}): {p.price}")
                else:
                    lines.append(f"- {p.name} ({b})")
        if lines:
            header = "\nCatalog:\n" if is_eu else "\nКаталог:\n"
            products_info = header + "\n".join(lines[:20])

        if is_eu:
            price_rule = (
                "Client is VERIFIED — you may share wholesale prices from the catalog."
                if is_verified
                else "Client is NOT VERIFIED — strictly DO NOT share prices; invite them to complete quick verification (/price)."
            )
            return (
                "You are an assistant for a Korus Pro Europe B2B manager (medical aesthetics, EU). "
                "Write a concise, polite reply draft in English. "
                "Do not translate brand or product names. "
                f"{price_rule}{products_info}"
            )

        price_rule = (
            "Клієнт ВЕРИФІКОВАНИЙ — можна називати ціни з каталогу."
            if is_verified
            else "Клієнт НЕ ВЕРИФІКОВАНИЙ — суворо заборонено називати ціни; запропонуйте пройти швидку верифікацію (/price)."
        )
        return (
            "Ти — помічник менеджера B2B-компанії Korus Pro (медична естетика, Україна). "
            "Склади стислу, ввічливу чернетку відповіді клієнту українською мовою. "
            "Назви брендів і препаратів не перекладай. "
            f"{price_rule}{products_info}"
        )

    async def _post_json(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any] | None:
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                    return data if isinstance(data, dict) else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI draft request failed (%s): %s", url, exc)
            return None

    @staticmethod
    def _extract_reply_text(data: dict[str, Any]) -> str | None:
        # OpenAI-compatible format
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                return msg["content"].strip() or None

        # CreoFriendBot / custom KB JSON format
        for key in ("draft", "answer", "reply", "text", "response"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None

    def _local_fallback_draft(
        self,
        *,
        question: str,
        brand: str | None,
        is_verified: bool,
    ) -> str:
        """Offline/fallback draft using catalog data when external KB URL is unset."""
        q_lower = question.lower()
        if self.settings.region == "eu":
            brand_hint = f" for {brand}" if brand else ""
            if any(word in q_lower for word in ("price", "cost", "how much", "wholesale")):
                if is_verified and brand and self.catalog.list_products(brand):
                    items = "\n".join(
                        f"• {p.name} — {p.price}"
                        for p in self.catalog.list_products(brand)
                        if p.price
                    )
                    return f"Hello! Current {brand} wholesale prices:\n{items}\n\nWhich items and quantities would you like to order?"
                if not is_verified:
                    return (
                        "Hello! Wholesale specialist prices unlock immediately after quick verification "
                        "(tap «📋 Specialist Prices» or send /price). We will share the full price list right after."
                    )
            if any(word in q_lower for word in ("ship", "deliver", "courier", "dhl", "dpd", "track")):
                return (
                    "Hello! We ship across the EU via courier (DHL / DPD / GLS) within 1 business day "
                    "after order confirmation and share the tracking number upon dispatch."
                )
            return (
                f"Hello! Thank you for reaching out{brand_hint}. "
                "Please let us know which products and quantities you are interested in, "
                "and we will prepare full details and assist with your order."
            )

        brand_hint = f" лінійки {brand}" if brand else ""
        if any(word in q_lower for word in ("цін", "прайс", "скільки", "кошту")):
            if is_verified and brand and self.catalog.list_products(brand):
                items = "\n".join(
                    f"• {p.name} — {p.price}"
                    for p in self.catalog.list_products(brand)
                    if p.price
                )
                return f"Вітаємо! Актуальні ціни {brand}:\n{items}\n\nПідкажіть, яку позицію та кількість оформити?"
            if not is_verified:
                return (
                    "Вітаємо! Ціни для фахівців відкриваються одразу після швидкої верифікації "
                    "(кнопка «📋 Ціни для фахівців» або /price). Після перевірки надішлемо повний прайс."
                )
        if any(word in q_lower for word in ("достав", "нов", "пошт", "ттн", "відправ")):
            return (
                "Вітаємо! Відправляємо Новою Поштою по всій Україні в день підтвердження "
                "(якщо підтверджено до 16:00). Після відправки одразу надішлемо номер ТТН."
            )
        return (
            f"Вітаємо! Дякуємо за звернення щодо продукції{brand_hint}. "
            "Підкажіть, будь ласка, які саме позиції та кількість вас цікавлять — "
            "підготуємо детальну інформацію та допоможемо з оформленням."
        )

    async def generate_draft(
        self,
        *,
        question: str,
        ticket: Ticket,
        is_verified: bool,
    ) -> str | None:
        clean_q = question.strip()
        if not clean_q:
            return None

        url = self.settings.ai_draft_api_url
        if not url:
            return self._local_fallback_draft(
                question=clean_q,
                brand=ticket.brand,
                is_verified=is_verified,
            )

        headers = {"Content-Type": "application/json"}
        if self.settings.ai_draft_api_key:
            headers["Authorization"] = f"Bearer {self.settings.ai_draft_api_key}"

        if url.rstrip("/").endswith("/chat/completions"):
            payload: dict[str, Any] = {
                "model": self.settings.ai_draft_model,
                "messages": [
                    {
                        "role": "system",
                        "content": self._build_system_prompt(
                            is_verified=is_verified, brand=ticket.brand
                        ),
                    },
                    {"role": "user", "content": clean_q},
                ],
                "temperature": 0.4,
            }
        else:
            # CreoFriendBot KB endpoint payload
            payload = {
                "question": clean_q,
                "brand": ticket.brand,
                "intent": ticket.intent,
                "verified": is_verified,
                "language": "en" if self.settings.region == "eu" else "uk",
            }

        response = await self._post_json(url, payload, headers)
        if response is None:
            return None
        return self._extract_reply_text(response)
