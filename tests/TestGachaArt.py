"""Offline tests for Silver gacha artwork rules, HTTP whitelist and runtime store.

Every test injects a fake fetcher/opener; nothing here touches the network.
The small alias maps used below are synthetic test vectors, not a catalog snapshot.
"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import src.gacha_art as art

CHAR_ID = "1501"
WEAPON_ID = "w_12345678"
WEAPON_KEY = "12345678"
SILVER = art.SILVER_GAME

AVATAR_URL = f"https://sp.csxylic.com/icons/Character/CharacterHead/icon_character_head_{CHAR_ID}.webp"
PORTRAIT_URL = (
    f"https://sp.csxylic.com/icons/Character/TransparentIllustration/T_TransparentIllustration_{CHAR_ID}.webp"
)
WEAPON_AVATAR_URL = (
    f"https://sp.csxylic.com/icons/Character/CharacterWeapon/T_Icon_CharacterWeapon_{WEAPON_KEY}.webp"
)
WEAPON_PORTRAIT_URL = (
    f"https://sp.csxylic.com/icons/Character/Bg/T_Icon_CharacterWeapon_BG_{WEAPON_KEY}.webp"
)


def webp_bytes(tag: bytes = b"") -> bytes:
    return b"RIFF" + (0).to_bytes(4, "little") + b"WEBP" + b"VP8 " + (0).to_bytes(4, "little") + tag


def catalog_document(items=None, weapons=None, focus=None, labels=None, pack=None) -> dict:
    doc = {"items": dict(items) if items is not None else {"灰姑娘": CHAR_ID}}
    if weapons is not None:
        doc["weapons"] = dict(weapons)
    if focus is not None:
        doc["focus"] = dict(focus)
    if labels is not None:
        doc["labels"] = dict(labels)
    if pack is not None:
        doc["pack"] = pack
    return doc


def catalog_bytes(**kwargs) -> bytes:
    return json.dumps(catalog_document(**kwargs), ensure_ascii=False).encode("utf-8")


_DEFAULT_FOCUS = {
    "p_1501": [50, 30, 280],
    "1501": [10, 70, 200],
    "p_w_12345678": [40, 40, 150],
    "w_12345678": [20, 60, 120],
}


def make_seed(*, time_value: float = 1000.0, focus=None, items=None) -> dict:
    return {
        "schema": 3,
        "time": time_value,
        "items": dict(items if items is not None else {"灰姑娘": "1501", "Cinderella": "1501", "厄什栗·灰姑娘": "1501", "阿莉西亚": "1598"}),
        "weapons": {"星辉": WEAPON_KEY},
        "focus": dict(_DEFAULT_FOCUS if focus is None else focus),
    }


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeFetcher:
    """Thread-safe injected fetcher recording (url, limit, timeout) calls."""

    def __init__(self, handler=None):
        self.handler = handler
        self.calls = []
        self._lock = threading.Lock()

    def __call__(self, url, limit=art.INDEX_LIMIT_BYTES, timeout=art.INDEX_TIMEOUT_SECONDS):
        with self._lock:
            self.calls.append((url, limit, timeout))
        if self.handler is None:
            raise art.ArtError("no network in tests")
        return self.handler(url, limit, timeout)

    def urls(self):
        with self._lock:
            return [item[0] for item in self.calls]


class FakeResponse:
    def __init__(self, status=200, headers=None, body=b"", *, read_error=None, getcode_only=False):
        self._code = status
        self.status = None if getcode_only else status
        self.headers = dict(headers or {})
        self._body = bytes(body)
        self._pos = 0
        self.closed = False
        self._read_error = read_error

    def getcode(self):
        return self._code

    def read(self, n=-1):
        if self._read_error is not None:
            raise self._read_error
        if n is None or n < 0:
            n = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request.get_method(), request.full_url, timeout))
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class CatalogRuleTests(unittest.TestCase):
    def test_normalize_alias_nfkc_case_whitespace_and_punctuation(self):
        norm = art.normalize_alias
        self.assertEqual(norm("  Ｃｉｎｄｅｒｅｌｌａ "), "cinderella")
        self.assertEqual(norm("厄什栗・灰姑娘"), "厄什栗灰姑娘")
        self.assertEqual(norm("厄什栗·灰姑娘"), norm("厄什栗・灰姑娘"))
        self.assertEqual(norm("「灰姑娘」"), "灰姑娘")
        self.assertEqual(norm("A-B C"), "abc")
        self.assertEqual(norm("  "), "")
        self.assertEqual(norm(None), "")
        self.assertEqual(norm(123), "")

    def test_find_character_exact_match_then_unique_normalized_match(self):
        items = {"灰姑娘": "1501", "Cinderella": "1501", "厄什栗·灰姑娘": "1501", "灰 姑 娘": "1502"}
        self.assertEqual(art.find_character(items, "灰姑娘"), "1501")
        self.assertEqual(art.find_character(items, "cinderella"), "1501")
        self.assertEqual(art.find_character(items, "Ｃｉｎｄｅｒｅｌｌａ"), "1501")
        self.assertEqual(art.find_character(items, "厄什栗・灰姑娘"), "1501")
        # Two different ids collapse onto one normalized alias -> refuse to guess.
        self.assertIsNone(art.find_character(items, "「灰姑娘」"))
        self.assertIsNone(art.find_character(items, "灰姑娘 "))
        self.assertIsNone(art.find_character(items, "unknown"))
        self.assertIsNone(art.find_character(items, None))
        self.assertIsNone(art.find_character({"灰姑娘": ""}, "灰姑娘"))
        self.assertIsNone(art.find_character(None, "灰姑娘"))

    def test_resolve_id_trims_checks_game_length_and_weapons(self):
        seed = make_seed()
        self.assertEqual(art.resolve_id(seed, SILVER, " 灰姑娘 "), "1501")
        self.assertEqual(art.resolve_id(seed, SILVER, "星辉"), WEAPON_ID)
        self.assertEqual(art.resolve_id(art.coerce_catalog(seed), SILVER, "星辉"), WEAPON_ID)
        self.assertIsNone(art.resolve_id(seed, "star", "灰姑娘"))
        for bad in (None, 123, "", "   "):
            self.assertIsNone(art.resolve_id(seed, SILVER, bad))
        long_items = {"a" * 80: "1501"}
        self.assertEqual(art.resolve_id({"items": long_items}, SILVER, "a" * 80), "1501")
        self.assertIsNone(art.resolve_id({"items": long_items}, SILVER, "a" * 80 + " "))
        self.assertIsNone(art.resolve_id({"items": long_items}, SILVER, "a" * 81))

    def test_image_url_whitelists_only_four_silver_shapes(self):
        self.assertEqual(art.image_url(SILVER, CHAR_ID, "avatar"), AVATAR_URL)
        self.assertEqual(art.image_url(SILVER, CHAR_ID, "portrait"), PORTRAIT_URL)
        self.assertEqual(art.image_url(SILVER, WEAPON_ID, "avatar"), WEAPON_AVATAR_URL)
        self.assertEqual(art.image_url(SILVER, WEAPON_ID, "portrait"), WEAPON_PORTRAIT_URL)
        self.assertTrue(all(url.startswith("https://sp.csxylic.com/icons/Character/") for url in (AVATAR_URL, PORTRAIT_URL, WEAPON_AVATAR_URL, WEAPON_PORTRAIT_URL)))
        for item_id in ("12345", "123456"):
            self.assertIn(item_id, art.image_url(SILVER, item_id, "avatar"))
        for bad in ("123", "1234567", "abc", "1234/../x", "w_123", "w_1234567", "w_123456789", "w12345678", "", None, 1501):
            with self.subTest(item_id=bad):
                self.assertIsNone(art.image_url(SILVER, bad, "avatar"))
                self.assertIsNone(art.image_url(SILVER, bad, "portrait"))
        self.assertIsNone(art.image_url("star", CHAR_ID, "avatar"))
        for kind in ("banner", "head", "", None):
            self.assertIsNone(art.image_url(SILVER, CHAR_ID, kind))

    def test_resource_names_and_url_round_trip(self):
        cases = {
            AVATAR_URL: ("silver-1501-avatar.webp", "avatar"),
            PORTRAIT_URL: ("silver-1501-portrait-v3.webp", "portrait"),
            WEAPON_AVATAR_URL: ("silver-w_12345678-avatar.webp", "avatar"),
            WEAPON_PORTRAIT_URL: ("silver-w_12345678-portrait-v3.webp", "portrait"),
        }
        for url, (name, kind) in cases.items():
            with self.subTest(url=url):
                self.assertEqual(art.resource_name(SILVER, CHAR_ID if "1501" in name else WEAPON_ID, kind), name)
                self.assertEqual(art.resource_name_for_url(url), name)
        self.assertIsNone(art.resource_name(SILVER, "bad", "avatar"))
        self.assertIsNone(art.resource_name(SILVER, CHAR_ID, "banner"))
        bad_urls = [
            AVATAR_URL.replace("https://", "http://"),
            AVATAR_URL.replace("sp.csxylic.com", "sp.csxylic.com.evil.example"),
            AVATAR_URL + "?x=1",
            AVATAR_URL + "#frag",
            AVATAR_URL.replace(".webp", ".png"),
            AVATAR_URL.replace("1501", "150"),
            WEAPON_AVATAR_URL.replace("12345678", "1234"),
            "https://sp.csxylic.com/../icons/Character/CharacterHead/icon_character_head_1501.webp",
            "https://sp.csxylic.com/icons/Character/Other/icon_character_head_1501.webp",
            "https://evil.example/icons/Character/CharacterHead/icon_character_head_1501.webp",
            "", None, 5,
        ]
        for url in bad_urls:
            with self.subTest(url=str(url)):
                self.assertIsNone(art.resource_name_for_url(url))

    def test_valid_focus_and_framing_fallbacks(self):
        self.assertTrue(art.valid_focus((50, 30, 280)))
        self.assertTrue(art.valid_focus([0, 100, 100]))
        self.assertTrue(art.valid_focus((100, 0, 900)))
        self.assertTrue(art.valid_focus((50.5, 30.5, 280.5)))
        for bad in (
            (0, 0, 99), (0, 0, 901), (-0.1, 0, 200), (100.1, 0, 200), (50, 101, 200), (50, -1, 200),
            (True, 50, 200), (float("nan"), 50, 200), (float("inf"), 50, 200), ("50", 50, 200),
            (50, 50), (50, 50, 200, 1), None, {"x": 50}, "50,50,200",
        ):
            with self.subTest(value=bad):
                self.assertFalse(art.valid_focus(bad))
        self.assertEqual(art.framing((50, 30, 280)), (50, 30, 280))
        self.assertEqual(art.framing([25, 75, 400], True), (25, 75, 400))
        self.assertEqual(art.framing((50, 50, 170)), (50, 50, 170))
        self.assertEqual(art.framing(None), (50, 58, 180))
        self.assertEqual(art.framing(None, True), (50, 21, 900))
        self.assertEqual(art.framing((1, 2, 3), True), (50, 21, 900))
        self.assertEqual(art.framing(None, weapon_fallback=True), (50, 50, 170))
        self.assertEqual(art.framing("bad", weapon_fallback=True), (50, 50, 170))
        self.assertEqual(art.framing((1, 2, 3), True, weapon_fallback=True), (50, 21, 900))
        self.assertEqual(art.framing((40, 40, 150), weapon_fallback=True), (40, 40, 150))

    def test_merge_focus_precedence(self):
        previous = {"p_1501": (50, 30, 280), "1501": (10, 70, 200)}
        merged = art.merge_focus(previous, {"1502": (60, 20, 400)})
        self.assertEqual(merged, {"1502": (60, 20, 400), "p_1501": (50, 30, 280)})
        self.assertNotIn("1501", merged)
        with_portrait_key = {"p_1502": (61, 21, 401), "1502": (60, 20, 400)}
        self.assertEqual(art.merge_focus(previous, with_portrait_key), with_portrait_key)
        self.assertEqual(art.merge_focus(previous, {}), previous)
        self.assertIsNot(art.merge_focus(previous, {}), previous)
        self.assertEqual(art.merge_focus(None, {"a": (1, 2, 300)}), {"a": (1, 2, 300)})

    def test_portrait_placement_geometry_and_invalid_inputs(self):
        placement = art.portrait_placement(300, 400, 1000, 2000, (50, 30, 250))
        self.assertIsInstance(placement, art.PortraitPlacement)
        self.assertAlmostEqual(placement.w, 125.0)
        self.assertAlmostEqual(placement.h, 250.0)
        self.assertAlmostEqual(placement.dx, 87.5)
        self.assertAlmostEqual(placement.dy, 125.0)
        self.assertEqual(placement.w, placement[0])
        for args in (
            (0, 400, 1000, 2000, (50, 30, 250)),
            (300, 0, 1000, 2000, (50, 30, 250)),
            (300, 400, 0, 2000, (50, 30, 250)),
            (300, 400, 1000, -1, (50, 30, 250)),
            (300, 400, 1000, 2000, (50, 30, 10)),
            (300, 400, 1000, 2000, None),
            (True, 400, 1000, 2000, (50, 30, 250)),
        ):
            with self.subTest(args=args):
                self.assertEqual(art.portrait_placement(*args), (0.0, 0.0, 0.0, 0.0))

    def test_eligible_draw_rules(self):
        labels = [
            "角色", "代理人", "邦布", "Bangboo", "共鸣者", "共鳴者", "character", "Resonator", "agent",
            "动机", "動機", "音擎", "光锥", "光錐", "武器", "weapon", "Light Cone", "W-Engine", "Motive",
        ]
        for label in labels:
            with self.subTest(label=label):
                self.assertTrue(art.eligible_draw({"rank": 4, "record": {"name": "x", "item_type": label}}))
        self.assertTrue(art.eligible_draw({"rank": 5, "record": {"name": "x"}}))
        self.assertTrue(art.eligible_draw({"rank": 3, "record": {"name": "x", "resource_type": "角色"}}))
        self.assertFalse(art.eligible_draw({"rank": 4, "record": {"name": "x", "item_type": "圣遗物"}}))
        # item_type wins over resource_type exactly like a||b selection.
        self.assertFalse(art.eligible_draw({"rank": 4, "record": {"name": "x", "item_type": "其他", "resource_type": "角色"}}))
        self.assertFalse(art.eligible_draw({"rank": 4, "record": {"name": "", "item_type": "角色"}}))
        self.assertFalse(art.eligible_draw({"rank": 5, "record": {"item_type": "角色"}}))
        self.assertFalse(art.eligible_draw({"rank": 5}))
        self.assertFalse(art.eligible_draw(None))
        self.assertFalse(art.eligible_draw({"rank": 5, "record": {"name": 123}}))

    def test_month_banner_prefers_featured_then_first_then_second_drop(self):
        featured = {"id": "f", "rank": 4, "record": {"name": "F", "item_type": "武器"}}
        first = {"id": "a", "rank": 5, "record": {"name": "A"}}
        second = {"id": "b", "rank": 4, "record": {"name": "B", "item_type": "角色"}}
        ineligible = {"id": "x", "rank": 4, "record": {"name": "X", "item_type": "其他"}}
        self.assertIs(art.select_month_banner(featured, first, second), featured)
        self.assertIs(art.select_month_banner(None, first, second), first)
        self.assertIs(art.select_month_banner(None, None, second), second)
        self.assertIsNone(art.select_month_banner(None, None, None))
        # The chosen candidate is guarded; ineligible higher-priority candidates do not fall through.
        self.assertIsNone(art.select_month_banner(ineligible, first, second))
        self.assertEqual(art.month_banner_draw({"featured": featured, "firstDrop": first}), featured)
        self.assertIs(art.month_banner_draw({"firstDrop": first, "secondDrop": second}), first)
        self.assertIs(art.month_banner_draw({"first_drop": first}), first)
        self.assertIs(art.month_banner_draw({"second_drop": second}), second)
        self.assertIsNone(art.month_banner_draw({"featured": ineligible, "firstDrop": first}))
        self.assertIsNone(art.month_banner_draw(None))

    def test_valid_image_bytes_checks_signatures(self):
        good = webp_bytes(b"abcd")
        self.assertTrue(art.valid_image_bytes(good, AVATAR_URL))
        self.assertTrue(art.valid_image_bytes(bytearray(good), AVATAR_URL))
        self.assertTrue(art.valid_image_bytes(memoryview(good), AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(good[:11], AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(b"RIFF\x00\x00\x00\x00WEBX00000000", AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(b"RIFX\x00\x00\x00\x00WEBP00000000", AVATAR_URL))
        png = b"\x89PNG\r\n\x1a\n" + b"body"
        self.assertTrue(art.valid_image_bytes(png, "https://example.invalid/a.png"))
        self.assertFalse(art.valid_image_bytes(png, AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(good, "https://example.invalid/a.png"))
        self.assertFalse(art.valid_image_bytes(b"", AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(None, AVATAR_URL))
        self.assertFalse(art.valid_image_bytes(good, None))


class CatalogPayloadTests(unittest.TestCase):
    def test_parse_catalog_payload_normalises_fields(self):
        raw = json.dumps(
            {
                "schema": 99,
                "time": 5,
                "extra": {"x": 1},
                "items": {"灰姑娘": CHAR_ID, "Cinderella": CHAR_ID},
                "weapons": {"星辉": WEAPON_KEY},
                "labels": {"灰姑娘": "Cinderella", "bad": 5},
                "focus": {
                    "p_1501": [50, 30, 280], "1501": [10, 70, 200],
                    "bad": [1, 2], "x": [50, 30, "5"], "y": [500, 30, 280],
                },
                "pack": {"url": "https://example.invalid/pack.zip", "size": 10},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        cat = art.parse_catalog_payload(raw)
        self.assertEqual(dict(cat.items), {"灰姑娘": CHAR_ID, "Cinderella": CHAR_ID})
        self.assertEqual(dict(cat.weapons), {"星辉": WEAPON_KEY})
        self.assertEqual(dict(cat.labels), {"灰姑娘": "Cinderella"})
        self.assertEqual(dict(cat.focus), {"p_1501": (50, 30, 280), "1501": (10, 70, 200)})
        self.assertEqual(cat.pack, {"url": "https://example.invalid/pack.zip", "size": 10})
        self.assertEqual(cat.updated_at, 0.0)
        # Mapping input is accepted too.
        self.assertEqual(dict(art.parse_catalog_payload({"items": {"灰姑娘": CHAR_ID}}).items), {"灰姑娘": CHAR_ID})
        self.assertIsNone(art.parse_catalog_payload(catalog_document(pack="bad")).pack)

    def test_parse_catalog_payload_rejects_invalid_shapes(self):
        bad_payloads = [
            b"[]", b"not json", b"\xff\xfe", None, 5, "text",
            {"items": {}}, {"items": []}, {"items": {"灰姑娘": 1501}},
            {"items": {"灰姑娘": "abc"}}, {"items": {"灰姑娘": "123"}}, {"items": {"灰姑娘": "1234567"}},
            {"items": {"灰姑娘": CHAR_ID}, "weapons": []},
            {"items": {"灰姑娘": CHAR_ID}, "weapons": {"星辉": "1234"}},
            {"items": {"灰姑娘": CHAR_ID}, "weapons": {"星辉": 12345678}},
            {"items": {"灰姑娘": CHAR_ID}, "labels": []},
            {"items": {"灰姑娘": CHAR_ID}, "focus": []},
        ]
        for raw in bad_payloads:
            with self.subTest(raw=str(raw)[:40]):
                with self.assertRaises(art.CatalogError):
                    art.parse_catalog_payload(raw)
        oversized = b"{" + b" " * (512 * 1024 + 1) + b"}"
        with self.assertRaises(art.CatalogError):
            art.parse_catalog_payload(oversized)

    def test_stored_catalog_round_trip_and_validation(self):
        cat = art.coerce_catalog(make_seed(), updated_at=1234.5)
        raw = art.catalog_to_bytes(cat)
        self.assertIsInstance(raw, bytes)
        again = art.parse_stored_catalog(raw)
        self.assertEqual(again.updated_at, 1234.5)
        self.assertEqual(dict(again.items), dict(cat.items))
        self.assertEqual(dict(again.weapons), dict(cat.weapons))
        self.assertEqual(dict(again.focus), dict(cat.focus))
        stored = json.loads(raw)
        self.assertEqual(stored["schema"], 3)
        self.assertEqual(stored["focus"]["p_1501"], [50, 30, 280])
        for mutate in (
            lambda d: d.update(schema=2),
            lambda d: d.update(schema=True),
            lambda d: d.update(updated_at=-1),
            lambda d: d.update(updated_at="x"),
            lambda d: d.update(updated_at=True),
            lambda d: d.pop("updated_at"),
            lambda d: d.update(items={}),
            lambda d: d.update(items={"x": "abc"}),
        ):
            doc = json.loads(raw)
            mutate(doc)
            with self.subTest(doc=str(doc)[:60]):
                with self.assertRaises(art.CatalogError):
                    art.parse_stored_catalog(json.dumps(doc).encode("utf-8"))
        for raw_bad in (b"not json", b"[]", b" " * (4 * 512 * 1024 + 1), None, "text"):
            with self.assertRaises(art.CatalogError):
                art.parse_stored_catalog(raw_bad)

    def test_merge_catalogs_merges_fields_and_focus_precedence(self):
        previous = art.coerce_catalog(
            {
                "items": {"A": "1501", "B": "1502"},
                "weapons": {"W1": "11111111"},
                "labels": {"A": "a"},
                "focus": {"p_1501": [50, 30, 280], "1501": [10, 70, 200]},
                "pack": {"v": 1},
            },
            updated_at=10.0,
        )
        incoming = art.coerce_catalog(
            {
                "items": {"B": "1503", "C": "1504"},
                "weapons": {"W2": "22222222"},
                "labels": {"B": "b"},
                "focus": {"p_1503": [60, 20, 400]},
            }
        )
        merged = art.merge_catalogs(previous, incoming, 99.0)
        self.assertEqual(dict(merged.items), {"A": "1501", "B": "1503", "C": "1504"})
        self.assertEqual(dict(merged.weapons), {"W1": "11111111", "W2": "22222222"})
        self.assertEqual(dict(merged.labels), {"A": "a", "B": "b"})
        self.assertEqual(dict(merged.focus), {"p_1503": (60, 20, 400)})
        self.assertEqual(merged.pack, {"v": 1})
        self.assertEqual(merged.updated_at, 99.0)
        # Previous portrait keys survive when the incoming focus has no p_ key.
        incoming2 = art.coerce_catalog({"items": {"B": "1503", "C": "1504"}, "focus": {"1503": [60, 20, 400]}})
        merged2 = art.merge_catalogs(previous, incoming2, 5.0)
        self.assertEqual(dict(merged2.focus), {"1503": (60, 20, 400), "p_1501": (50, 30, 280)})
        self.assertEqual(merged2.pack, {"v": 1})
        self.assertEqual(merged2.updated_at, 5.0)

    def test_merge_catalogs_rejects_empty_or_drastically_shrunk_snapshots(self):
        previous = art.coerce_catalog({"items": {f"n{i}": f"{1500 + i}" for i in range(10)}})
        six = art.coerce_catalog({"items": {f"n{i}": f"{1500 + i}" for i in range(6)}})
        seven = art.coerce_catalog({"items": {f"n{i}": f"{1500 + i}" for i in range(7)}})
        with self.assertRaises(art.CatalogError):
            art.merge_catalogs(previous, six, 1.0)
        merged = art.merge_catalogs(previous, seven, 1.0)
        self.assertEqual(len(merged.items), 10)
        self.assertEqual(merged.updated_at, 1.0)
        with self.assertRaises(art.CatalogError):
            art.merge_catalogs(previous, art.Catalog(), 1.0)
        with self.assertRaises(art.CatalogError):
            art.merge_catalogs(art.Catalog(), art.Catalog(), 1.0)
        with self.assertRaises(art.CatalogError):
            art.merge_catalogs(previous, {"items": {"A": "1501"}}, 1.0)
        fresh = art.merge_catalogs(art.Catalog(), art.coerce_catalog({"items": {"A": "1501"}}), 2.0)
        self.assertEqual(dict(fresh.items), {"A": "1501"})
        self.assertEqual(fresh.updated_at, 2.0)

    def test_coerce_catalog_accepts_catalog_or_mapping(self):
        cat = art.Catalog(items={"A": "1501"})
        self.assertIs(art.coerce_catalog(cat), cat)
        self.assertEqual(art.coerce_catalog(cat, updated_at=7).updated_at, 7.0)
        from_mapping = art.coerce_catalog({"items": {"A": "1501"}, "time": 12.5})
        self.assertEqual(from_mapping.updated_at, 12.5)
        self.assertEqual(art.coerce_catalog({"items": {"A": "1501"}}).updated_at, 0.0)
        self.assertEqual(art.coerce_catalog({"items": {"A": "1501"}, "time": -5}).updated_at, 0.0)
        self.assertIsNone(art.coerce_catalog(None))
        for bad in ([], "x", {"items": {}}, {"items": {"A": "bad"}}):
            with self.assertRaises(art.CatalogError):
                art.coerce_catalog(bad)


class HttpFetcherTests(unittest.TestCase):
    def test_rejects_non_whitelisted_urls_without_any_request(self):
        opener = FakeOpener([])
        fetcher = art.ArtHttpFetcher(opener)
        bad_urls = [
            "http://sp.csxylic.com/icons/Character/CharacterHead/icon_character_head_1501.webp",
            "https://evil.example/icons/Character/CharacterHead/icon_character_head_1501.webp",
            AVATAR_URL + "?x=1",
            AVATAR_URL + "#x",
            AVATAR_URL.replace(".webp", ".png"),
            "https://sp.csxylic.com/icons/Character/Other/icon_character_head_1501.webp",
            "https://sp.csxylic.com/../icons/Character/CharacterHead/icon_character_head_1501.webp",
            art.CATALOG_URL + "?x=1",
            art.CATALOG_MIRROR_URL.replace("https://", "http://"),
            "https://raw.githubusercontent.com/Summer-Neko/NekoGame-Art/main/data/other.json",
            "", None, 123,
        ]
        for url in bad_urls:
            with self.subTest(url=str(url)):
                with self.assertRaises(art.ArtError):
                    fetcher(url, 1024, 1.0)
        self.assertEqual(opener.requests, [])

    def test_fetches_whitelisted_image_and_catalog_with_limits_and_timeouts(self):
        image_response = FakeResponse(200, {"Content-Type": "image/webp"}, webp_bytes(b"img"))
        opener = FakeOpener([image_response])
        fetcher = art.ArtHttpFetcher(opener)
        data = fetcher(AVATAR_URL, 1024, 2.5)
        self.assertEqual(data, webp_bytes(b"img"))
        self.assertTrue(image_response.closed)
        self.assertEqual(opener.requests, [("GET", AVATAR_URL, 2.5)])
        self.assertEqual(opener.requests[0][1], AVATAR_URL)
        # Catalog: lower-case header key, charset parameter, and getcode() fallback.
        body = b'{"items":{}}'
        catalog_response = FakeResponse(200, {"content-type": "Application/JSON; charset=utf-8"}, body, getcode_only=True)
        opener2 = FakeOpener([catalog_response])
        fetcher2 = art.ArtHttpFetcher(opener2)
        self.assertEqual(fetcher2(art.CATALOG_URL, 2048, 4.5), body)
        self.assertTrue(catalog_response.closed)
        self.assertEqual(opener2.requests, [("GET", art.CATALOG_URL, 4.5)])

    def test_catalog_redirects_allowed_only_to_https_allowlisted_hosts(self):
        target = "https://cdn.jsdelivr.net/gh/Summer-Neko/NekoGame-Art@main/data/silver.json"
        r1 = FakeResponse(302, {"Location": target})
        r2 = FakeResponse(200, {"Content-Type": "application/json"}, b'{"items":{}}')
        opener = FakeOpener([r1, r2])
        fetcher = art.ArtHttpFetcher(opener)
        self.assertEqual(fetcher(art.CATALOG_URL, 100, 1.0), b'{"items":{}}')
        self.assertTrue(r1.closed and r2.closed)
        self.assertEqual([item[1] for item in opener.requests], [art.CATALOG_URL, target])
        self.assertEqual([item[2] for item in opener.requests], [1.0, 1.0])
        # Release-asset style hosts on the allowlist are accepted as redirect targets.
        for allowed in (
            "https://raw.githubusercontent.com/Other/Repo/main/data/silver.json",
            "https://github.com/Other/Repo/releases/download/v1/silver.json",
            "https://objects.githubusercontent.com/x",
            "https://release-assets.githubusercontent.com/y",
        ):
            r = FakeResponse(301, {"Location": allowed})
            ok = FakeResponse(200, {"Content-Type": "application/json"}, b"{}")
            o = FakeOpener([r, ok])
            self.assertEqual(art.ArtHttpFetcher(o)(art.CATALOG_URL, 100, 1.0), b"{}")
            self.assertEqual(o.requests[-1][1], allowed)
        for location in (
            "https://evil.example/silver.json",
            "http://raw.githubusercontent.com/Other/Repo/main/data/silver.json",
            "https://raw.githubusercontent.com:8443/Other/Repo/main/data/silver.json",
            "https://user@raw.githubusercontent.com/Other/Repo/main/data/silver.json",
            "https://raw.githubusercontent.com.evil.example/x",
            "file:///etc/passwd",
            "//evil.example/x",
        ):
            with self.subTest(location=location):
                r = FakeResponse(302, {"Location": location})
                o = FakeOpener([r])
                with self.assertRaises(art.ArtError):
                    art.ArtHttpFetcher(o)(art.CATALOG_URL, 100, 1.0)
                self.assertTrue(r.closed)
                self.assertEqual(len(o.requests), 1)
        missing = FakeResponse(302, {}, b"")
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(FakeOpener([missing]))(art.CATALOG_URL, 100, 1.0)
        self.assertTrue(missing.closed)

    def test_redirect_status_raised_as_http_error_is_still_followed_for_catalog_only(self):
        headers = {"Location": art.CATALOG_URL}
        redirect_error = urllib.error.HTTPError(art.CATALOG_URL, 302, "Found", headers, io.BytesIO(b""))
        ok = FakeResponse(200, {"Content-Type": "application/json"}, b"{}")
        opener = FakeOpener([redirect_error, ok])
        self.assertEqual(art.ArtHttpFetcher(opener)(art.CATALOG_URL, 100, 1.0), b"{}")
        self.assertEqual(len(opener.requests), 2)
        image_error = urllib.error.HTTPError(AVATAR_URL, 302, "Found", {"Location": "https://raw.githubusercontent.com/x"}, io.BytesIO(b""))
        o2 = FakeOpener([image_error])
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(o2)(AVATAR_URL, 100, 1.0)
        self.assertEqual(len(o2.requests), 1)

    def test_image_redirects_are_never_followed_and_redirect_count_is_bounded(self):
        r = FakeResponse(302, {"Location": "https://raw.githubusercontent.com/x"})
        o = FakeOpener([r])
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(o)(AVATAR_URL, 100, 1.0)
        self.assertTrue(r.closed)
        self.assertEqual(len(o.requests), 1)
        redirects = [FakeResponse(302, {"Location": art.CATALOG_URL}) for _ in range(4)]
        o2 = FakeOpener(redirects)
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(o2, max_redirects=2)(art.CATALOG_URL, 100, 1.0)
        self.assertEqual(len(o2.requests), 3)
        self.assertTrue(all(item.closed for item in redirects[:3]))
        o3 = FakeOpener([FakeResponse(302, {"Location": art.CATALOG_URL})])
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(o3, max_redirects=0)(art.CATALOG_URL, 100, 1.0)
        self.assertEqual(len(o3.requests), 1)

    def test_rejects_bad_status_type_encoding_and_size(self):
        cases = [
            (FakeResponse(404, {"Content-Type": "image/webp"}, b"x"), AVATAR_URL, 1024),
            (FakeResponse(500, {"Content-Type": "application/json"}, b"{}"), art.CATALOG_URL, 1024),
            (FakeResponse(200, {"Content-Type": "text/html"}, b"<html>"), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "application/json"}, b"{}"), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp"}, webp_bytes()), art.CATALOG_URL, 1024),
            (FakeResponse(200, {}, webp_bytes()), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp", "Content-Encoding": "gzip"}, webp_bytes()), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp", "Content-Length": "9999"}, webp_bytes()), AVATAR_URL, 100),
            (FakeResponse(200, {"Content-Type": "image/webp", "Content-Length": "abc"}, webp_bytes()), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp", "Content-Length": "-1"}, webp_bytes()), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp"}, b"x" * 300), AVATAR_URL, 256),
            (FakeResponse(200, {"Content-Type": "image/webp"}, b""), AVATAR_URL, 1024),
            (FakeResponse(200, {"Content-Type": "image/webp"}, b"", read_error=OSError("boom")), AVATAR_URL, 1024),
        ]
        for response, url, limit in cases:
            with self.subTest(status=response.status, headers=response.headers, limit=limit):
                with self.assertRaises(art.ArtError):
                    art.ArtHttpFetcher(FakeOpener([response]))(url, limit, 1.0)
                self.assertTrue(response.closed)
        odd = FakeResponse(200, {"Content-Type": "image/webp"}, webp_bytes(), getcode_only=True)
        odd.getcode = lambda: None
        with self.assertRaises(art.ArtError):
            art.ArtHttpFetcher(FakeOpener([odd]))(AVATAR_URL, 1024, 1.0)
        self.assertTrue(odd.closed)
        # Declared length is only a bound, not a trusted value: short body is still bounded by actual bytes.
        short = FakeResponse(200, {"Content-Type": "image/webp", "Content-Length": "50"}, webp_bytes(b"short"))
        self.assertTrue(art.ArtHttpFetcher(FakeOpener([short]))(AVATAR_URL, 100, 1.0).startswith(b"RIFF"))


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gacha-art-test-")
        self.root = Path(self._tmp.name)
        self.cache = self.root / "cache"
        self.clock = FakeClock()
        self._stores = []
        self._events = []

    def tearDown(self):
        for event in self._events:
            event.set()
        for store in self._stores:
            store.close()
        self._tmp.cleanup()

    def event(self) -> threading.Event:
        created = threading.Event()
        self._events.append(created)
        return created

    def make_store(self, *, seed="default", fetcher=None, allow_network=False, clock=None, cache=None, **kwargs):
        if seed == "default":
            seed = make_seed(time_value=self.clock.now)
        store = art.GachaArtStore(
            self.cache if cache is None else cache,
            seed_catalog=seed,
            fetcher=fetcher,
            clock=self.clock if clock is None else clock,
            allow_network=allow_network,
            **kwargs,
        )
        self._stores.append(store)
        return store

    def assertNoTempFiles(self, directory: Path) -> None:
        if directory.exists():
            self.assertEqual([p.name for p in directory.iterdir() if p.name.endswith(".tmp")], [])

    def put_cached(self, item_id: str, kind: str, payload: bytes, cache=None) -> Path:
        game_dir = (self.cache if cache is None else cache) / "silver"
        name = art.resource_name(SILVER, item_id, kind)
        self.assertIsNotNone(name)
        path = game_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path


class StoreOfflineTests(_StoreCase):
    def test_defaults_are_offline_and_fetcher_is_never_called(self):
        fetcher = FakeFetcher()
        store = self.make_store(fetcher=fetcher)
        self.assertFalse(store.allow_network)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertIsNone(store.resolve_cached("灰姑娘", "portrait"))
        snapshot = store.refresh_catalog(force=True)
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertEqual(dict(snapshot.items), dict(art.coerce_catalog(make_seed()).items))
        self.assertEqual(fetcher.calls, [])
        self.assertFalse((self.cache / "silver" / "silver.json").exists())
        self.assertEqual(art.default_cache_root(), Path(art.__file__).resolve().parent.parent / "cache" / "gacha-art")
        self.assertEqual(art.GachaArtStore.default_cache_root(), art.default_cache_root())

    def test_constructor_guards(self):
        with self.assertRaises(ValueError):
            art.GachaArtStore(self.cache, game="star")
        for bad in (0, -1, True, "2", 1.5):
            with self.subTest(max_parallel=bad):
                with self.assertRaises(ValueError):
                    art.GachaArtStore(self.cache, max_parallel=bad)
        with self.assertRaises(art.CatalogError):
            art.GachaArtStore(self.cache, seed_catalog={"items": {}})

    def test_valid_disk_catalog_overrides_seed_and_seed_aliases_merge(self):
        disk_cat = art.coerce_catalog(
            {
                "items": {"灰姑娘": "1599", "阿莉西亚": "1698"},
                "focus": {"p_1599": [55, 25, 300], "1599": [10, 20, 200], "p_1501": [60, 60, 240]},
            },
            updated_at=5.0,
        )
        path = self.cache / "silver" / "silver.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(art.catalog_to_bytes(disk_cat))
        store = self.make_store()
        self.assertEqual(store.lookup_id("灰姑娘"), "1599")
        self.assertEqual(store.lookup_id("阿莉西亚"), "1698")
        self.assertEqual(store.lookup_id("Cinderella"), "1501")
        cat = store.catalog()
        self.assertEqual(cat.updated_at, 5.0)
        # Disk focus carries p_ keys, so it replaces the seed focus wholesale.
        self.assertEqual(dict(cat.focus), {"p_1599": (55, 25, 300), "1599": (10, 20, 200), "p_1501": (60, 60, 240)})
        self.assertNotIn("1501", cat.focus)

    def test_corrupt_or_incompatible_disk_catalog_falls_back_to_seed(self):
        path = self.cache / "silver" / "silver.json"
        path.parent.mkdir(parents=True)
        for raw in (b"{not json", json.dumps({"schema": 2, "updated_at": 1, "items": {"灰姑娘": "1599"}}).encode("utf-8")):
            path.write_bytes(raw)
            store = self.make_store()
            self.assertEqual(store.lookup_id("灰姑娘"), "1501")
            self.assertEqual(store.lookup_id("阿莉西亚"), "1598")
            self.assertEqual(path.read_bytes(), raw)
        # Without a seed, corrupt disk data means an empty catalog, not an exception.
        bare = self.make_store(seed=None)
        self.assertIsNone(bare.lookup_id("灰姑娘"))

    def test_offline_resolves_only_cached_artwork_with_fallback_chain(self):
        store = self.make_store()
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertIsNone(store.resolve("灰姑娘", "portrait"))
        self.assertIsNone(store.resolve("灰姑娘", "banner"))
        avatar = self.put_cached("1501", "avatar", webp_bytes(b"avatar"))
        portrait = self.put_cached("1501", "portrait", webp_bytes(b"portrait"))
        a = store.resolve("灰姑娘", "avatar")
        self.assertEqual(a, art.ArtAsset(str(avatar), "avatar", False, None))
        self.assertEqual(Path(a.path).parent, self.cache / "silver")
        b = store.resolve("Cinderella", "banner")
        self.assertEqual(b, art.ArtAsset(str(portrait), "portrait", False, (50, 30, 280)))
        self.assertEqual(b.focus, (50, 30, 280))
        self.assertEqual(store.resolve_cached("  ｃｉｎｄｅｒｅｌｌａ  ", "banner"), b)
        self.assertEqual(store.lookup_id("Cinderella"), "1501")
        self.assertIsNone(store.lookup_id("不存在的角色"))

    def test_offline_character_default_focus_and_avatar_fallback(self):
        store = self.make_store(seed=make_seed(focus={}))
        avatar = self.put_cached("1501", "avatar", webp_bytes())
        b = store.resolve("灰姑娘", "banner")
        self.assertEqual(b, art.ArtAsset(str(avatar), "avatar", True, (50, 58, 180)))
        self.put_cached("1501", "portrait", webp_bytes())
        b2 = store.resolve("灰姑娘", "banner")
        self.assertEqual(b2.kind, "portrait")
        self.assertFalse(b2.fallback)
        self.assertEqual(b2.focus, (50, 21, 900))
        self.assertTrue(b2.path.endswith("silver-1501-portrait-v3.webp"))

    def test_offline_weapon_banner_focus_and_fallbacks(self):
        store = self.make_store()
        self.assertIsNone(store.resolve("星辉", "banner"))
        w_avatar = self.put_cached(WEAPON_ID, "avatar", webp_bytes())
        b = store.resolve("星辉", "banner")
        self.assertEqual(b, art.ArtAsset(str(w_avatar), "avatar", True, (20, 60, 120)))
        self.assertEqual(store.resolve("星辉", "avatar"), art.ArtAsset(str(w_avatar), "avatar", False, None))
        self.assertIsNone(store.resolve("星辉", "portrait"))
        w_portrait = self.put_cached(WEAPON_ID, "portrait", webp_bytes())
        b2 = store.resolve("星辉", "banner")
        self.assertEqual(b2, art.ArtAsset(str(w_portrait), "portrait", False, (40, 40, 150)))
        # With no configured weapon focus, both portrait and avatar use the weapon default (50, 50, 170).
        cache2 = self.root / "cache2"
        store2 = self.make_store(seed=make_seed(focus={}), cache=cache2)
        w_portrait2 = self.put_cached(WEAPON_ID, "portrait", webp_bytes(), cache=cache2)
        b3 = store2.resolve("星辉", "banner")
        self.assertEqual(b3, art.ArtAsset(str(w_portrait2), "portrait", False, (50, 50, 170)))
        cache3 = self.root / "cache3"
        store3 = self.make_store(seed=make_seed(focus={"p_w_12345678": [40, 40, 150]}), cache=cache3)
        w_avatar3 = self.put_cached(WEAPON_ID, "avatar", webp_bytes(), cache=cache3)
        b4 = store3.resolve("星辉", "banner")
        self.assertEqual(b4, art.ArtAsset(str(w_avatar3), "avatar", True, (50, 50, 170)))

    def test_injected_catalog_object_with_unusable_focus_falls_back_safely(self):
        raw_catalog = art.Catalog(
            items={"灰姑娘": CHAR_ID},
            weapons={"星辉": WEAPON_KEY},
            focus={"p_w_12345678": "bad", "w_12345678": [1, 2, 3], "p_1501": [500, 0, 0]},
        )
        store = self.make_store(seed=raw_catalog)
        w_avatar = self.put_cached(WEAPON_ID, "avatar", webp_bytes())
        b = store.resolve("星辉", "banner")
        self.assertEqual(b, art.ArtAsset(str(w_avatar), "avatar", True, (50, 50, 170)))
        w_portrait = self.put_cached(WEAPON_ID, "portrait", webp_bytes())
        b2 = store.resolve("星辉", "banner")
        self.assertEqual(b2, art.ArtAsset(str(w_portrait), "portrait", False, (50, 50, 170)))
        c_avatar = self.put_cached("1501", "avatar", webp_bytes())
        c = store.resolve("灰姑娘", "banner")
        self.assertEqual(c, art.ArtAsset(str(c_avatar), "avatar", True, (50, 58, 180)))

    def test_invalid_cached_images_are_never_served(self):
        store = self.make_store()
        path = self.put_cached("1501", "avatar", b"<html>not an image</html>")
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        for bad in (
            b"", b"RIFF\x00\x00\x00\x00WEB"[:11], b"XXXX\x00\x00\x00\x00WEBP00000000",
            b"RIFF\x00\x00\x00\x00WEBX00000000",
        ):
            path.write_bytes(bad)
            self.assertIsNone(store.resolve_cached("灰姑娘", "avatar"))
        path.unlink()
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))

    def test_bad_names_and_kinds_return_none_without_network(self):
        fetcher = FakeFetcher()
        store = self.make_store(fetcher=fetcher, allow_network=True)
        for name, kind in (
            (None, "avatar"), (123, "avatar"), ("", "avatar"), ("   ", "avatar"),
            ("x" * 81, "avatar"), ("灰姑娘", "banner2"), ("灰姑娘", ""), ("灰姑娘", None), ([], "avatar"),
        ):
            with self.subTest(name=name, kind=kind):
                self.assertIsNone(store.resolve(name, kind))
                self.assertIsNone(store.resolve_cached(name, kind))
        self.assertEqual(fetcher.calls, [])

    def test_fresh_catalog_with_cached_artwork_does_not_touch_network(self):
        avatar = self.put_cached("1501", "avatar", webp_bytes())
        fetcher = FakeFetcher()
        store = self.make_store(fetcher=fetcher, allow_network=True)
        self.assertEqual(store.resolve("灰姑娘", "avatar"), art.ArtAsset(str(avatar), "avatar", False, None))
        self.assertEqual(fetcher.calls, [])
        self.assertFalse((self.cache / "silver" / "silver.json").exists())

    def test_invalidate_reloads_catalog_from_disk(self):
        store = self.make_store()
        self.assertEqual(store.lookup_id("灰姑娘"), "1501")
        disk_cat = art.coerce_catalog({"items": {"灰姑娘": "1599"}}, updated_at=10.0)
        path = self.cache / "silver" / "silver.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(art.catalog_to_bytes(disk_cat))
        self.assertEqual(store.lookup_id("灰姑娘"), "1501")
        store.invalidate()
        self.assertEqual(store.lookup_id("灰姑娘"), "1599")


    def test_load_catalog_from_disk_returns_effective_local_snapshot(self):
        store = self.make_store()
        self.assertEqual(store.lookup_id("灰姑娘"), "1501")
        disk_cat = art.coerce_catalog({"items": {"灰姑娘": "1599"}}, updated_at=20.0)
        path = self.cache / "silver" / "silver.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(art.catalog_to_bytes(disk_cat))
        snapshot = store.load_catalog_from_disk()
        self.assertEqual(snapshot.updated_at, 20.0)
        self.assertEqual(snapshot.items["灰姑娘"], "1599")
        self.assertEqual(snapshot.items["Cinderella"], "1501")
        path.write_bytes(b"garbage")
        snapshot = store.load_catalog_from_disk()
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertEqual(snapshot.items["灰姑娘"], "1501")


class StoreNetworkTests(_StoreCase):
    def test_missing_name_fetches_catalog_then_artwork_and_writes_runtime_cache_only(self):
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})
        image = webp_bytes(b"img")

        def handler(url, limit, timeout):
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                return payload
            if url == AVATAR_URL:
                return image
            raise art.ArtError("unexpected url")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=None, fetcher=fetcher, allow_network=True)
        asset = store.resolve("灰姑娘", "avatar")
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        self.assertEqual(asset, art.ArtAsset(str(avatar_path), "avatar", False, None))
        self.assertEqual(avatar_path.read_bytes(), image)
        self.assertEqual(Path(asset.path).resolve().parent, (self.cache / "silver").resolve())
        self.assertEqual(
            fetcher.calls,
            [
                (art.CATALOG_URL, art.INDEX_LIMIT_BYTES, art.INDEX_TIMEOUT_SECONDS),
                (AVATAR_URL, art.IMAGE_LIMIT_BYTES, art.IMAGE_TIMEOUT_SECONDS),
            ],
        )
        catalog_path = self.cache / "silver" / "silver.json"
        stored = json.loads(catalog_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["schema"], 3)
        self.assertEqual(stored["updated_at"], 1000.0)
        disk = art.parse_stored_catalog(catalog_path.read_bytes())
        self.assertEqual(dict(disk.items), {"灰姑娘": CHAR_ID})
        self.assertFalse(any(p.name.endswith(".tmp") for p in catalog_path.parent.iterdir()))
        # The committed tree never received catalog or image data.
        committed_dir = self.cache / "silver"
        self.assertEqual(sorted(p.name for p in committed_dir.iterdir()), ["silver-1501-avatar.webp", "silver.json"])

    def test_fresh_catalog_unknown_name_returns_none_without_refresh(self):
        fetcher = FakeFetcher()
        store = self.make_store(fetcher=fetcher, allow_network=True)
        self.assertIsNone(store.resolve("新角色", "avatar"))
        self.assertIsNone(store.resolve("新角色", "banner"))
        self.assertEqual(fetcher.calls, [])

    def test_stale_catalog_unknown_name_refreshes_and_then_stays_fresh(self):
        new_url = art.image_url(SILVER, "1600", "avatar")
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID, "新角色": "1600"})

        def handler(url, limit, timeout):
            if url == art.CATALOG_URL:
                return payload
            if url == new_url:
                return webp_bytes(b"new")
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=make_seed(time_value=0.0, items={"灰姑娘": CHAR_ID}), fetcher=fetcher, allow_network=True)
        asset = store.resolve("新角色", "avatar")
        self.assertEqual(asset.path, str(self.cache / "silver" / "silver-1600-avatar.webp"))
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, new_url])
        self.assertEqual(store.catalog().updated_at, self.clock.now)
        self.assertEqual(store.lookup_id("灰姑娘"), CHAR_ID)
        # With a fresh index, another unknown name must not start another refresh.
        self.assertIsNone(store.resolve("仍然未知", "avatar"))
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, new_url])

    def test_stale_catalog_unknown_name_still_missing_returns_none_and_becomes_fresh(self):
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID, "Cinderella": CHAR_ID, "厄什栗·灰姑娘": CHAR_ID})
        fetcher = FakeFetcher(lambda url, limit, timeout: payload)
        store = self.make_store(seed=make_seed(time_value=0.0, items={"灰姑娘": CHAR_ID}), fetcher=fetcher, allow_network=True)
        self.assertIsNone(store.resolve("新角色", "avatar"))
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL])
        self.assertEqual(store.catalog().updated_at, self.clock.now)
        self.assertIsNone(store.resolve("新角色", "avatar"))
        self.assertEqual(len(fetcher.calls), 1)

    def test_mirror_is_used_when_primary_source_fails(self):
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})

        def handler(url, limit, timeout):
            if url == art.CATALOG_URL:
                raise art.ArtError("primary down")
            if url == art.CATALOG_MIRROR_URL:
                return payload
            if url == AVATAR_URL:
                return webp_bytes()
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=None, fetcher=fetcher, allow_network=True)
        asset = store.resolve("灰姑娘", "avatar")
        self.assertIsNotNone(asset)
        self.assertEqual(
            fetcher.calls[:2],
            [
                (art.CATALOG_URL, art.INDEX_LIMIT_BYTES, art.INDEX_TIMEOUT_SECONDS),
                (art.CATALOG_MIRROR_URL, art.INDEX_LIMIT_BYTES, art.MIRROR_TIMEOUT_SECONDS),
            ],
        )
        self.assertEqual(fetcher.urls()[-1], AVATAR_URL)
        self.assertEqual(len(fetcher.calls), 3)

    def test_both_catalog_sources_failing_backs_off_for_ten_minutes(self):
        def handler(url, limit, timeout):
            raise art.ArtError("offline")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=None, fetcher=fetcher, allow_network=True)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, art.CATALOG_MIRROR_URL])
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(len(fetcher.calls), 2)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot, art.Catalog())
        self.assertEqual(len(fetcher.calls), 2)
        self.clock.advance(art.CATALOG_RETRY_SECONDS - 1.0)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(len(fetcher.calls), 2)
        self.clock.advance(1.0)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, art.CATALOG_MIRROR_URL] * 2)
        self.assertFalse((self.cache / "silver" / "silver.json").exists())

    def test_stale_seed_with_cached_artwork_survives_catalog_failure(self):
        avatar = self.put_cached("1501", "avatar", webp_bytes())
        fetcher = FakeFetcher(lambda url, limit, timeout: (_ for _ in ()).throw(art.ArtError("down")))
        store = self.make_store(seed=make_seed(time_value=0.0), fetcher=fetcher, allow_network=True)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, art.CATALOG_MIRROR_URL])
        self.assertEqual(snapshot.updated_at, 0.0)
        self.assertEqual(snapshot.items["灰姑娘"], CHAR_ID)
        self.assertEqual(store.resolve("灰姑娘", "avatar"), art.ArtAsset(str(avatar), "avatar", False, None))
        self.assertEqual(len(fetcher.calls), 2)
        self.clock.advance(art.CATALOG_RETRY_SECONDS - 1.0)
        self.assertIsNone(store.resolve("新角色", "avatar"))
        self.assertEqual(len(fetcher.calls), 2)
        self.assertEqual(Path(avatar).read_bytes(), webp_bytes())

    def test_image_failure_is_isolated_per_url_and_retried_after_30_seconds(self):
        failing = {AVATAR_URL}
        payloads = {AVATAR_URL: webp_bytes(b"avatar"), PORTRAIT_URL: webp_bytes(b"portrait")}

        def handler(url, limit, timeout):
            if url in failing:
                raise art.ArtError("image down")
            if url in payloads:
                return payloads[url]
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(fetcher.urls(), [AVATAR_URL])
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(fetcher.urls(), [AVATAR_URL])
        self.clock.advance(art.IMAGE_RETRY_SECONDS - 1.0)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(fetcher.urls(), [AVATAR_URL])
        # The portrait URL is independent and succeeds while the avatar URL is backing off.
        portrait = store.resolve("灰姑娘", "portrait")
        self.assertEqual(portrait.path, str(self.cache / "silver" / "silver-1501-portrait-v3.webp"))
        self.assertEqual(fetcher.urls(), [AVATAR_URL, PORTRAIT_URL])
        self.clock.advance(1.0)
        failing.clear()
        avatar = store.resolve("灰姑娘", "avatar")
        self.assertEqual(avatar.path, str(self.cache / "silver" / "silver-1501-avatar.webp"))
        self.assertEqual(Path(avatar.path).read_bytes(), payloads[AVATAR_URL])
        self.assertEqual(fetcher.urls(), [AVATAR_URL, PORTRAIT_URL, AVATAR_URL])

    def test_invalid_downloaded_payload_is_never_cached_and_retry_can_repair(self):
        state = {"payload": b"<html>nope</html>"}
        fetcher = FakeFetcher(lambda url, limit, timeout: state["payload"])
        store = self.make_store(fetcher=fetcher, allow_network=True)
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertFalse(avatar_path.exists())
        self.assertNoTempFiles(avatar_path.parent)
        self.clock.advance(art.IMAGE_RETRY_SECONDS)
        state["payload"] = webp_bytes(b"good")
        asset = store.resolve("灰姑娘", "avatar")
        self.assertEqual(asset.path, str(avatar_path))
        self.assertEqual(avatar_path.read_bytes(), webp_bytes(b"good"))
        self.assertEqual(len(fetcher.calls), 2)
        # A cached file with a structurally wrong WEBP container is not trusted and triggers a repair fetch.
        avatar_path.write_bytes(b"RIFF\x00\x00\x00\x00WEBX00000000")
        repaired = store.resolve("灰姑娘", "avatar")
        self.assertEqual(repaired.path, str(avatar_path))
        self.assertEqual(avatar_path.read_bytes(), webp_bytes(b"good"))
        self.assertEqual(len(fetcher.calls), 3)
        # If that repair fetch returns an invalid container, nothing is overwritten and the corrupt file is not served.
        corrupt_cached = b"RIFF\x00\x00\x00\x00WEBY00000000"
        avatar_path.write_bytes(corrupt_cached)
        state["payload"] = b"RIFF\x00\x00\x00\x00WEBX00000000"
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(avatar_path.read_bytes(), corrupt_cached)
        self.assertEqual(len(fetcher.calls), 4)
        self.assertNoTempFiles(avatar_path.parent)

    def test_online_character_fetches_avatar_and_portrait_separately(self):
        payloads = {AVATAR_URL: webp_bytes(b"avatar"), PORTRAIT_URL: webp_bytes(b"portrait")}
        fetcher = FakeFetcher(lambda url, limit, timeout: payloads[url])
        store = self.make_store(fetcher=fetcher, allow_network=True)
        b = store.resolve("厄什栗·灰姑娘", "banner")
        self.assertEqual(b, art.ArtAsset(str(self.cache / "silver" / "silver-1501-portrait-v3.webp"), "portrait", False, (50, 30, 280)))
        self.assertEqual(fetcher.urls(), [PORTRAIT_URL])
        self.assertEqual(Path(b.path).read_bytes(), payloads[PORTRAIT_URL])
        a = store.resolve("灰姑娘", "avatar")
        self.assertEqual(a, art.ArtAsset(str(self.cache / "silver" / "silver-1501-avatar.webp"), "avatar", False, None))
        self.assertEqual(fetcher.urls(), [PORTRAIT_URL, AVATAR_URL])
        # Cached portrait serves repeated banner resolution without another request.
        self.assertEqual(store.resolve("Cinderella", "banner"), b)
        self.assertEqual(fetcher.urls(), [PORTRAIT_URL, AVATAR_URL])

    def test_online_character_banner_falls_back_to_avatar_when_portrait_fails(self):
        def handler(url, limit, timeout):
            if url == PORTRAIT_URL:
                raise art.ArtError("portrait down")
            if url == AVATAR_URL:
                return webp_bytes(b"avatar")
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        b = store.resolve("灰姑娘", "banner")
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        self.assertEqual(b, art.ArtAsset(str(avatar_path), "avatar", True, (10, 70, 200)))
        self.assertEqual(fetcher.urls(), [PORTRAIT_URL, AVATAR_URL])
        self.assertFalse((self.cache / "silver" / "silver-1501-portrait-v3.webp").exists())

    def test_online_weapon_banner_uses_portrait_or_avatar_with_configured_focus(self):
        payloads = {WEAPON_PORTRAIT_URL: webp_bytes(b"wportrait"), WEAPON_AVATAR_URL: webp_bytes(b"wavatar")}
        fetcher = FakeFetcher(lambda url, limit, timeout: payloads[url])
        store = self.make_store(fetcher=fetcher, allow_network=True)
        b = store.resolve("星辉", "banner")
        self.assertEqual(b, art.ArtAsset(str(self.cache / "silver" / "silver-w_12345678-portrait-v3.webp"), "portrait", False, (40, 40, 150)))
        self.assertEqual(fetcher.urls(), [WEAPON_PORTRAIT_URL])

        def only_avatar(url, limit, timeout):
            if url == WEAPON_PORTRAIT_URL:
                raise art.ArtError("portrait down")
            if url == WEAPON_AVATAR_URL:
                return payloads[url]
            raise art.ArtError("unexpected")

        cache2 = self.root / "cache2"
        fetcher2 = FakeFetcher(only_avatar)
        store2 = self.make_store(seed=make_seed(focus={"p_w_12345678": [40, 40, 150]}), fetcher=fetcher2, allow_network=True, cache=cache2)
        b2 = store2.resolve("星辉", "banner")
        avatar_path = cache2 / "silver" / "silver-w_12345678-avatar.webp"
        self.assertEqual(b2, art.ArtAsset(str(avatar_path), "avatar", True, (50, 50, 170)))
        self.assertEqual(fetcher2.urls(), [WEAPON_PORTRAIT_URL, WEAPON_AVATAR_URL])

    def test_ttl_and_force_refresh_semantics(self):
        incoming = catalog_bytes(items={"新角色": "1600", "阿莉西亚": "1598", "灰姑娘": CHAR_ID, "Cinderella": CHAR_ID})

        def handler(url, limit, timeout):
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                return incoming
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertEqual(fetcher.calls, [])
        self.clock.advance(art.CATALOG_TTL_SECONDS - 1.0)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertEqual(fetcher.calls, [])
        self.clock.advance(1.0)
        expected_time = 1000.0 + art.CATALOG_TTL_SECONDS
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, expected_time)
        self.assertEqual(fetcher.calls, [(art.CATALOG_URL, art.INDEX_LIMIT_BYTES, art.INDEX_TIMEOUT_SECONDS)])
        cat = store.catalog()
        self.assertEqual(cat.updated_at, expected_time)
        self.assertEqual(cat.items["新角色"], "1600")
        self.assertEqual(cat.items["厄什栗·灰姑娘"], CHAR_ID)
        disk = art.parse_stored_catalog((self.cache / "silver" / "silver.json").read_bytes())
        self.assertEqual(disk.updated_at, expected_time)
        self.assertEqual(dict(disk.items), dict(cat.items))
        # Fresh again: normal refresh is a no-op, forced refresh always downloads.
        self.assertEqual(store.refresh_catalog(force=False).updated_at, expected_time)
        self.assertEqual(len(fetcher.calls), 1)
        self.clock.advance(5.0)
        self.assertEqual(store.refresh_catalog(force=True).updated_at, expected_time + 5.0)
        self.assertEqual(len(fetcher.calls), 2)
        self.assertEqual(store.refresh_catalog(force=False).updated_at, expected_time + 5.0)
        self.assertEqual(len(fetcher.calls), 2)

    def test_drastic_shrink_is_rejected_keeps_old_index_and_backs_off(self):
        state = {"payload": catalog_bytes(items={"新角色": "1600"})}
        fetcher = FakeFetcher(lambda url, limit, timeout: state["payload"])
        store = self.make_store(fetcher=fetcher, allow_network=True)
        self.clock.advance(art.CATALOG_TTL_SECONDS + 1.0)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertIsNone(store.lookup_id("新角色"))
        self.assertEqual(store.lookup_id("灰姑娘"), "1501")
        self.assertFalse((self.cache / "silver" / "silver.json").exists())
        self.assertEqual(len(fetcher.calls), 1)
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, 1000.0)
        self.assertEqual(len(fetcher.calls), 1)
        self.clock.advance(art.CATALOG_RETRY_SECONDS)
        state["payload"] = catalog_bytes(items={"新角色": "1600", "灰姑娘": CHAR_ID, "Cinderella": CHAR_ID})
        snapshot = store.refresh_catalog(force=False)
        self.assertEqual(snapshot.updated_at, self.clock.now)
        self.assertEqual(store.lookup_id("新角色"), "1600")
        self.assertEqual(store.lookup_id("灰姑娘"), "1501")
        self.assertEqual(store.catalog().updated_at, self.clock.now)

    def test_corrupt_cache_is_rewritten_by_online_refresh_and_readable_offline(self):
        path = self.cache / "silver" / "silver.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"{broken")
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})

        def handler(url, limit, timeout):
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                return payload
            return webp_bytes(b"img")

        store = self.make_store(seed=None, fetcher=FakeFetcher(handler), allow_network=True)
        asset = store.resolve("灰姑娘", "avatar")
        self.assertIsNotNone(asset)
        disk = art.parse_stored_catalog(path.read_bytes())
        self.assertEqual(dict(disk.items), {"灰姑娘": CHAR_ID})
        offline = self.make_store(seed=None)
        self.assertEqual(offline.lookup_id("灰姑娘"), CHAR_ID)
        self.assertEqual(offline.resolve("灰姑娘", "avatar"), asset)

    def test_catalog_write_failure_keeps_refreshed_memory_catalog(self):
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})

        def handler(url, limit, timeout):
            if url == art.CATALOG_URL:
                return payload
            if url == AVATAR_URL:
                return webp_bytes(b"img")
            raise art.ArtError("unexpected")

        store = self.make_store(seed=None, fetcher=FakeFetcher(handler), allow_network=True)
        with mock.patch.object(art, "_atomic_write_bytes", side_effect=OSError("disk full")):
            snapshot = store.refresh_catalog(force=True)
        self.assertEqual(snapshot.items["灰姑娘"], CHAR_ID)
        self.assertEqual(snapshot.updated_at, self.clock.now)
        self.assertEqual(store.lookup_id("灰姑娘"), CHAR_ID)
        self.assertFalse((self.cache / "silver" / "silver.json").exists())
        asset = store.resolve("灰姑娘", "avatar")
        self.assertIsNotNone(asset)
        self.assertFalse((self.cache / "silver" / "silver.json").exists())
        self.assertTrue((self.cache / "silver" / "silver-1501-avatar.webp").exists())

    def test_image_write_failure_returns_none_without_partial_file_and_retries_later(self):
        fetcher = FakeFetcher(lambda url, limit, timeout: webp_bytes(b"img"))
        store = self.make_store(fetcher=fetcher, allow_network=True)
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        with mock.patch.object(art, "_atomic_write_bytes", side_effect=OSError("disk full")):
            self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertFalse(avatar_path.exists())
        self.assertNoTempFiles(avatar_path.parent)
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(len(fetcher.calls), 1)
        self.clock.advance(art.IMAGE_RETRY_SECONDS)
        asset = store.resolve("灰姑娘", "avatar")
        self.assertEqual(asset.path, str(avatar_path))
        self.assertEqual(len(fetcher.calls), 2)
        self.assertEqual(avatar_path.read_bytes(), webp_bytes(b"img"))

    def test_repair_online_and_deleted_cache_file_triggers_redownload(self):
        fetcher = FakeFetcher(lambda url, limit, timeout: webp_bytes(b"fresh"))
        avatar_path = self.put_cached("1501", "avatar", b"<html>corrupt</html>")
        store = self.make_store(fetcher=fetcher, allow_network=True)
        self.assertIsNone(store.resolve_cached("灰姑娘", "avatar"))
        asset = store.resolve("灰姑娘", "avatar")
        self.assertEqual(asset.path, str(avatar_path))
        self.assertEqual(avatar_path.read_bytes(), webp_bytes(b"fresh"))
        self.assertEqual(len(fetcher.calls), 1)
        avatar_path.unlink()
        self.assertIsNone(store.resolve_cached("灰姑娘", "avatar"))
        again = store.resolve("灰姑娘", "avatar")
        self.assertEqual(again.path, str(avatar_path))
        self.assertTrue(avatar_path.exists())
        self.assertEqual(len(fetcher.calls), 2)

    def test_stale_known_name_returns_cached_art_without_waiting_for_refresh(self):
        avatar = self.put_cached("1501", "avatar", webp_bytes(b"cached"))
        gate = self.event()
        started = self.event()
        incoming = catalog_bytes(items={"新角色": "1600", "灰姑娘": CHAR_ID, "Cinderella": CHAR_ID})

        def handler(url, limit, timeout):
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                started.set()
                if not gate.wait(5.0):
                    raise art.ArtError("gate timeout")
                return incoming
            raise art.ArtError("unexpected image fetch")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=make_seed(time_value=0.0), fetcher=fetcher, allow_network=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            future = pool.submit(store.resolve, "灰姑娘", "avatar")
            self.assertEqual(future.result(timeout=3.0), art.ArtAsset(str(avatar), "avatar", False, None))
            self.assertTrue(started.wait(3.0))
            self.assertEqual(fetcher.urls(), [art.CATALOG_URL])
            gate.set()
            catalog_path = self.cache / "silver" / "silver.json"
            self.assertTrue(wait_until(catalog_path.exists, timeout=3.0))
            disk = art.parse_stored_catalog(catalog_path.read_bytes())
            self.assertEqual(disk.updated_at, self.clock.now)
            self.assertEqual(disk.items.get("新角色"), "1600")
            self.assertEqual(disk.items.get("灰姑娘"), CHAR_ID)
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL])

    def test_concurrent_missing_name_requests_share_catalog_and_image_fetch(self):
        gate = self.event()
        started = self.event()
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})
        image = webp_bytes(b"shared")

        def handler(url, limit, timeout):
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                started.set()
                if not gate.wait(5.0):
                    raise art.ArtError("gate timeout")
                return payload
            if url == AVATAR_URL:
                return image
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=None, fetcher=fetcher, allow_network=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(store.resolve, "灰姑娘", "avatar") for _ in range(4)]
            self.assertTrue(started.wait(3.0))
            time.sleep(0.2)
            self.assertEqual(fetcher.urls(), [art.CATALOG_URL])
            gate.set()
            results = [f.result(timeout=5.0) for f in futures]
        self.assertTrue(all(r is not None and r.kind == "avatar" for r in results))
        self.assertEqual(len({r.path for r in results}), 1)
        self.assertEqual(fetcher.urls(), [art.CATALOG_URL, AVATAR_URL])

    def test_concurrent_same_artwork_downloads_once(self):
        gate = self.event()
        started = self.event()
        image = webp_bytes(b"shared")

        def handler(url, limit, timeout):
            started.set()
            if not gate.wait(5.0):
                raise art.ArtError("gate timeout")
            return image

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(store.resolve, "灰姑娘", "avatar") for _ in range(3)]
            self.assertTrue(started.wait(3.0))
            time.sleep(0.2)
            self.assertEqual(len(fetcher.calls), 1)
            gate.set()
            results = [f.result(timeout=5.0) for f in futures]
        self.assertTrue(all(r is not None for r in results))
        self.assertEqual(len(fetcher.calls), 1)
        self.assertEqual(len({r.path for r in results}), 1)
        self.assertEqual(Path(results[0].path).read_bytes(), image)

    def test_invalidate_discards_inflight_catalog_result(self):
        gate = self.event()
        started = self.event()
        payload = catalog_bytes(items={"灰姑娘": CHAR_ID})
        image = webp_bytes(b"late")
        state = {"block": True}

        def handler(url, limit, timeout):
            started.set()
            if state["block"] and not gate.wait(5.0):
                raise art.ArtError("gate timeout")
            if url in (art.CATALOG_URL, art.CATALOG_MIRROR_URL):
                return payload
            if url == AVATAR_URL:
                return image
            raise art.ArtError("unexpected")

        fetcher = FakeFetcher(handler)
        store = self.make_store(seed=None, fetcher=fetcher, allow_network=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            future = pool.submit(store.resolve, "灰姑娘", "avatar")
            self.assertTrue(started.wait(3.0))
            store.invalidate()
            state["block"] = False
            gate.set()
            self.assertIsNone(future.result(timeout=5.0))
        catalog_path = self.cache / "silver" / "silver.json"
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        self.assertFalse(catalog_path.exists())
        self.assertFalse(avatar_path.exists())
        # A request made after invalidate starts fresh and succeeds.
        asset = store.resolve("灰姑娘", "avatar")
        self.assertIsNotNone(asset)
        self.assertTrue(catalog_path.exists())
        self.assertTrue(avatar_path.exists())
        self.assertEqual(avatar_path.read_bytes(), image)

    def test_invalidate_while_image_is_downloading_discards_file(self):
        gate = self.event()
        started = self.event()
        image = webp_bytes(b"late")
        state = {"block": True}

        def handler(url, limit, timeout):
            started.set()
            if state["block"] and not gate.wait(5.0):
                raise art.ArtError("gate timeout")
            return image

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        with ThreadPoolExecutor(max_workers=2) as pool:
            future = pool.submit(store.resolve, "灰姑娘", "avatar")
            self.assertTrue(started.wait(3.0))
            store.invalidate()
            state["block"] = False
            gate.set()
            self.assertIsNone(future.result(timeout=5.0))
        self.assertFalse(avatar_path.exists())
        self.assertEqual(len(fetcher.calls), 1)
        asset = store.resolve("灰姑娘", "avatar")
        self.assertIsNotNone(asset)
        self.assertEqual(len(fetcher.calls), 2)
        self.assertEqual(avatar_path.read_bytes(), image)
        self.assertNoTempFiles(avatar_path.parent)

    def test_close_discards_inflight_work_and_rejects_new_work(self):
        gate = self.event()
        started = self.event()
        image = webp_bytes(b"late")
        state = {"block": True}

        def handler(url, limit, timeout):
            started.set()
            if state["block"] and not gate.wait(5.0):
                raise art.ArtError("gate timeout")
            return image

        fetcher = FakeFetcher(handler)
        store = self.make_store(fetcher=fetcher, allow_network=True)
        avatar_path = self.cache / "silver" / "silver-1501-avatar.webp"
        with ThreadPoolExecutor(max_workers=2) as pool:
            future = pool.submit(store.resolve, "灰姑娘", "avatar")
            self.assertTrue(started.wait(3.0))
            store.close()
            store.close()
            state["block"] = False
            gate.set()
            self.assertIsNone(future.result(timeout=5.0))
        self.assertFalse(avatar_path.exists())
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertIsNone(store.resolve_cached("灰姑娘", "avatar"))
        self.assertEqual(store.refresh_catalog(force=True).updated_at, 1000.0)
        store.invalidate()
        self.assertEqual(len(fetcher.calls), 1)

    def test_context_manager_closes_store(self):
        fetcher = FakeFetcher(lambda url, limit, timeout: webp_bytes(b"img"))
        with art.GachaArtStore(self.cache, seed_catalog=make_seed(time_value=self.clock.now), fetcher=fetcher, clock=self.clock, allow_network=True) as store:
            self.assertIsNotNone(store.resolve("灰姑娘", "avatar"))
        self.assertIsNone(store.resolve("灰姑娘", "avatar"))
        self.assertEqual(len(fetcher.calls), 1)


if __name__ == "__main__":
    unittest.main()
