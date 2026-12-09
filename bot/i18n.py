from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_LOCALE_PATH = Path(__file__).resolve().parent.parent / "locales" / "uk.yaml"


class LocaleStore:
    """Loads dot-separated Ukrainian UI strings from locales/uk.yaml."""

    def __init__(self, path: Path | str = DEFAULT_LOCALE_PATH) -> None:
        self._path = Path(path)
        self._flat: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        with self._path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        flat: dict[str, str] = {}
        self._flatten(raw, prefix="", out=flat)
        self._flat = flat

    @classmethod
    def _flatten(cls, node: Any, prefix: str, out: dict[str, str]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                full_key = f"{prefix}.{key}" if prefix else str(key)
                cls._flatten(value, full_key, out)
        elif node is not None:
            out[prefix] = str(node)

    def has_key(self, key: str) -> bool:
        return key in self._flat

    def all_keys(self) -> set[str]:
        return set(self._flat.keys())

    def all_values(self) -> list[tuple[str, str]]:
        return list(self._flat.items())

    def get(self, key: str, **kwargs: Any) -> str:
        if key not in self._flat:
            raise KeyError(f"Missing localization key in {self._path}: {key!r}")
        template = self._flat[key]
        if kwargs:
            return template.format(**kwargs)
        return template


_default_store: LocaleStore | None = None


def init_locale_store(path: Path | str = DEFAULT_LOCALE_PATH) -> LocaleStore:
    """Initialize and set the active process-wide locale store (e.g. locales/uk.yaml or locales/en.yaml)."""
    global _default_store
    _default_store = LocaleStore(path)
    return _default_store


def get_locale_store(path: Path | str | None = None) -> LocaleStore:
    global _default_store
    if path is not None:
        return LocaleStore(path)
    if _default_store is None:
        _default_store = LocaleStore(DEFAULT_LOCALE_PATH)
    return _default_store


def t(key: str, **kwargs: Any) -> str:
    """Translate a dot-separated key from the active locale file with optional format args."""
    return get_locale_store().get(key, **kwargs)
