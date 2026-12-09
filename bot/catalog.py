from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from bot.utils import extract_hashtags

DEFAULT_BRANDS_PATH = Path(__file__).resolve().parent.parent / "config" / "brands.yaml"
DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent / "config" / "catalog.yaml"


class BrandRegistry:
    """Maps post hashtags (e.g. #vector) and source tags (e.g. site_korus) to brand names."""

    def __init__(self, path: Path | str = DEFAULT_BRANDS_PATH) -> None:
        self._path = Path(path)
        self._hashtag_map: dict[str, str] = {}
        self._slug_map: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        if not self._path.exists():
            self._hashtag_map = {}
            self._slug_map = {}
            return
        with self._path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        entries = raw.get("brands", raw) if isinstance(raw, dict) else {}
        hmap: dict[str, str] = {}
        smap: dict[str, str] = {}
        for tag, brand in entries.items():
            clean_tag = str(tag).strip().lower()
            if not clean_tag.startswith("#"):
                clean_tag = f"#{clean_tag}"
            brand_name = str(brand).strip()
            if brand_name:
                hmap[clean_tag] = brand_name
                smap[clean_tag.lstrip("#")] = brand_name
        self._hashtag_map = hmap
        self._slug_map = smap

    @property
    def brands(self) -> list[str]:
        seen: list[str] = []
        for brand in self._hashtag_map.values():
            if brand not in seen:
                seen.append(brand)
        return seen

    def detect_brand(self, text: str | None) -> str | None:
        """Return first matched brand name from hashtags in text, or None."""
        if not text:
            return None
        tags = extract_hashtags(text)
        # Preserve configured priority order when multiple tags exist
        for tag, brand in self._hashtag_map.items():
            if tag in tags:
                return brand
        return None

    def detect_brand_from_source(self, source: str | None) -> str | None:
        """Infer brand from deep-link source like 'site_korus' -> 'Korus'."""
        if not source:
            return None
        lowered = source.strip().lower()
        for slug, brand in self._slug_map.items():
            if lowered == slug or lowered.endswith(f"_{slug}"):
                return brand
        return None


@dataclass
class CatalogProduct:
    code: str
    brand: str
    name: str
    price: str | None = None
    price_uah: int | None = None
    price_eur: float | None = None
    cycle_days: int | None = None

    def format_total(self, qty: int) -> str | None:
        if self.price_eur is not None:
            total = self.price_eur * qty
            if float(total).is_integer():
                return f"€{int(total):,}".replace(",", " ")
            return f"€{total:,.2f}".replace(",", " ")
        if self.price_uah is not None:
            return f"{self.price_uah * qty:,} грн".replace(",", " ")
        return None


class Catalog:
    """Loads product catalog from config/catalog.yaml grouped by brand."""

    def __init__(self, path: Path | str = DEFAULT_CATALOG_PATH) -> None:
        self._path = Path(path)
        self._by_brand: dict[str, list[CatalogProduct]] = {}
        self._by_code: dict[str, CatalogProduct] = {}
        self.reload()

    def reload(self) -> None:
        self._by_brand = {}
        self._by_code = {}
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        brands_node = raw.get("brands", raw) if isinstance(raw, dict) else {}
        if not isinstance(brands_node, dict):
            return
        for brand_name, items in brands_node.items():
            if not isinstance(items, list):
                continue
            products: list[CatalogProduct] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = str(item.get("code", "")).strip()
                name = str(item.get("name", "")).strip()
                if not code or not name:
                    continue
                price_uah_raw = item.get("price_uah")
                price_uah = int(price_uah_raw) if price_uah_raw is not None else None
                price_eur_raw = item.get("price_eur")
                price_eur = float(price_eur_raw) if price_eur_raw is not None else None
                if item.get("price") is not None:
                    price_str: str | None = str(item.get("price")).strip()
                elif price_eur is not None:
                    price_str = f"€{int(price_eur)}" if price_eur.is_integer() else f"€{price_eur:.2f}"
                elif price_uah is not None:
                    price_str = f"{price_uah} грн"
                else:
                    price_str = None
                cycle_raw = item.get("cycle_days")
                cycle_days = int(cycle_raw) if cycle_raw is not None else None
                prod = CatalogProduct(
                    code=code,
                    brand=str(brand_name).strip(),
                    name=name,
                    price=price_str,
                    price_uah=price_uah,
                    price_eur=price_eur,
                    cycle_days=cycle_days,
                )
                products.append(prod)
                self._by_code[code] = prod
            if products:
                self._by_brand[str(brand_name).strip()] = products

    def list_brands(self) -> list[str]:
        return list(self._by_brand.keys())

    def list_products(self, brand: str) -> list[CatalogProduct]:
        return list(self._by_brand.get(brand, []))

    def all_products(self) -> list[CatalogProduct]:
        return list(self._by_code.values())

    def get_product(self, code: str) -> CatalogProduct | None:
        return self._by_code.get(code)

    def match_product_in_text(
        self, text: str | None, brand: str | None = None
    ) -> CatalogProduct | None:
        """Try to match a known product name mentioned inside a channel post text."""
        if not text:
            return None
        haystack = text.lower()
        candidates = self.list_products(brand) if brand else self.all_products()
        # Longest name first to match 'Vector PN Premium' before 'Vector PN'
        for prod in sorted(candidates, key=lambda p: len(p.name), reverse=True):
            if prod.name.lower() in haystack:
                return prod
        return None

    def get_cycle_days(self, product_name: str, brand: str | None = None) -> int | None:
        """Return repeat-order cycle in days for a catalog product, if configured."""
        prod = self.match_product_in_text(product_name, brand=brand)
        if prod is None and brand is not None:
            prod = self.match_product_in_text(product_name, brand=None)
        return prod.cycle_days if prod else None
