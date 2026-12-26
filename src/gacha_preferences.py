"""Local, non-secret display preferences for the gacha analysis page.

Preferences are deliberately separate from :mod:`src.gacha_store`: hiding a
pool or opting into artwork downloads never edits, deletes or exports gacha
records.  The format is a tiny JSON object so it is easy to inspect/back up.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable


def default_preferences_path() -> Path:
    """Return the ignored per-user preferences file used by the page."""

    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "ok-spa" / "gacha_preferences.json"
    return Path.home() / ".config" / "ok-spa" / "gacha_preferences.json"


class GachaPreferences:
    """Small failure-isolated preferences store (never raises on bad values)."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else default_preferences_path()
        self._hidden: list[str] = []
        # Fetching character artwork online is on by default; an explicit
        # opt-out saved by the user is honoured in _load().
        self._art_network = True
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, RecursionError):
            return
        if not isinstance(raw, dict):
            return
        hidden = raw.get("hidden_pools", [])
        if isinstance(hidden, list):
            self._hidden = [item.strip() for item in hidden if isinstance(item, str) and item.strip()][:256]
        # Older preference files predate the artwork option, so a missing key
        # keeps the default (enabled).  Only an explicit false turns it off.
        value = raw.get("art_network", True)
        self._art_network = value if isinstance(value, bool) else True
        self._reduced_motion = raw.get("reduced_motion") is True

    def _save(self) -> None:
        payload = {"version": 1, "hidden_pools": list(self._hidden), "art_network": self._art_network,
                   "reduced_motion": bool(self._reduced_motion)}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(self.path.name + ".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError:
            # A read-only profile must not break the gacha page; changes remain
            # effective for this session and are simply not persisted.
            pass

    # -- hidden cards ------------------------------------------------------
    @property
    def hidden_pools(self) -> tuple[str, ...]:
        return tuple(self._hidden)

    @staticmethod
    def _key(name: str, pool_id: str | None = None) -> str:
        return str(name or "") or str(pool_id or "")

    def is_hidden(self, name: str, pool_id: str | None = None) -> bool:
        return self._key(name, pool_id) in self._hidden

    def set_hidden(self, name: str, hidden: bool, pool_id: str | None = None) -> None:
        key = self._key(name, pool_id)
        if not key:
            return
        if hidden and key not in self._hidden:
            self._hidden.append(key)
        elif not hidden and key in self._hidden:
            self._hidden.remove(key)
        self._save()

    def hidden_names(self) -> list[str]:
        return list(self._hidden)

    def hide_known_unknown(self, hidden: Iterable[str]) -> None:
        """Replace the hidden set (used by the checklist dialog)."""

        self._hidden = [item.strip() for item in hidden if isinstance(item, str) and item.strip()][:256]
        self._save()

    # -- artwork network opt-in -------------------------------------------
    @property
    def art_network(self) -> bool:
        return self._art_network

    def set_art_network(self, enabled: bool) -> None:
        self._art_network = bool(enabled)
        self._save()

    # -- reduced motion ----------------------------------------------------
    def reduced_motion(self) -> bool:
        """Honour an explicit environment override, then the saved preference."""

        env = os.environ.get("OK_SPA_REDUCED_MOTION", "").strip().lower()
        if env in {"1", "true", "yes", "on"}:
            return True
        if env in {"0", "false", "no", "off"}:
            return False
        return self._reduced_motion

    _reduced_motion = False

    def set_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = bool(enabled)
        self._save()


__all__ = ["GachaPreferences", "default_preferences_path"]
