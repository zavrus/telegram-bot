from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

NOVA_POSHTA_API_URL = "https://api.novaposhta.ua/v2.0/json/"

# Nova Poshta StatusCode values indicating the parcel was received by the recipient
DELIVERED_STATUS_CODES = frozenset({"9", "10", "11", "106"})


@dataclass
class NPCity:
    ref: str
    label: str
    delivery_city_ref: str


@dataclass
class NPWarehouse:
    ref: str
    description: str
    number: str


@dataclass
class NPTrackingStatus:
    ttn: str
    status_code: str
    status_text: str

    @property
    def is_delivered(self) -> bool:
        return self.status_code in DELIVERED_STATUS_CODES


class NovaPoshtaClient:
    """Async client for Nova Poshta API v2 (city/warehouse autocomplete + TTN tracking)."""

    def __init__(
        self,
        api_key: str,
        *,
        api_url: str = NOVA_POSHTA_API_URL,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._api_url = api_url
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    async def _call(
        self,
        model_name: str,
        called_method: str,
        method_properties: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if not self._api_key:
            return []

        payload = {
            "apiKey": self._api_key,
            "modelName": model_name,
            "calledMethod": called_method,
            "methodProperties": method_properties,
        }
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session:
                async with session.post(self._api_url, json=payload) as resp:
                    resp.raise_for_status()
                    body = await resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Nova Poshta API error (%s.%s): %s", model_name, called_method, exc)
            return []

        if not isinstance(body, dict) or not body.get("success"):
            errors = body.get("errors") if isinstance(body, dict) else None
            logger.debug("Nova Poshta API unsuccessful (%s.%s): %s", model_name, called_method, errors)
            return []

        data = body.get("data")
        return data if isinstance(data, list) else []

    async def search_cities(self, query: str, *, limit: int = 8) -> list[NPCity]:
        """Search settlements/cities in Nova Poshta directory."""
        clean = query.strip()
        if len(clean) < 2 or not self.is_configured:
            return []

        rows = await self._call(
            "Address",
            "searchSettlements",
            {"CityName": clean, "Limit": str(limit), "Page": "1"},
        )
        results: list[NPCity] = []
        if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("Addresses"), list):
            for item in rows[0]["Addresses"][:limit]:
                delivery_ref = str(item.get("DeliveryCity") or item.get("Ref") or "").strip()
                label = str(item.get("Present") or item.get("MainDescription") or "").strip()
                ref = str(item.get("Ref") or delivery_ref).strip()
                if delivery_ref and label:
                    results.append(NPCity(ref=ref, label=label, delivery_city_ref=delivery_ref))
            if results:
                return results

        # Fallback to Address.getCities
        fallback = await self._call(
            "Address",
            "getCities",
            {"FindByString": clean, "Limit": str(limit), "Page": "1"},
        )
        for item in fallback[:limit]:
            ref = str(item.get("Ref") or "").strip()
            desc = str(item.get("Description") or "").strip()
            area = str(item.get("AreaDescription") or "").strip()
            label = f"{desc} ({area})" if area and area not in desc else desc
            if ref and label:
                results.append(NPCity(ref=ref, label=label, delivery_city_ref=ref))
        return results

    async def search_warehouses(
        self,
        city_ref: str,
        query: str = "",
        *,
        limit: int = 10,
    ) -> list[NPWarehouse]:
        """Search Nova Poshta branches & postomats within a selected city."""
        if not city_ref or not self.is_configured:
            return []

        props: dict[str, Any] = {
            "CityRef": city_ref,
            "Limit": str(limit),
            "Page": "1",
            "Language": "UA",
        }
        clean_q = query.strip()
        if clean_q:
            props["FindByString"] = clean_q

        rows = await self._call("Address", "getWarehouses", props)
        warehouses: list[NPWarehouse] = []
        for item in rows[:limit]:
            ref = str(item.get("Ref") or "").strip()
            desc = str(item.get("Description") or "").strip()
            number = str(item.get("Number") or "").strip()
            if ref and desc:
                warehouses.append(NPWarehouse(ref=ref, description=desc, number=number))
        return warehouses

    async def track_documents(self, ttns: list[str]) -> dict[str, NPTrackingStatus]:
        """
        Query Nova Poshta TrackingDocument.getStatusDocuments in batches of 100.
        Returns mapping {ttn: NPTrackingStatus}.
        """
        if not ttns or not self.is_configured:
            return {}

        statuses: dict[str, NPTrackingStatus] = {}
        unique_ttns = list(dict.fromkeys(t.strip() for t in ttns if t and t.strip()))
        for i in range(0, len(unique_ttns), 100):
            batch = unique_ttns[i : i + 100]
            docs = [{"DocumentNumber": num, "Phone": ""} for num in batch]
            rows = await self._call(
                "TrackingDocument",
                "getStatusDocuments",
                {"Documents": docs},
            )
            for item in rows:
                num = str(item.get("Number") or "").strip()
                code = str(item.get("StatusCode") or "").strip()
                text = str(item.get("Status") or "").strip()
                if num:
                    statuses[num] = NPTrackingStatus(ttn=num, status_code=code, status_text=text)
        return statuses
