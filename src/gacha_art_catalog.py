"""Pure Silver gacha-art rules: aliases, whitelisted image URLs, focus and geometry.

The artwork catalog itself is data: it is fetched at runtime from the public
index (see ``CATALOG_URL``) and cached under the ignored runtime cache folder.
No catalog snapshot or image bytes are bundled with the source tree.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import NamedTuple

SILVER_GAME = "silver"
ART_KINDS = ("avatar", "banner", "portrait")
IMAGE_KINDS = ("avatar", "portrait")

SILVER_ORIGIN = "https://sp.csxylic.com/"
CATALOG_URL = "https://raw.githubusercontent.com/Summer-Neko/NekoGame-Art/main/data/silver.json"
CATALOG_MIRROR_URL = "https://cdn.jsdelivr.net/gh/Summer-Neko/NekoGame-Art@main/data/silver.json"
CATALOG_URLS = (CATALOG_URL, CATALOG_MIRROR_URL)

CATALOG_SCHEMA_VERSION = 3
MIN_CATALOG_RETENTION_RATIO = 0.7

# Conventional Silver framing: (x%, y%, logical height in px).
SILVER_FALLBACK_FOCUS = {
    "portrait": (50, 21, 900),
    "avatar": (50, 58, 180),
    "weapon": (50, 50, 170),
}

_NAME_PUNCTUATION = re.compile(r"[\s·・•「」“”'’\"\-]")
_CHARACTER_ID = re.compile(r"^[0-9]{4,6}$")
_WEAPON_ID = re.compile(r"^w_[0-9]{8}$")
_WEAPON_KEY = re.compile(r"^[0-9]{8}$")

# Keep in sync with the upstream eligibility pattern. Matching is case-insensitive
# and covers character, weapon and motive type labels in both Chinese scripts and English.
_ART_TYPE = re.compile(
    r"角色|代理人|邦布|bangboo|共鸣者|共鳴者|character|resonator|agent|"
    r"动机|動機|音擎|光锥|光錐|武器|weapon|light cone|w-engine|motive",
    re.IGNORECASE,
)


class CatalogError(ValueError):
    """Raised when an index document or cache file cannot be trusted."""


@dataclass(frozen=True)
class Catalog:
    """Normalised artwork index. ``updated_at`` is a local monotonic wall-clock second."""

    items: Mapping[str, str] = field(default_factory=dict)
    weapons: Mapping[str, str] = field(default_factory=dict)
    labels: Mapping[str, str] = field(default_factory=dict)
    focus: Mapping[str, tuple] = field(default_factory=dict)
    pack: Mapping | None = None
    updated_at: float = 0.0


class PortraitPlacement(NamedTuple):
    """Geometry for a focus-framed portrait, in logical frame pixels."""

    w: float
    h: float
    dx: float
    dy: float


def normalize_alias(name) -> str:
    """Normalise a display name for tolerant alias matching (never raises)."""
    if not isinstance(name, str):
        return ""
    folded = unicodedata.normalize("NFKC", name).lower()
    return _NAME_PUNCTUATION.sub("", folded)


def find_character(items: Mapping[str, str], name) -> str | None:
    """Resolve one display name against an alias map.

    An exact key wins. Otherwise all aliases with the same normalised form are
    inspected; the id is returned only when they agree on exactly one value.
    """
    if not isinstance(items, Mapping) or not isinstance(name, str):
        return None
    if name in items:
        value = items[name]
        return value if isinstance(value, str) and value else None
    key = normalize_alias(name)
    if not key:
        return None
    match = None
    for alias, value in items.items():
        if not isinstance(alias, str) or not isinstance(value, str) or not value:
            continue
        if normalize_alias(alias) != key:
            continue
        if match is not None and match != value:
            return None
        match = value
    return match


def resolve_id(catalog, game: str, name) -> str | None:
    """Resolve a display name to a Silver character id or ``w_<weapon id>``."""
    if game != SILVER_GAME or not isinstance(name, str):
        return None
    if len(name) > 80:
        return None
    trimmed = name.strip()
    if not trimmed:
        return None
    if isinstance(catalog, Catalog):
        items, weapons = catalog.items, catalog.weapons
    elif isinstance(catalog, Mapping):
        items, weapons = catalog.get("items") or {}, catalog.get("weapons") or {}
    else:
        return None
    character = find_character(items, trimmed)
    if character:
        return character
    weapon = find_character(weapons, trimmed)
    return f"w_{weapon}" if weapon else None


def image_url(game: str, item_id, kind: str) -> str | None:
    """Build one of the four whitelisted Silver artwork URLs from identifiers only."""
    if game != SILVER_GAME or not isinstance(item_id, str) or not isinstance(kind, str):
        return None
    if kind not in IMAGE_KINDS:
        return None
    if _CHARACTER_ID.match(item_id):
        if kind == "avatar":
            return f"{SILVER_ORIGIN}icons/Character/CharacterHead/icon_character_head_{item_id}.webp"
        return f"{SILVER_ORIGIN}icons/Character/TransparentIllustration/T_TransparentIllustration_{item_id}.webp"
    if _WEAPON_ID.match(item_id):
        key = item_id[2:]
        if kind == "avatar":
            return f"{SILVER_ORIGIN}icons/Character/CharacterWeapon/T_Icon_CharacterWeapon_{key}.webp"
        return f"{SILVER_ORIGIN}icons/Character/Bg/T_Icon_CharacterWeapon_BG_{key}.webp"
    return None


def resource_name(game: str, item_id, kind: str) -> str | None:
    """Return the cache file name for an artwork resource, or ``None`` if invalid."""
    if image_url(game, item_id, kind) is None:
        return None
    suffix = "-v3" if kind == "portrait" else ""
    return f"{game}-{item_id}-{kind}{suffix}.webp"


_SILVER_URL_RE = re.compile(
    r"^https://sp\.csxylic\.com/icons/Character/(?:"
    r"CharacterHead/icon_character_head_(?P<head>[0-9]{4,6})\.webp"
    r"|TransparentIllustration/T_TransparentIllustration_(?P<splash>[0-9]{4,6})\.webp"
    r"|CharacterWeapon/T_Icon_CharacterWeapon_(?P<weapon>[0-9]{8})\.webp"
    r"|Bg/T_Icon_CharacterWeapon_BG_(?P<weapon_bg>[0-9]{8})\.webp"
    r")$"
)


def _classify_silver_url(url) -> tuple[str, str] | None:
    """Return (item_id, kind) for a whitelisted Silver artwork URL, else None."""
    if not isinstance(url, str):
        return None
    match = _SILVER_URL_RE.match(url)
    if match is None:
        return None
    groups = match.groupdict()
    if groups["head"]:
        return groups["head"], "avatar"
    if groups["splash"]:
        return groups["splash"], "portrait"
    if groups["weapon"]:
        return "w_" + groups["weapon"], "avatar"
    if groups["weapon_bg"]:
        return "w_" + groups["weapon_bg"], "portrait"
    return None


def resource_name_for_url(url: str | None) -> str | None:
    """Map a whitelisted artwork URL back to its cache file name."""
    found = _classify_silver_url(url)
    if found is None:
        return None
    item_id, kind = found
    suffix = "-v3" if kind == "portrait" else ""
    return f"silver-{item_id}-{kind}{suffix}.webp"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_focus(value) -> bool:
    """Whether ``value`` is a framing triple: x/y in [0, 100], h in [100, 900]."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return False
    if not all(_is_number(part) for part in value):
        return False
    x, y, height = value
    return 0 <= x <= 100 and 0 <= y <= 100 and 100 <= height <= 900


def framing(configured, portrait: bool = False, weapon_fallback: bool = False) -> tuple:
    """Validate configured framing or return the default for the slot.

    Portraits default to ``(50, 21, 900)``; weapon/motive banners may request
    the weapon default ``(50, 50, 170)``; other banners default to the avatar
    framing ``(50, 58, 180)``.
    """
    if valid_focus(configured):
        return tuple(configured)
    if portrait:
        return SILVER_FALLBACK_FOCUS["portrait"]
    if weapon_fallback:
        return SILVER_FALLBACK_FOCUS["weapon"]
    return SILVER_FALLBACK_FOCUS["avatar"]


def merge_focus(previous, incoming) -> dict:
    """Merge focus maps with the upstream portrait-key precedence rule."""
    if not incoming:
        return dict(previous or {})
    result = dict(incoming)
    if any(isinstance(key, str) and key.startswith("p_") for key in incoming):
        return result
    if isinstance(previous, Mapping):
        for key, value in previous.items():
            if isinstance(key, str) and key.startswith("p_"):
                result[key] = value
    return result


def portrait_placement(frame_w, frame_h, img_w, img_h, focus) -> PortraitPlacement:
    """Compute the scaled portrait size and offset inside a frame.

    The image is scaled to ``focus[2]`` logical pixels high and the point
    ``(focus[0]%, focus[1]%)`` of the image is placed at the frame centre.
    """
    if not valid_focus(focus):
        return PortraitPlacement(0.0, 0.0, 0.0, 0.0)
    if not all(_is_number(part) and part > 0 for part in (frame_w, frame_h, img_w, img_h)):
        return PortraitPlacement(0.0, 0.0, 0.0, 0.0)
    x, y, height = (float(part) for part in focus)
    width = float(img_w) * height / float(img_h)
    dx = float(frame_w) / 2.0 - x / 100.0 * width
    dy = float(frame_h) / 2.0 - y / 100.0 * height
    return PortraitPlacement(width, height, dx, dy)


def eligible_draw(draw) -> bool:
    """Whether a draw row may show character artwork on a Silver page."""
    if not isinstance(draw, Mapping):
        return False
    record = draw.get("record")
    if not isinstance(record, Mapping):
        return False
    name = record.get("name")
    if not isinstance(name, str) or not name:
        return False
    rank = draw.get("rank")
    if not isinstance(rank, bool) and rank == 5:
        return True
    item_type = record.get("item_type")
    if not item_type:
        item_type = record.get("resource_type")
    if not isinstance(item_type, str):
        return False
    return bool(_ART_TYPE.search(item_type))


def select_month_banner(featured=None, first_drop=None, second_drop=None):
    """Pick the draw whose banner illustrates a month (featured five-star first).

    This mirrors choosing the first present candidate and then applying the
    art eligibility guard; a lower-priority candidate never replaces it.
    """
    for draw in (featured, first_drop, second_drop):
        if draw:
            return draw if eligible_draw(draw) else None
    return None


def month_banner_draw(group) -> object | None:
    """Convenience wrapper around :func:`select_month_banner` for month groups."""
    if not isinstance(group, Mapping):
        return None
    featured = group.get("featured")
    first_drop = group.get("firstDrop") or group.get("first_drop")
    second_drop = group.get("secondDrop") or group.get("second_drop")
    return select_month_banner(featured, first_drop, second_drop)


def valid_image_bytes(data, url) -> bool:
    """Check the image signature for a whitelisted artwork URL."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or not isinstance(url, str):
        return False
    payload = bytes(data)
    if url.endswith(".png"):
        return len(payload) >= 8 and payload[:8] == b"\x89PNG\r\n\x1a\n"
    return len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP"


def _clean_focus_map(raw) -> dict[str, tuple]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise CatalogError("focus is not a mapping")
    result = {}
    for key, value in raw.items():
        if isinstance(key, str) and valid_focus(value):
            result[key] = tuple(value)
    return result


def _payload_from_mapping(data) -> Catalog:
    if not isinstance(data, Mapping):
        raise CatalogError("catalog is not an object")
    raw_items = data.get("items")
    if not isinstance(raw_items, Mapping) or not raw_items:
        raise CatalogError("catalog has no items")
    items = {}
    for alias, item_id in raw_items.items():
        if not isinstance(alias, str) or not isinstance(item_id, str) or not _CHARACTER_ID.match(item_id):
            raise CatalogError("catalog contains an invalid character id")
        items[alias] = item_id
    raw_weapons = data.get("weapons")
    if raw_weapons is None:
        raw_weapons = {}
    if not isinstance(raw_weapons, Mapping):
        raise CatalogError("catalog weapons are not a mapping")
    weapons = {}
    for alias, weapon_id in raw_weapons.items():
        if not isinstance(alias, str) or not isinstance(weapon_id, str) or not _WEAPON_KEY.match(weapon_id):
            raise CatalogError("catalog contains an invalid weapon id")
        weapons[alias] = weapon_id
    raw_labels = data.get("labels")
    if raw_labels is None:
        raw_labels = {}
    if not isinstance(raw_labels, Mapping):
        raise CatalogError("catalog labels are not a mapping")
    labels = {
        key: value
        for key, value in raw_labels.items()
        if isinstance(key, str) and isinstance(value, str)
    }
    focus = _clean_focus_map(data.get("focus"))
    raw_pack = data.get("pack")
    pack = raw_pack if isinstance(raw_pack, Mapping) else None
    return Catalog(items=items, weapons=weapons, labels=labels, focus=focus, pack=pack, updated_at=0.0)


def parse_catalog_payload(raw) -> Catalog:
    """Parse and validate a fetched index payload (schema 3 style document)."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        payload = bytes(raw)
        if len(payload) > 512 * 1024:
            raise CatalogError("catalog response is too large")
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CatalogError("catalog is not UTF-8") from exc
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise CatalogError("catalog is not valid JSON") from exc
    elif isinstance(raw, Mapping):
        data = raw
    else:
        raise CatalogError("catalog payload has an unsupported type")
    return _payload_from_mapping(data)


def parse_stored_catalog(raw: bytes) -> Catalog:
    """Parse the local runtime cache format written by :func:`catalog_to_bytes`."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise CatalogError("stored catalog has an unsupported type")
    payload = bytes(raw)
    if len(payload) > 4 * 512 * 1024:
        raise CatalogError("stored catalog is too large")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise CatalogError("stored catalog is not valid JSON") from exc
    if not isinstance(data, Mapping) or data.get("schema") != CATALOG_SCHEMA_VERSION:
        raise CatalogError("stored catalog has an unsupported schema")
    updated_at = data.get("updated_at")
    if not _is_number(updated_at) or updated_at < 0:
        raise CatalogError("stored catalog has an invalid timestamp")
    catalog = _payload_from_mapping(data)
    return Catalog(
        items=catalog.items,
        weapons=catalog.weapons,
        labels=catalog.labels,
        focus=catalog.focus,
        pack=catalog.pack,
        updated_at=float(updated_at),
    )


def catalog_to_bytes(catalog: Catalog) -> bytes:
    """Serialise a catalog into the local runtime cache format."""
    document = {
        "schema": CATALOG_SCHEMA_VERSION,
        "updated_at": float(catalog.updated_at),
        "items": dict(catalog.items),
        "weapons": dict(catalog.weapons),
        "labels": dict(catalog.labels),
        "focus": {key: list(value) for key, value in catalog.focus.items()},
        "pack": dict(catalog.pack) if isinstance(catalog.pack, Mapping) else None,
    }
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def merge_catalogs(previous: Catalog, incoming: Catalog, now: float) -> Catalog:
    """Merge a fetched index over the previous one, rejecting drastic shrinkage."""
    if not isinstance(previous, Catalog) or not isinstance(incoming, Catalog):
        raise CatalogError("catalog merge expects Catalog values")
    if not incoming.items:
        raise CatalogError("catalog has no items")
    old_count = len(previous.items)
    if old_count and len(incoming.items) < old_count * MIN_CATALOG_RETENTION_RATIO:
        raise CatalogError("catalog shrank too much")
    return Catalog(
        items={**previous.items, **incoming.items},
        weapons={**previous.weapons, **incoming.weapons},
        labels={**previous.labels, **incoming.labels},
        focus=merge_focus(previous.focus, incoming.focus),
        pack=incoming.pack if incoming.pack is not None else previous.pack,
        updated_at=float(now),
    )


def coerce_catalog(value, *, updated_at: float | None = None) -> Catalog | None:
    """Accept a Catalog or a catalog-shaped mapping (used for injected seeds)."""
    if value is None:
        return None
    if isinstance(value, Catalog):
        if updated_at is None:
            return value
        return Catalog(
            items=value.items,
            weapons=value.weapons,
            labels=value.labels,
            focus=value.focus,
            pack=value.pack,
            updated_at=float(updated_at),
        )
    if isinstance(value, Mapping):
        payload = _payload_from_mapping(value)
        stamp = updated_at
        if stamp is None:
            candidate = value.get("updated_at", value.get("time", 0))
            stamp = float(candidate) if _is_number(candidate) and candidate >= 0 else 0.0
        return Catalog(
            items=payload.items,
            weapons=payload.weapons,
            labels=payload.labels,
            focus=payload.focus,
            pack=payload.pack,
            updated_at=float(stamp),
        )
    raise CatalogError("seed catalog must be a Catalog or a mapping")
