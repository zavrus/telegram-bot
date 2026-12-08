from __future__ import annotations

from pathlib import Path

import yaml

DEFAULT_TEMPLATES_PATH = Path(__file__).resolve().parent.parent / "templates_uk.yaml"


class TemplateRegistry:
    """Loads admin quick-reply templates from templates_uk.yaml with automatic mtime hot-reload."""

    def __init__(self, path: Path | str = DEFAULT_TEMPLATES_PATH) -> None:
        self._path = Path(path)
        self._mtime: float | None = None
        self._templates: dict[str, str] = {}
        self.reload()

    def _maybe_reload(self) -> None:
        if not self._path.exists():
            self._templates = {}
            self._mtime = None
            return
        try:
            current_mtime = self._path.stat().st_mtime
        except OSError:
            return
        if self._mtime is None or current_mtime != self._mtime:
            self.reload()

    def reload(self) -> None:
        if not self._path.exists():
            self._templates = {}
            self._mtime = None
            return
        self._mtime = self._path.stat().st_mtime
        with self._path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        node = raw.get("templates", raw) if isinstance(raw, dict) else {}
        if not isinstance(node, dict):
            self._templates = {}
            return
        self._templates = {
            str(k).strip().lower(): str(v).strip()
            for k, v in node.items()
            if str(k).strip() and v is not None and str(v).strip()
        }

    def get(self, code: str) -> str | None:
        self._maybe_reload()
        return self._templates.get(code.strip().lower())

    def list_all(self) -> list[tuple[str, str]]:
        self._maybe_reload()
        return sorted(self._templates.items(), key=lambda kv: kv[0])
