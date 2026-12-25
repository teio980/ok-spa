"""Offline state-machine checks for the partner-gift runtime.

No game, no device input and no real spending: the session stub below keeps a
tiny in-memory model of pages, bag selection, shop stock, coins and the two
daily counters, and drives the real ``GiftRunner`` through that model.
"""
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from src import gift_rules
from src.daily_gift_reader import Counts, GiftReader, Page, Tile, Words, tiles
from src.daily_gifts import GIFT_GROUP, GiftRunner
from src.daily_rewards import RewardsError
from src.pending_charges import PendingChargeLedger

A = "大耳兔牛奶糖"
B = "观赏型液银生物"
C = "永生花束"
A_FU = "阿芙"
FA_SO = "法索"
SW = (757, 382)
CLICK_BAG = (547, 192)
GIFT_BUTTON = (1168, 659)


def config(**overrides):
    raw = gift_rules.default_gift_config()
    raw.update({
        gift_rules.ENABLED: True,
        gift_rules.PEOPLE: 1,
        gift_rules.EACH: 3,
        gift_rules.ONLY: [A_FU],
        gift_rules.SKIP: [],
        gift_rules.LIKE_ONLY: True,
        gift_rules.BUY: True,
        gift_rules.PREFERENCE: gift_rules.PREFER_AFFINITY,
        gift_rules.RESERVE: 0,
        gift_rules.LIMIT: 0,
        gift_rules.ORDER: [],
    })
    for key, value in overrides.items():
        raw[key] = value
    raw["Read Only (No Claim)"] = overrides.get("read_only") is True
    return raw


def person(name, tiles=(), *, level=2, received=0, shared=12, locked=False, likes=True):
    return {"name": name, "level": level, "received": received, "shared": shared,
            "locked": locked, "tiles": [dict(t) for t in tiles],
            "likes": {t["label"] for t in tiles if t["liked"]}}


def tile(x, label, liked=True, owned=1, usable=True):
    return {"x": x, "label": label, "liked": liked, "owned": owned, "usable": usable,
            "selected": 0}


class FakeGiftWorld:
    """Session + reader in one: reads pages from state and mutates state on input."""

    def __init__(self, people, goods=(), *, coins=5000, start="listing", open_index=0, ledger=None):
        self.people = people
        self.goods = [dict(g) for g in goods]
        self.coins = coins
        self.start = start
        self.open_index = open_index
        self.place = "world"
        self.current = open_index
        self.good_index = 0
        self.actions = []
        self.time = 0
        self.image = np.zeros((720, 1280, 3), np.uint8)
        self.locked_text = ""
        self.sent = []          # (partner, item, count)
        self.buys = []          # (item, price)
        self.ignore_send_once = False
        self.ignore_buy_once = False
        self.runner = GiftRunner(self, self, ledger or PendingChargeLedger(), clock=lambda: self.time, poll=.5)
        self.ledger = self.runner.ledger

    # ---- session surface -------------------------------------------------
    def capture(self):
        return self.image

    def world(self, frame=None):
        return self.place == "world"

    def stopped(self):
        return False

    def foreground(self):
        return True

    def log(self, message):
        pass

    def sleep(self, seconds):
        self.time += seconds

    def foreground_lost(self):
        return False

    # ---- reader surface --------------------------------------------------
    def read(self, frame=None, wanted=None):
        if self.place == "world":
            return Page("world")
        if self.place == "menu":
            return Page("menu")
        who = self.people[self.current]
        if self.place == "profile":
            return Page("locked") if who["locked"] else Page("profile", who["name"], who["level"])
        if self.place == "visitor":
            return Page("visitor", who["name"], who["level"], button=(970, 475))
        if self.place in ("bag", "selected"):
            counts = Counts(max(0, 3 - who["received"]), who["shared"])
            cards = tuple(Tile(t["x"], t["liked"], t["usable"])
                          for t in who["tiles"] if t["usable"] and t["owned"] > 0)
            stacks = tuple((t["x"], (t["selected"], t["owned"])) for t in who["tiles"]
                           if t["selected"] > 0)
            last = next((t for t in reversed(who["tiles"]) if t["selected"] > 0), None)
            if self.place == "bag":
                return Page("bag", who["name"], who["level"], counts, cards)
            return Page("selected", who["name"], who["level"], counts, cards, GIFT_BUTTON,
                        last["label"] if last else "", stacks=stacks)
        if self.place == "exchange":
            return Page("exchange", button=(90, 320))
        if self.place == "listing":
            return Page("listing", tiles=tuple((g["name"], g["point"]) for g in self.goods))
        if self.place == "shop":
            return Page("shop")
        if self.place == "offer":
            g = self.goods[self.good_index]
            return Page("offer", button=(1100, 650), item=g["name"], price=g["price"],
                        balance=self.coins, stock=g["owned"])
        return None

    def locked_detail(self, frame=None):
        return self.locked_text

    # ---- input -----------------------------------------------------------
    def press(self, key):
        self.actions.append(key)
        self._do_press(key)

    def click(self, x, y):
        self.actions.append((x, y))
        self._do_click(x, y)

    def scroll(self, x, y, count):
        self.actions.append((x, y, count))

    def _do_press(self, key):
        p = self.place
        if key == "esc":
            self.place = {"world": "menu", "menu": "world", "profile": "menu", "visitor": "world",
                          "bag": "visitor", "shop": "menu", "exchange": "shop", "listing": "exchange",
                          "offer": "listing"}.get(p, p)
        elif key == "e" and p == "profile":
            self.current = min(self.current + 1, len(self.people) - 1)
        elif key == "q" and p == "profile":
            self.current = max(self.current - 1, 0)
        elif key == "f":
            if p == "visitor":
                self.place = "bag"
            elif p == "talk":
                self.place = "visitor"

    def _do_click(self, x, y):
        p = self.place
        if p == "menu":
            if (x, y) == SW:
                self.place = "profile"
                self.current = self.open_index
            elif (x, y) == (979, 382):
                self.place = "exchange" if self.start == "exchange" else "listing"
        elif p == "profile":
            if (x, y) == CLICK_BAG:
                self.place = "visitor"
        elif p == "visitor":
            if x == 970 and y in (450, 475):
                self.place = "world"
        elif p in ("bag", "selected"):
            if p in ("bag", "selected") and x == 1231 and y == 41:
                self.place = "visitor"
            elif p == "bag" or abs(y - 594) <= 6:
                who = self.people[self.current]
                for t in who["tiles"]:
                    if abs(x - t["x"]) <= 2 and abs(y - 594) <= 6 and t["usable"] and t["selected"] < t["owned"]:
                        t["selected"] += 1
                        self.place = "selected"
            if p == "selected" and x == GIFT_BUTTON[0] and abs(y - GIFT_BUTTON[1]) <= 12:
                if self.ignore_send_once:
                    self.ignore_send_once = False
                    return
                who = self.people[self.current]
                moved = 0
                for t in who["tiles"]:
                    if t["selected"]:
                        self.sent.append((who["name"], t["label"], t["selected"]))
                        who["received"] += t["selected"]
                        moved += t["selected"]
                        t["owned"] -= t["selected"]
                        t["selected"] = 0
                for p in self.people:
                    p["shared"] = max(0, p["shared"] - moved)
                self.place = "bag"
        elif p == "exchange":
            if (x, y) == (90, 320):
                self.place = "listing"
        elif p == "listing":
            for index, g in enumerate(self.goods):
                if abs(x - g["point"][0]) <= 4 and abs(y - g["point"][1]) <= 4:
                    self.good_index = index
                    self.place = "offer"
        elif p == "offer":
            if (x, y) == (1100, 650):
                if self.ignore_buy_once:
                    self.ignore_buy_once = False
                    return
                g = self.goods[self.good_index]
                if self.coins >= g["price"]:
                    self.coins -= g["price"]
                    g["owned"] += 1
                    self.buys.append((g["name"], g["price"]))
                    # A bought gift goes into the current partner's send panel;
                    # it carries that partner's heart mark only if liked there.
                    who = self.people[self.current]
                    existing = next((t for t in who["tiles"] if t["label"] == g["name"]), None)
                    if existing is None:
                        x = 73 + 64 * len(who["tiles"])
                        existing = tile(x, g["name"], liked=g["name"] in who.get("likes", ()), owned=0)
                        who["tiles"].append(existing)
                    existing["owned"] += 1


class TestGiftReaderFields(TestCase):
    def test_lit_bars_of_any_hue_are_usable_and_heart_marks_preference(self):
        hsv = np.zeros((720, 1280, 3), np.uint8)
        for x, hue, light in ((73, 22, 248), (137, 132, 246), (200, 110, 245), (263, 22, 82)):
            hsv[618:620, x - 20:x + 20] = (hue, 120, light)
        hsv[575:587, 121:134] = (0, 144, 255)
        self.assertEqual(tiles(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)),
                         (Tile(73, False, True), Tile(137, True, True), Tile(200, False, True)))
        # The heart colour is the preference signal: move it onto the blue bar.
        hsv[575:587, 121:134] = 0
        hsv[575:587, 184:197] = (0, 144, 255)
        self.assertEqual(tiles(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)),
                         (Tile(73, False, True), Tile(137, False, True), Tile(200, True, True)))

    def test_shop_offer_uses_wanted_names_and_never_quality_colours(self):
        labels = ["内幕交换", A, "古董币:2010", "已拥有:0", "单价:2000", "数量:1", "合计:2000", "购买"]
        words = Words([(text, 1100, 650) for text in labels])
        self.assertEqual(GiftReader._shop(words, (A,)),
                         Page("offer", button=(1100, 650), item=A, price=2000, balance=2010, stock=0))
        # A colour label neither validates nor invalidates an offer any more.
        with_colour = Words([(text, 1100, 650) for text in labels + ["金色", "紫色"]])
        self.assertEqual(GiftReader._shop(with_colour, (A,)).item, A)
        # An offer for a gift the runner does not want is not mistaken for one.
        self.assertIsNone(GiftReader._shop(words, (B,)))
        for bad in ("数量:2", "合计:4000", "古董币:2010"):
            broken = [text for text in labels if text != bad]
            if bad not in labels:
                broken.append(bad)
            self.assertIsNone(GiftReader._shop(Words([(text, 1100, 650) for text in broken]), (A,)))
        listing = Words([(text, 1100, 650) for text in ("内幕交换", A, "其他东西")])
        self.assertEqual(GiftReader._shop(listing, (A,)), Page("listing", tiles=((A, (1100, 650)),)))


class ProfileOcrReader(GiftReader):
    """A scripted OCR result for profile page logic; no engine is involved."""

    def __init__(self, tokens, *, fallback=(), level=1):
        self.tokens = tuple(tokens)
        self.fallback = tuple(fallback)
        self.level = level
        self.wanted = ()

    def words(self, image, x, y, right, bottom, threshold=.83, scale=1.0):
        if (x, y, right, bottom) == (0, 0, 1280, 720):
            return list(self.tokens if threshold >= self.PROFILE_STRICT_THRESHOLD else self.fallback)
        if x == 410 and y == 194 and right == 501 and bottom == 278:
            return [] if self.level is None else [(str(self.level), 51, 40)]
        return []


def profile_tokens(*, main="咯噔队长", header="咯瞪队长", level_label="默契等级", gift="赠礼"):
    tokens = []
    if main:
        tokens.append((main, 270, 216))
    if header:
        tokens.append((header, 125, 52))
    if level_label:
        tokens.append((level_label, 454, 182))
    if gift:
        tokens.append((gift, 562, 162))
    return tokens


class TestGiftProfileRecognition(TestCase):
    def test_small_header_shape_confusion_does_not_veto_confirmed_main_name(self):
        reader = ProfileOcrReader(profile_tokens(main="咯噔队长", header="咯瞪队长"))
        self.assertEqual(reader.read(None), Page("profile", "咯噔队长", 1))

    def test_header_plainly_naming_another_partner_still_rejects_profile(self):
        reader = ProfileOcrReader(profile_tokens(main="咯噔队长", header="阿芙"))
        self.assertIsNone(reader.read(None))

    def test_missing_main_name_is_not_replaced_by_the_corner_header(self):
        reader = ProfileOcrReader(profile_tokens(main=None, header="咯噔队长"))
        self.assertIsNone(reader.read(None))

    def test_missing_level_or_level_label_rejects_profile(self):
        self.assertIsNone(ProfileOcrReader(profile_tokens(), level=None).read(None))
        self.assertIsNone(ProfileOcrReader(profile_tokens(level_label=None)).read(None))

    def test_gift_context_is_still_required_below_max_level(self):
        self.assertIsNone(ProfileOcrReader(profile_tokens(gift=None), level=1).read(None))
        self.assertEqual(ProfileOcrReader(profile_tokens(gift=None, header="咯噔队长"), level=10).read(None),
                         Page("profile", "咯噔队长", 10))


class TestGiftFlow(TestCase):
    def test_owned_liked_gifts_are_sent_by_rule_and_receipt_is_checked(self):
        world = FakeGiftWorld([person(A_FU, [tile(73, A, liked=True, owned=2), tile(137, B, liked=False, owned=2)],
                                         shared=12)])
        result = world.runner.run(config())
        self.assertTrue(result.success, result.report)
        self.assertEqual(world.sent, [(A_FU, A, 2)])
        self.assertEqual(world.people[0]["shared"], 10)
        self.assertEqual(world.buys, [])
        self.assertFalse(world.ledger.snapshot().blocked)
        self.assertEqual(world.runner.sent, 2)
        self.assertEqual(world.runner.pending, "")
        self.assertEqual(world.place, "world")
        self.assertTrue(result.returned_home)

    def test_shortfall_buys_same_kind_twice_when_cheaper_basket_wins(self):
        people = [person(A_FU, [tile(73, A, liked=True, owned=1)], shared=12)]
        goods = [{"name": A, "price": 800, "owned": 1, "point": (370, 270)},
                 {"name": B, "price": 900, "owned": 0, "point": (500, 270)}]
        world = FakeGiftWorld(people, goods, coins=5000)
        result = world.runner.run(config(**{gift_rules.BUY: True, gift_rules.RESERVE: 1500,
                                            gift_rules.LIMIT: 1850}))
        self.assertTrue(result.success, result.report)
        # Owned A is sent first, then two more A units are bought and sent.
        self.assertEqual(world.sent, [(A_FU, A, 1), (A_FU, A, 2)])
        self.assertEqual(world.buys, [(A, 800), (A, 800)])
        self.assertEqual(world.coins, 5000 - 1600)
        self.assertEqual(world.people[0]["shared"], 9)
        self.assertEqual(world.runner.spent, 1600)
        # reserve 1500 still holds, and both purchases were individually settled.
        self.assertGreaterEqual(world.coins, 1500)
        self.assertFalse(world.ledger.snapshot().blocked)

    def test_two_partners_each_send_their_own_liked_kind(self):
        people = [person(A_FU, [tile(73, A, liked=True, owned=1)], shared=12),
                  person(FA_SO, [tile(73, B, liked=True, owned=1)], shared=12)]
        goods = [{"name": A, "price": 1000, "owned": 1, "point": (370, 270)},
                 {"name": B, "price": 900, "owned": 0, "point": (500, 270)},
                 {"name": C, "price": 10, "owned": 0, "point": (630, 270)}]
        world = FakeGiftWorld(people, goods, coins=5000)
        result = world.runner.run(config(**{gift_rules.BUY: True, gift_rules.ONLY: [],
                                            gift_rules.PEOPLE: 2, gift_rules.EACH: 1}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(world.sent, [(A_FU, A, 1), (FA_SO, B, 1)])
        self.assertEqual(world.buys, [])
        self.assertEqual(world.coins, 5000)
        self.assertEqual(world.runner.spent, 0)
        self.assertEqual([p["shared"] for p in world.people], [10, 10])
        self.assertEqual(world.runner.shared_left, 10)
        self.assertFalse(world.ledger.snapshot().blocked)

    def test_budget_too_small_for_any_buy_falls_back_to_unliked_only_when_allowed(self):
        people = [person(A_FU, [tile(73, A, liked=True, owned=1), tile(137, C, liked=False, owned=3)], shared=12)]
        goods = [{"name": A, "price": 1000, "owned": 1, "point": (370, 270)}]
        world = FakeGiftWorld(people, goods, coins=1200)
        result = world.runner.run(config(**{gift_rules.LIKE_ONLY: False, gift_rules.BUY: True,
                                            gift_rules.RESERVE: 500}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(world.sent, [(A_FU, A, 1), (A_FU, C, 2)])
        self.assertEqual(world.buys, [])
        self.assertGreaterEqual(world.coins, 500)
        # Same budget with the default liked-only rule sends the liked one only.
        people = [person(A_FU, [tile(73, A, liked=True, owned=1), tile(137, C, liked=False, owned=3)], shared=12)]
        strict = FakeGiftWorld(people, goods, coins=1200)
        result = strict.runner.run(config(**{gift_rules.LIKE_ONLY: True, gift_rules.BUY: True,
                                             gift_rules.RESERVE: 500}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(strict.sent, [(A_FU, A, 1)])
        self.assertEqual(strict.runner.short, True)
        self.assertEqual(strict.buys, [])

    def test_purchase_without_receipt_stays_pending_and_is_not_retried(self):
        people = [person(A_FU, [tile(73, A, liked=True, owned=1)], shared=12)]
        goods = [{"name": A, "price": 500, "owned": 1, "point": (370, 270)}]
        world = FakeGiftWorld(people, goods, coins=4000)
        world.ignore_buy_once = True
        first = world.runner.run(config(**{gift_rules.BUY: True}))
        self.assertEqual(first.status, "blocked")
        self.assertFalse(first.success)
        self.assertEqual(world.sent, [(A_FU, A, 1)])
        self.assertEqual(len(world.buys), 0)
        self.assertTrue(world.runner.pending)
        records = world.ledger.snapshot().blocking_for(GIFT_GROUP)
        self.assertEqual([(r["id"], r["kind"]) for r in records], [(world.runner.pending.strip(), "gift_purchase")])
        clicks_before = len(world.actions)
        second = world.runner.run(config(**{gift_rules.BUY: True}))
        self.assertEqual(second.status, "blocked")
        self.assertEqual(len(world.actions), clicks_before)  # fail closed before any input
        self.assertEqual(world.sent, [(A_FU, A, 1)])
        self.assertEqual(len(world.buys), 0)

    def test_gift_without_receipt_stays_pending_and_is_not_sent_again(self):
        world = FakeGiftWorld([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
        world.ignore_send_once = True
        first = world.runner.run(config())
        self.assertEqual(first.status, "blocked")
        self.assertEqual(world.sent, [])
        self.assertEqual(world.people[0]["received"], 0)
        self.assertEqual(world.actions.count(GIFT_BUTTON), 1)
        self.assertEqual(world.place, "world")
        self.assertTrue(first.returned_home)
        record_id = world.runner.pending.strip()
        self.assertTrue(record_id)
        self.assertEqual([(r["id"], r["kind"]) for r in world.ledger.snapshot().blocking_for(GIFT_GROUP)],
                         [(record_id, "partner_gift")])
        clicks_before = len(world.actions)
        second = world.runner.run(config())
        self.assertEqual(second.status, "blocked")
        self.assertEqual(len(world.actions), clicks_before)
        self.assertEqual(world.sent, [])


class TestGiftCleanup(TestCase):
    def test_profile_timeout_leaves_the_open_profile_and_keeps_original_reason(self):
        class UnreadableProfile(FakeGiftWorld):
            def read(self, frame=None, wanted=None):
                if self.place == "profile":
                    return None
                return super().read(frame, wanted)

        world = UnreadableProfile([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
        result = world.runner.run(config())
        self.assertEqual(result.status, "blocked")
        self.assertFalse(result.success)
        self.assertEqual(result.reasons["gifts"],
                         "未能核实页面或结果（profile / locked），已停止。")
        self.assertEqual(world.place, "menu")
        self.assertTrue(result.returned_home)
        self.assertEqual(world.actions[-1], "esc")
        self.assertEqual(world.sent, [])
        self.assertEqual(world.buys, [])
        self.assertEqual(world.runner.pending, "")
        self.assertFalse(any("清场未确认" in note for note in result.notes))

    def test_cleanup_failure_is_noted_without_replacing_the_original_error(self):
        class StuckWrongVisitor(FakeGiftWorld):
            def read(self, frame=None, wanted=None):
                page = super().read(frame, wanted)
                if self.place == "visitor":
                    return Page("visitor", FA_SO, self.people[0]["level"], button=(970, 475))
                return page

            def _do_click(self, x, y):
                if self.place == "visitor":
                    return
                super()._do_click(x, y)

        world = StuckWrongVisitor([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
        result = world.runner.run(config())
        original = "访客页面与同谋档案不一致，已停止。"
        self.assertEqual(result.status, "blocked")
        self.assertFalse(result.success)
        self.assertEqual(result.reasons["gifts"], original)
        self.assertFalse(result.returned_home)
        self.assertEqual(world.place, "visitor")
        self.assertTrue(any("清场未确认" in note for note in result.notes), result.notes)
        self.assertIn(original, result.report)
        self.assertIn("清场未确认", result.report)
        self.assertEqual(world.sent, [])
        self.assertEqual(world.buys, [])
        self.assertEqual(world.runner.pending, "")
        self.assertFalse(world.ledger.snapshot().blocked)

    def test_cleanup_does_not_confirm_home_from_a_stale_observation(self):
        world = FakeGiftWorld([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)],
                              start="world")
        runner = world.runner

        def unreadable():
            raise RewardsError("清场时未能确认当前页面。")

        original_recover = runner._recover_home
        before_cleanup = []

        def recover():
            before_cleanup.append(len(world.actions))
            return original_recover()

        runner._observe_current = unreadable
        runner._recover_home = recover
        result = world.runner.run(config())
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.success)
        self.assertEqual(world.place, "world")
        self.assertFalse(result.returned_home)
        self.assertTrue(any("清场未确认" in note for note in result.notes), result.notes)
        self.assertEqual(len(before_cleanup), 1)
        self.assertEqual(len(world.actions), before_cleanup[0])

    def test_stop_and_foreground_loss_do_not_spend_or_leave_pending(self):
        class StopAfterRoster(FakeGiftWorld):
            def _do_click(self, x, y):
                super()._do_click(x, y)
                if (x, y) == SW:
                    self.stop_now = True
            stop_now = False

            def stopped(self):
                return self.stop_now

        world = StopAfterRoster([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
        result = world.runner.run(config())
        self.assertEqual(result.status, "stopped")
        self.assertFalse(result.success)
        self.assertEqual(world.sent, [])
        self.assertEqual(world.runner.pending, "")
        self.assertFalse(world.ledger.snapshot().blocking_for(GIFT_GROUP))
        self.assertNotIn(CLICK_BAG, world.actions)

        class LoseFocus(FakeGiftWorld):
            def _do_click(self, x, y):
                super()._do_click(x, y)
                if (x, y) == CLICK_BAG:
                    self.focus = False
            focus = True

            def foreground(self):
                return self.focus

        world = LoseFocus([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
        result = world.runner.run(config())
        self.assertEqual(result.status, "stopped")
        self.assertEqual(world.sent, [])
        self.assertEqual(world.runner.pending, "")
        self.assertFalse(world.ledger.snapshot().blocking_for(GIFT_GROUP))
        self.assertEqual(world.actions[-1], CLICK_BAG)

    def test_disabled_read_only_and_invalid_config_send_nothing(self):
        for patch, status in (({gift_rules.ENABLED: False}, "not_applicable"),
                              ({"read_only": True}, "not_applicable"),
                              ({gift_rules.PEOPLE: 9}, "blocked")):
            world = FakeGiftWorld([person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12)])
            result = world.runner.run(config(**patch))
            self.assertEqual(result.status, status, result.report)
            self.assertFalse(result.success)
            self.assertEqual(world.actions, [])

    def test_order_people_quota_and_skip_choose_who_is_served(self):
        def people():
            return [person(A_FU, [tile(73, A, liked=True, owned=2)], shared=12),
                    person(FA_SO, [tile(73, B, liked=True, owned=2)], shared=12)]
        world_who = FakeGiftWorld(people(), coins=5000)
        result = world_who.runner.run(config(**{gift_rules.ONLY: [], gift_rules.PEOPLE: 1,
                                                gift_rules.ORDER: [FA_SO]}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(world_who.sent, [(FA_SO, B, 2)])
        self.assertEqual(world_who.people[0]["received"], 0)
        self.assertEqual(world_who.people[1]["received"], 2)  # only two owned liked, no budget problem

        world_skip = FakeGiftWorld(people(), coins=5000)
        result = world_skip.runner.run(config(**{gift_rules.ONLY: [], gift_rules.PEOPLE: 2,
                                                 gift_rules.SKIP: [FA_SO], gift_rules.ORDER: [FA_SO, A_FU]}))
        self.assertTrue(result.success, result.report)
        self.assertTrue(all(n == A_FU for n, _, _ in world_skip.sent))
        self.assertEqual(world_skip.people[1]["received"], 0)
        self.assertFalse(any("默契已满级" in n for n in world_skip.runner.report.notes))

    def test_shared_counter_bounds_the_walk(self):
        world = FakeGiftWorld([person(A_FU, [tile(73, A, liked=True, owned=3)], shared=1)], coins=5000)
        result = world.runner.run(config())
        self.assertTrue(result.success, result.report)
        self.assertEqual(world.sent, [(A_FU, A, 1)])
        self.assertEqual(world.people[0]["shared"], 0)
        self.assertEqual(world.runner.shared_left, 0)
        self.assertEqual(world.people[0]["received"], 1)
        self.assertEqual(len(world.buys), 0)

    def test_roster_walk_recovers_order_from_a_middle_slot(self):
        ku = "库拉蒂"
        world = FakeGiftWorld([
            person(A_FU, [tile(73, A, liked=True, owned=1)], shared=12),
            person(FA_SO, [tile(73, C, liked=True, owned=1)], shared=12),
            person(ku, [tile(73, B, liked=True, owned=1)], shared=12),
        ], coins=5000, open_index=2)
        result = world.runner.run(config(**{gift_rules.ONLY: [], gift_rules.PEOPLE: 1,
                                            gift_rules.EACH: 1}))
        self.assertTrue(result.success, result.report)
        # Roster order starts at 阿芙 even though the panel opened on the last slot.
        self.assertEqual(world.sent, [(A_FU, A, 1)])
        self.assertEqual([p["received"] for p in world.people], [1, 0, 0])
        self.assertFalse(world.ledger.snapshot().blocked)

    def test_shared_reading_of_four_limits_two_partners_and_zero_blocks_all(self):
        def people(shared):
            return [person(A_FU, [tile(73, A, liked=True, owned=3)], shared=shared),
                    person(FA_SO, [tile(73, B, liked=True, owned=3)], shared=shared)]

        world = FakeGiftWorld(people(4), coins=5000)
        result = world.runner.run(config(**{gift_rules.ONLY: [], gift_rules.PEOPLE: 2,
                                            gift_rules.EACH: 3}))
        self.assertTrue(result.success, result.report)
        # Shared 4 leaves three gifts for the first partner and just one for the next.
        self.assertEqual(world.sent, [(A_FU, A, 3), (FA_SO, B, 1)])
        self.assertEqual([p["shared"] for p in world.people], [0, 0])
        self.assertEqual([p["received"] for p in world.people], [3, 1])
        self.assertEqual(world.runner.shared_left, 0)

        nobody = FakeGiftWorld(people(0), coins=5000)
        result = nobody.runner.run(config(**{gift_rules.ONLY: [], gift_rules.PEOPLE: 2,
                                             gift_rules.EACH: 3}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(nobody.sent, [])
        self.assertEqual(nobody.runner.shared_left, 0)
        self.assertTrue(any("今日全员赠礼次数已用尽" in note for note in result.notes))

    def test_two_partners_buy_their_own_different_liked_kinds(self):
        people = [person(A_FU, [tile(73, A, liked=True, owned=1)], shared=12),
                  person(FA_SO, [tile(73, B, liked=True, owned=1)], shared=12)]
        goods = [{"name": A, "price": 1000, "owned": 1, "point": (370, 270)},
                 {"name": B, "price": 900, "owned": 0, "point": (500, 270)},
                 {"name": C, "price": 10, "owned": 0, "point": (630, 270)}]
        world = FakeGiftWorld(people, goods, coins=5000)
        result = world.runner.run(config(**{gift_rules.BUY: True, gift_rules.ONLY: [],
                                            gift_rules.PEOPLE: 2}))
        self.assertTrue(result.success, result.report)
        self.assertEqual(world.sent, [(A_FU, A, 1), (A_FU, A, 2), (FA_SO, B, 1), (FA_SO, B, 2)])
        self.assertEqual(world.buys, [(A, 1000), (A, 1000), (B, 900), (B, 900)])
        self.assertEqual(world.coins, 5000 - 3800)
        self.assertEqual(world.runner.spent, 3800)
        self.assertEqual([p["shared"] for p in world.people], [6, 6])
        self.assertEqual([p["received"] for p in world.people], [3, 3])
        self.assertFalse(world.ledger.snapshot().blocked)
