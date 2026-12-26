"""Offline tests for the pure partner-gift decision layer and its migrations.

No game window, input, ledger or filesystem access is involved.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from itertools import product
from random import Random
from unittest import TestCase

from src import gift_rules as rules
from src.gift_rules import (
    DAILY_LIMIT,
    DAILY_SHARED_LIMIT,
    DAILY_DEFAULT_ORDER,
    DEFAULTS,
    DESCRIPTIONS,
    FIELD_KEYS,
    GIFT_BACKUP_KEY,
    GIFT_ORDER_VERSION,
    GIFT_RULES_VERSION,
    GIFT_RULES_VERSION_KEY,
    GIFT_STEP_ID,
    LEGACY_DEFAULT_DAILY_ORDER,
    LEGACY_PLAN_KEY,
    LEGACY_PROGRESS_KEY,
    LEGACY_SWITCH_KEY,
    MAX_COINS,
    MAX_LEVEL,
    MAX_PEOPLE,
    NAMES,
    PREFER_AFFINITY,
    PREFER_CHEAP,
    DailyOrderMigration,
    DailySelection,
    GiftCard,
    GiftConfig,
    GiftConfigMigration,
    GiftPick,
    Good,
    LegacyGiftScan,
    MarkerSummary,
    PurchaseMarker,
    PurchaseOrder,
    PurchasePlan,
    Recipient,
    RecipientDecision,
    alike,
    allow_unliked_gifts,
    budget,
    choose_gifts,
    confirmed_marker,
    default_gift_config,
    failed_marker,
    marker_stock,
    migrate_daily_order,
    migrate_gift_config,
    new_install_daily_order,
    normalize_config,
    normalize_gift_config,
    pending_marker,
    plain,
    plan_purchase,
    plan_purchase_for,
    place_gifts_before_footprint,
    purchase,
    purchase_blocked,
    purchase_budget,
    scan_legacy_gift_config,
    select_recipients,
    service_need,
    summarize_purchase_markers,
    visit_block_reason,
    who,
)


# ---------------------------------------------------------------------------
# Settings schema and normalization
# ---------------------------------------------------------------------------


class GiftConfigSchemaTests(TestCase):
    def test_defaults_are_the_documented_ones(self):
        self.assertEqual(
            GiftConfig(),
            GiftConfig(
                enabled=False,
                people_per_day=1,
                items_per_person=3,
                only=(),
                skip=(),
                like_only=True,
                buy_missing=True,
                preference=PREFER_AFFINITY,
                coin_reserve=0,
                coin_limit=0,
                order=(),
            ),
        )
        self.assertFalse(GiftConfig().enabled)
        self.assertEqual(GiftConfig().preference, "affinity")
        self.assertEqual((DAILY_LIMIT, MAX_PEOPLE, DAILY_SHARED_LIMIT, MAX_LEVEL),
                         (3, 4, 12, 10))
        self.assertEqual(MAX_COINS, 9_999_999)

    def test_fresh_default_dict_has_every_schema_key(self):
        defaults = default_gift_config()
        self.assertEqual(set(defaults), set(FIELD_KEYS.values()))
        self.assertEqual(defaults, DEFAULTS)
        self.assertIsNot(defaults, DEFAULTS)
        self.assertIs(defaults[FIELD_KEYS["enabled"]], False)
        self.assertEqual(len(defaults), 11)
        self.assertEqual(defaults[FIELD_KEYS["people_per_day"]], 1)
        self.assertEqual(defaults[FIELD_KEYS["items_per_person"]], 3)
        self.assertEqual(defaults[FIELD_KEYS["only"]], [])
        self.assertEqual(defaults[FIELD_KEYS["skip"]], [])
        self.assertIs(defaults[FIELD_KEYS["like_only"]], True)
        self.assertIs(defaults[FIELD_KEYS["buy_missing"]], True)
        self.assertEqual(defaults[FIELD_KEYS["preference"]], "affinity")
        self.assertEqual(defaults[FIELD_KEYS["coin_reserve"]], 0)
        self.assertEqual(defaults[FIELD_KEYS["coin_limit"]], 0)
        self.assertEqual(defaults[FIELD_KEYS["order"]], [])
        # Callers get a fresh dict, so mutating one never changes DEFAULTS.
        defaults[FIELD_KEYS["only"]].append("someone")
        self.assertEqual(DEFAULTS[FIELD_KEYS["only"]], [])

    def test_every_field_has_help_text(self):
        self.assertEqual(set(DESCRIPTIONS), set(FIELD_KEYS.values()))
        self.assertTrue(all(text.strip() for text in DESCRIPTIONS.values()))

    def test_defaults_alone_normalize_with_gift_off(self):
        plan = normalize_config({})
        self.assertEqual(plan, GiftConfig())
        self.assertEqual(plan, GiftConfig())
        self.assertFalse(plan.enabled)
        self.assertEqual(normalize_config(default_gift_config()), GiftConfig())
        self.assertEqual(normalize_config(None), None)
        self.assertEqual(normalize_config([]), None)
        self.assertIs(normalize_gift_config, normalize_config)

    def test_schema_keys_and_field_names_are_both_accepted(self):
        from_keys = normalize_config(
            {
                FIELD_KEYS["enabled"]: True,
                FIELD_KEYS["people_per_day"]: 2,
                FIELD_KEYS["items_per_person"]: 2,
                FIELD_KEYS["only"]: ["阿芙", "库拉蒂"],
                FIELD_KEYS["skip"]: ["梭闪"],
                FIELD_KEYS["like_only"]: False,
                FIELD_KEYS["buy_missing"]: False,
                FIELD_KEYS["preference"]: "cheap",
                FIELD_KEYS["coin_reserve"]: 4500,
                FIELD_KEYS["coin_limit"]: 20000,
                FIELD_KEYS["order"]: ["库拉蒂"],
            }
        )
        from_fields = normalize_config(
            {
                "enabled": True,
                "people_per_day": 2,
                "items_per_person": 2,
                "only": ("阿芙", "库拉蒂"),
                "skip": ("梭闪",),
                "like_only": False,
                "buy_missing": False,
                "preference": "cheap",
                "coin_reserve": 4500,
                "coin_limit": 20000,
                "order": ("库拉蒂",),
            }
        )
        expected = GiftConfig(
            enabled=True,
            people_per_day=2,
            items_per_person=2,
            only=("阿芙", "库拉蒂"),
            skip=("梭闪",),
            like_only=False,
            buy_missing=False,
            preference="cheap",
            coin_reserve=4500,
            coin_limit=20000,
            order=("库拉蒂",),
        )
        self.assertEqual(from_keys, expected)
        self.assertEqual(from_fields, expected)

    def test_canonical_key_wins_over_field_alias(self):
        plan = normalize_config({"enabled": False, FIELD_KEYS["enabled"]: True})
        self.assertEqual(plan, GiftConfig(enabled=True))

    def test_preference_aliases_canonicalized(self):
        for raw in ("affinity", "best", "like", "liked", "like_first", "liked_first", "affinity_first"):
            self.assertEqual(normalize_config({"preference": raw}).preference, PREFER_AFFINITY)
        for raw in ("cheap", "cheaper", "cheapest", "cheap_first", "cheaper_first"):
            self.assertEqual(normalize_config({"preference": raw}).preference, PREFER_CHEAP)
        for raw in ("", None, "expensive-random", "like-more"):
            self.assertIsNone(normalize_config({"preference": raw}))

    def test_numeric_bounds(self):
        self.assertEqual(normalize_config({"people_per_day": 4}).people_per_day, 4)
        self.assertEqual(normalize_config({"people_per_day": 1}).people_per_day, 1)
        self.assertIsNone(normalize_config({"people_per_day": 0}))
        self.assertIsNone(normalize_config({"people_per_day": 5}))
        self.assertEqual(normalize_config({"items_per_person": 1}).items_per_person, 1)
        self.assertEqual(normalize_config({"items_per_person": 3}).items_per_person, 3)
        self.assertIsNone(normalize_config({"items_per_person": 0}))
        self.assertIsNone(normalize_config({"items_per_person": 4}))
        self.assertEqual(normalize_config({"coin_reserve": MAX_COINS}).coin_reserve, MAX_COINS)
        self.assertIsNone(normalize_config({"coin_reserve": -1}))
        self.assertIsNone(normalize_config({"coin_reserve": MAX_COINS + 1}))
        self.assertEqual(normalize_config({"coin_limit": 0}).coin_limit, 0)
        self.assertEqual(normalize_config({"coin_limit": MAX_COINS}).coin_limit, MAX_COINS)
        self.assertIsNone(normalize_config({"coin_limit": -1}))
        self.assertIsNone(normalize_config({"coin_limit": MAX_COINS + 1}))

    def test_bools_must_be_real_booleans(self):
        for field in ("enabled", "like_only", "buy_missing"):
            self.assertIsNone(normalize_config({field: 1}))
            self.assertIsNone(normalize_config({field: 0}))
            self.assertIsNone(normalize_config({field: "true"}))
            self.assertIsNone(normalize_config({field: "false"}))
            self.assertIsNone(normalize_config({field: None}))
        self.assertIs(normalize_config({"enabled": True}).enabled, True)
        self.assertIs(normalize_config({"like_only": False}).like_only, False)
        self.assertIs(normalize_config({"buy_missing": False}).buy_missing, False)

    def test_ints_must_be_real_ints(self):
        for field in ("people_per_day", "items_per_person", "coin_reserve", "coin_limit"):
            for bad in (True, False, 1.0, "2", None):
                self.assertIsNone(normalize_config({field: bad}), (field, bad))

    def test_name_lists_are_tuples_of_stripped_strings(self):
        plan = normalize_config({"only": [" 阿芙 ", "「库拉蒂」", ""], "skip": [], "order": ["梭闪"]})
        self.assertEqual(plan.only, ("阿芙", "「库拉蒂」"))
        self.assertEqual(plan.skip, ())
        self.assertEqual(plan.order, ("梭闪",))
        for field in ("only", "skip", "order"):
            for bad in ("阿芙", None, 3, ["阿芙", None], ["阿芙", 5], {"阿芙": True}):
                self.assertIsNone(normalize_config({field: bad}), (field, bad))

    def test_blank_name_entries_are_dropped_and_non_strings_rejected(self):
        for field in ("only", "skip", "order"):
            self.assertEqual(getattr(normalize_config({field: ["", "  ", "阿芙"]}), field), ("阿芙",))
            self.assertEqual(getattr(normalize_config({field: ["", "  "]}), field), ())
            self.assertIsNone(normalize_config({field: [None]}), field)
            # Icon-only readings survive normalization but resolve to nobody.
            self.assertEqual(getattr(normalize_config({field: ["「」"]}), field), ("「」",))

    def test_one_invalid_field_rejects_whole_config(self):
        good = default_gift_config()
        good[FIELD_KEYS["enabled"]] = True
        good[FIELD_KEYS["items_per_person"]] = 9
        self.assertIsNone(normalize_config(good))
        # A rejected config must never fall back to "enabled".
        self.assertNotEqual(normalize_config(good), GiftConfig(enabled=True))

    def test_normalized_config_is_frozen(self):
        plan = normalize_config({})
        with self.assertRaises(FrozenInstanceError):
            plan.enabled = True  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Character and gift name matching
# ---------------------------------------------------------------------------


class NameMatchingTests(TestCase):
    def test_plain_keeps_cjk_ascii_letters_digits_only(self):
        self.assertEqual(plain("「阿芙」·A-1_2！"), "阿芙A12")
        self.assertEqual(plain("  大耳兔 奶糖★ "), "大耳兔奶糖")
        self.assertEqual(plain("永生花束（金）"), "永生花束金")
        self.assertEqual(plain(None), "")
        self.assertEqual(plain("！！！"), "")
        self.assertEqual(plain(123), "123")

    def test_plain_drops_fullwidth_and_whitespace(self):
        self.assertEqual(plain("Ｇｏｏｄ ４"), "")  # full-width letters are not ASCII
        self.assertEqual(plain("Good 4"), "Good4")

    def test_who_resolves_known_names_exactly(self):
        self.assertEqual(who("阿芙"), "阿芙")
        self.assertEqual(who("「阿芙」"), "阿芙")
        self.assertEqual(who(" 馨西亚二世 "), "馨西亚二世")
        self.assertEqual(who("★阿芙❤"), "阿芙")
        self.assertEqual(who("阿芙·芙"), "阿芙")
        self.assertEqual(len(NAMES), 19)
        self.assertEqual(len(set(NAMES)), len(NAMES))

    def test_who_tolerates_one_misread_character_on_long_names(self):
        self.assertEqual(who("咯噔队长的啊"), "咯噔队长")
        self.assertEqual(who("馨西亚二士"), "馨西亚二世")
        # Two-character names share too little text for fuzzy matching.
        self.assertEqual(who("阿苻"), "阿苻")
        self.assertEqual(who("库拉缔"), "库拉缔")

    def test_who_returns_cleaned_text_for_unknown_or_empty(self):
        self.assertEqual(who("新来的伙伴！"), "新来的伙伴")
        self.assertEqual(who("路人甲"), "路人甲")
        self.assertIsNone(who(""))
        self.assertIsNone(who("「」"))
        self.assertIsNone(who(None))

    def test_who_ambiguous_or_multi_name_reading_keeps_cleaned_text(self):
        self.assertEqual(who("阿芙和库拉蒂"), "阿芙和库拉蒂")
        self.assertEqual(who("完全无关的一串字"), "完全无关的一串字")

    def test_who_custom_known_list(self):
        self.assertEqual(who("新来的伙伴", known=("新来的伙伴", "阿芙")), "新来的伙伴")
        self.assertEqual(who("阿芙", known=("新来的伙伴",)), "阿芙")

    def test_alike_tolerates_misreads_but_separates_distinct_names(self):
        self.assertTrue(alike("大耳兔奶糖", "大耳兔奶糖"))
        self.assertTrue(alike("大耳兔奶糖", "大耳兔奶塘"))
        self.assertTrue(alike("「永生花束」", "永生花束"))
        self.assertTrue(alike("永生花束", "永生花東"))
        self.assertFalse(alike("大耳兔奶糖", "大耳兔"))
        self.assertFalse(alike("永生花束", "魔术扑克"))
        self.assertFalse(alike("", ""))
        self.assertFalse(alike(None, "永生花束"))
        self.assertFalse(alike("阿芙", "库拉蒂"))


# ---------------------------------------------------------------------------
# Daily recipient selection
# ---------------------------------------------------------------------------


class DailySelectionTests(TestCase):
    ROSTER = [
        Recipient("阿芙"),
        Recipient("库拉蒂"),
        Recipient("梭闪"),
        Recipient("古科"),
    ]

    def test_roster_order_and_people_quota(self):
        config = GiftConfig(people_per_day=2, items_per_person=1)
        result = select_recipients(self.ROSTER, config)
        self.assertIsInstance(result, DailySelection)
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("阿芙", "serve", 1), ("库拉蒂", "serve", 1)],
        )
        self.assertEqual(result.served, 2)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 2)
        self.assertEqual(result.stop_reason, "")
        self.assertEqual([d.name for d in result.to_serve], ["阿芙", "库拉蒂"])
        self.assertEqual([d.name for d in result.to_visit], ["阿芙", "库拉蒂"])
        self.assertEqual(result.skipped, ())

    def test_people_quota_1_by_default(self):
        result = select_recipients(self.ROSTER, GiftConfig(items_per_person=1))
        self.assertEqual([d.name for d in result.to_serve], ["阿芙"])
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 1)
        self.assertEqual(result.served, 1)

    def test_two_partners_with_three_each_share_twelve_gift_daily_allowance(self):
        # Two people x three gifts each must both be served: the shared pool
        # is 12, not the per-partner limit of three.
        result = select_recipients(
            [Recipient("阿芙"), Recipient("库拉蒂")],
            GiftConfig(people_per_day=2, items_per_person=3),
        )
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("阿芙", "serve", 3), ("库拉蒂", "serve", 3)],
        )
        self.assertEqual(result.served, 2)
        self.assertEqual(result.shared_left, 6)
        self.assertEqual(result.stop_reason, "")

    def test_four_partners_can_exhaust_shared_daily_limit(self):
        result = select_recipients(self.ROSTER, GiftConfig(people_per_day=4))
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("阿芙", "serve", 3), ("库拉蒂", "serve", 3),
             ("梭闪", "serve", 3), ("古科", "serve", 3)],
        )
        self.assertEqual(result.shared_left, 0)
        self.assertEqual(result.served, MAX_PEOPLE)
        self.assertEqual(result.stop_reason, "")

    def test_shared_limit_stops_before_third_partner(self):
        roster = [Recipient("阿芙"), Recipient("库拉蒂"), Recipient("梭闪")]
        # Ten of the twelve shared gifts are already spent: only two remain.
        result = select_recipients(
            roster, GiftConfig(people_per_day=3, items_per_person=1),
            sent_today=10,
        )
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("阿芙", "serve", 1), ("库拉蒂", "serve", 1)],
        )
        self.assertEqual(result.shared_left, 0)
        self.assertEqual(result.served, 2)

    def test_shared_limit_exhausted_before_start(self):
        result = select_recipients(self.ROSTER, GiftConfig(), sent_today=12)
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("阿芙", "stop", "shared_exhausted")],
        )
        self.assertEqual(result.served, 0)
        self.assertEqual(result.shared_left, 0)
        self.assertEqual(result.stop_reason, "shared_exhausted")
        self.assertEqual(result.to_serve, ())

    def test_sent_today_is_clamped_both_ways(self):
        self.assertEqual(select_recipients([], GiftConfig(), sent_today=-4).shared_left,
                         DAILY_SHARED_LIMIT)
        self.assertEqual(select_recipients([], GiftConfig(), sent_today=11).shared_left, 1)
        self.assertEqual(select_recipients([], GiftConfig(), sent_today=12).shared_left, 0)
        self.assertEqual(select_recipients([], GiftConfig(), sent_today=99).shared_left, 0)

    def test_manual_gifts_already_received_reduce_or_skip(self):
        roster = [
            Recipient("阿芙", received_today=2),
            Recipient("库拉蒂", received_today=3),
            Recipient("梭闪"),
        ]
        result = select_recipients(roster, GiftConfig(people_per_day=2, items_per_person=3))
        self.assertEqual(
            [(d.name, d.action, d.reason, d.want, d.received_today) for d in result.decisions],
            [
                ("阿芙", "serve", "", 1, 2),
                ("库拉蒂", "complete", "already_done", 0, 3),
            ],
        )
        self.assertEqual(result.served, 2)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 1)
        self.assertEqual([d.name for d in result.to_serve], ["阿芙"])
        self.assertEqual([d.name for d in result.to_visit], ["阿芙", "库拉蒂"])

    def test_complete_partner_consumes_people_slot(self):
        roster = [Recipient("库拉蒂", received_today=3), Recipient("阿芙")]
        result = select_recipients(roster, GiftConfig(people_per_day=1, items_per_person=3))
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("库拉蒂", "complete", "already_done")],
        )
        self.assertEqual(result.served, 1)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT)

    def test_partial_serving_when_shared_limit_is_short(self):
        result = select_recipients(self.ROSTER, GiftConfig(items_per_person=3), sent_today=10)
        self.assertEqual(
            [(d.name, d.action, d.reason, d.want) for d in result.decisions],
            [("阿芙", "serve", "partial", 2)],
        )
        self.assertEqual(result.shared_left, 0)

    def test_over_received_recipient_is_complete_not_negative(self):
        recipient = Recipient("阿芙", received_today=9)
        self.assertEqual(service_need(GiftConfig(items_per_person=3), recipient), 0)
        result = select_recipients([recipient], GiftConfig())
        self.assertEqual(result.decisions[0].action, "complete")

    def test_service_need_counts_already_sent(self):
        config = GiftConfig(items_per_person=3)
        self.assertEqual(service_need(config, Recipient("a", received_today=0)), 3)
        self.assertEqual(service_need(config, Recipient("a", received_today=1)), 2)
        self.assertEqual(service_need(config, Recipient("a", received_today=2)), 1)
        self.assertEqual(service_need(config, Recipient("a", received_today=3)), 0)
        self.assertEqual(service_need(config, Recipient("a", received_today=7)), 0)
        one = GiftConfig(items_per_person=1)
        self.assertEqual(service_need(one, Recipient("a", received_today=0)), 1)
        self.assertEqual(service_need(one, Recipient("a", received_today=1)), 0)

    def test_only_list_replaces_roster_and_ignores_people_quota(self):
        config = GiftConfig(
            people_per_day=1, items_per_person=1, only=("梭闪", "阿芙")
        )
        result = select_recipients(self.ROSTER, config)
        self.assertEqual([d.name for d in result.to_serve], ["梭闪", "阿芙"])
        self.assertEqual(result.served, 2)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 2)

    def test_only_list_with_three_each_uses_shared_budget_across_partners(self):
        config = GiftConfig(only=("梭闪", "阿芙"), items_per_person=3)
        result = select_recipients(self.ROSTER, config)
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("梭闪", "serve", 3), ("阿芙", "serve", 3)],
        )
        self.assertEqual(result.shared_left, 6)

    def test_only_list_stops_at_shared_limit_before_fifth_partner(self):
        roster = self.ROSTER + [Recipient("边沁")]
        config = GiftConfig(
            only=("阿芙", "库拉蒂", "梭闪", "古科", "边沁"),
            items_per_person=3,
        )
        result = select_recipients(roster, config)
        self.assertEqual(
            [(d.name, d.action, d.want) for d in result.decisions],
            [("阿芙", "serve", 3), ("库拉蒂", "serve", 3),
             ("梭闪", "serve", 3), ("古科", "serve", 3)],
        )
        self.assertEqual(result.shared_left, 0)
        self.assertEqual(result.served, MAX_PEOPLE)

    def test_only_list_exhausted_before_start_reports_stop(self):
        result = select_recipients(
            self.ROSTER, GiftConfig(only=("阿芙", "库拉蒂")), sent_today=12,
        )
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("阿芙", "stop", "shared_exhausted")],
        )
        self.assertEqual(result.shared_left, 0)
        self.assertEqual(result.served, 0)

    def test_only_target_missing_from_roster_is_reported(self):
        config = GiftConfig(items_per_person=1, only=("阿芙", "新人", "库拉蒂"), skip=("库拉蒂",))
        result = select_recipients(self.ROSTER, config)
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("阿芙", "serve", ""), ("新人", "skip", "missing")],
        )
        self.assertEqual(result.served, 1)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 1)

    def test_skip_list_removes_from_roster_and_only(self):
        result = select_recipients(
            self.ROSTER,
            GiftConfig(items_per_person=1, only=("阿芙", "库拉蒂", "梭闪"), skip=("库拉蒂",)),
        )
        self.assertEqual([d.name for d in result.to_serve], ["阿芙", "梭闪"])
        result_roster = select_recipients(self.ROSTER, GiftConfig(skip=("阿芙",), items_per_person=1))
        self.assertEqual([d.name for d in result_roster.to_serve], ["库拉蒂"])

    def test_order_list_moves_named_recipients_to_front_only(self):
        config = GiftConfig(
            people_per_day=2, items_per_person=1, order=("古科", "阿芙", "不存在的人")
        )
        result = select_recipients(self.ROSTER, config)
        self.assertEqual([d.name for d in result.to_serve], ["古科", "阿芙"])
        self.assertEqual(result.served, 2)

    def test_order_is_ignored_when_only_is_set_but_still_prioritizes(self):
        config = GiftConfig(
            items_per_person=1, only=("阿芙", "库拉蒂"), order=("库拉蒂",)
        )
        result = select_recipients(self.ROSTER, config)
        self.assertEqual([d.name for d in result.to_serve], ["库拉蒂", "阿芙"])

    def test_order_does_not_override_skip(self):
        config = GiftConfig(items_per_person=1, skip=("古科",), order=("古科",))
        result = select_recipients(self.ROSTER, config)
        self.assertEqual([d.name for d in result.to_serve], ["阿芙"])
        # Skipped names are filtered out of the walk rather than reported as skips.
        self.assertEqual([d.name for d in result.decisions], ["阿芙"])
        self.assertEqual(result.skipped, ())

    def test_decorated_names_in_config_match_roster(self):
        config = GiftConfig(items_per_person=1, only=("「阿芙」",), order=("库拉蒂",))
        result = select_recipients(self.ROSTER, config)
        self.assertEqual([(d.name, d.action) for d in result.decisions], [("阿芙", "serve")])

    def test_misread_long_roster_name_is_resolved_for_identity(self):
        roster = [Recipient("馨西亚二士"), Recipient("阿芙")]
        result = select_recipients(roster, GiftConfig(items_per_person=1, order=("馨西亚二世",)))
        self.assertEqual([(d.name, d.action) for d in result.decisions], [("馨西亚二世", "serve")])

    def test_max_level_no_progress_no_affinity_skip_without_using_quota(self):
        roster = [
            Recipient("阿芙", level=MAX_LEVEL),
            Recipient("库拉蒂", level=11),
            Recipient("梭闪", level=None),
            Recipient("古科", has_affinity=False),
            Recipient("边沁", level=MAX_LEVEL - 1),
        ]
        config = GiftConfig(people_per_day=1, items_per_person=1)
        result = select_recipients(roster, config)
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [
                ("阿芙", "skip", "max_level"),
                ("库拉蒂", "skip", "max_level"),
                ("梭闪", "skip", "no_progress"),
                ("古科", "skip", "no_affinity"),
                ("边沁", "serve", ""),
            ],
        )
        self.assertEqual(result.served, 1)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 1)
        self.assertEqual(len(result.skipped), 4)

    def test_missing_gift_heart_is_skipped_unless_buying(self):
        roster = [Recipient("阿芙", other_owned=True), Recipient("库拉蒂", liked_owned=True)]
        config = GiftConfig(people_per_day=1, items_per_person=1, buy_missing=False)
        result = select_recipients(roster, config, buying=False)
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("阿芙", "skip", "no_gift"), ("库拉蒂", "serve", "")],
        )
        self.assertEqual(result.served, 1)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT - 1)

    def test_missing_gift_skipped_when_purchase_cannot_fill(self):
        result = select_recipients(
            self.ROSTER,
            GiftConfig(people_per_day=1, items_per_person=1, buy_missing=True),
            buying=False,
        )
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [
                ("阿芙", "skip", "no_gift"),
                ("库拉蒂", "skip", "no_gift"),
                ("梭闪", "skip", "no_gift"),
                ("古科", "skip", "no_gift"),
            ],
        )
        self.assertEqual(result.served, 0)

    def test_buy_missing_off_never_visits_for_purchase(self):
        result = select_recipients(
            [Recipient("阿芙")],
            GiftConfig(people_per_day=1, items_per_person=1, buy_missing=False),
            buying=True,
        )
        self.assertEqual([(d.action, d.reason) for d in result.decisions], [("skip", "no_gift")])

    def test_buy_missing_on_defers_to_buying_flag(self):
        config = GiftConfig(people_per_day=1, items_per_person=1)
        result = select_recipients([Recipient("阿芙")], config, buying=True)
        self.assertEqual([(d.action, d.want) for d in result.decisions], [("serve", 1)])

    def test_unliked_owned_gift_usable_only_when_like_only_off(self):
        roster = [Recipient("阿芙", other_owned=True)]
        on = GiftConfig(people_per_day=1, items_per_person=1, like_only=True, buy_missing=False)
        off = GiftConfig(people_per_day=1, items_per_person=1, like_only=False, buy_missing=False)
        self.assertEqual(
            [(d.action, d.reason) for d in select_recipients(roster, on, buying=False).decisions],
            [("skip", "no_gift")],
        )
        self.assertEqual(
            [(d.action, d.want) for d in select_recipients(roster, off, buying=False).decisions],
            [("serve", 1)],
        )

    def test_no_owned_gift_can_still_be_bought_when_like_only_off(self):
        roster = [Recipient("阿芙")]
        config = GiftConfig(people_per_day=1, items_per_person=1, like_only=False, buy_missing=True)
        self.assertEqual(
            [(d.action, d.want) for d in select_recipients(roster, config, buying=True).decisions],
            [("serve", 1)],
        )
        self.assertEqual(
            [(d.action, d.reason) for d in select_recipients(roster, config, buying=False).decisions],
            [("skip", "no_gift")],
        )

    def test_liked_owned_gift_serves_even_without_buying(self):
        recipient = Recipient("阿芙", liked_owned=True)
        self.assertIsNone(visit_block_reason(recipient, GiftConfig(buy_missing=False), buying=False))
        self.assertIsNone(visit_block_reason(recipient, GiftConfig(), buying=False))

    def test_visit_block_reason_ordering_level_before_affinity_and_gift(self):
        config = GiftConfig(buy_missing=False)
        self.assertEqual(visit_block_reason(Recipient("a", level=MAX_LEVEL, has_affinity=False), config), "max_level")
        self.assertEqual(visit_block_reason(Recipient("a", level=None, has_affinity=False), config), "no_progress")
        self.assertEqual(visit_block_reason(Recipient("a", has_affinity=False), config), "no_affinity")
        self.assertEqual(visit_block_reason(Recipient("a", level=MAX_LEVEL - 1), config), "no_gift")
        self.assertIsNone(visit_block_reason(Recipient("a", level=0, liked_owned=True), config))

    def test_empty_roster(self):
        result = select_recipients([], GiftConfig(only=("阿芙",)))
        self.assertEqual(
            [(d.name, d.action, d.reason) for d in result.decisions],
            [("阿芙", "skip", "missing")],
        )
        self.assertEqual(result.served, 0)
        self.assertEqual(result.shared_left, DAILY_SHARED_LIMIT)
        empty = select_recipients([], GiftConfig())
        self.assertEqual(empty.decisions, ())
        self.assertEqual(empty.to_serve, ())
        self.assertEqual(empty.stop_reason, "")


# ---------------------------------------------------------------------------
# Gift card choice and fallback
# ---------------------------------------------------------------------------


class GiftChoiceTests(TestCase):
    CARDS = [
        GiftCard("甲", liked=True, owned=2),
        GiftCard("乙", liked=False, owned=2),
        GiftCard("丙", liked=True, owned=1, usable=False),
        GiftCard("丁", liked=False, owned=1),
    ]

    def picks(self, cards, want, **kwargs):
        return [(pick.name, pick.count, pick.liked) for pick in choose_gifts(cards, want, **kwargs)]

    def test_liked_only_by_default_and_stops_when_liked_exhausted(self):
        self.assertEqual(self.picks(self.CARDS, 3), [("甲", 2, True)])
        self.assertEqual(self.picks(self.CARDS, 2), [("甲", 2, True)])
        self.assertEqual(self.picks(self.CARDS, 1), [("甲", 1, True)])

    def test_unusable_and_empty_cards_are_ignored(self):
        cards = [
            GiftCard("坏的", liked=True, owned=5, usable=False),
            GiftCard("空的", liked=True, owned=0),
            GiftCard("负的", liked=False, owned=-2, usable=True),
            GiftCard("好的", liked=True, owned=1),
        ]
        self.assertEqual(self.picks(cards, 3), [("好的", 1, True)])
        self.assertEqual(self.picks(cards, 3, allow_unliked=True), [("好的", 1, True)])

    def test_allow_unliked_fills_gap_with_other_gifts(self):
        self.assertEqual(
            self.picks(self.CARDS, 3, allow_unliked=True),
            [("甲", 2, True), ("乙", 1, False)],
        )
        self.assertEqual(
            self.picks(self.CARDS, 4, allow_unliked=True),
            [("甲", 2, True), ("乙", 2, False)],
        )
        self.assertEqual(
            self.picks(self.CARDS, 7, allow_unliked=True),
            [("甲", 2, True), ("乙", 2, False), ("丁", 1, False)],
        )

    def test_liked_cards_always_come_before_unliked_even_if_listed_later(self):
        cards = [
            GiftCard("普通", liked=False, owned=3),
            GiftCard("喜欢一", liked=True, owned=1),
            GiftCard("喜欢二", liked=True, owned=1),
        ]
        self.assertEqual(
            self.picks(cards, 3, allow_unliked=True),
            [("喜欢一", 1, True), ("喜欢二", 1, True), ("普通", 1, False)],
        )
        self.assertEqual(
            self.picks(cards, 4, allow_unliked=True),
            [("喜欢一", 1, True), ("喜欢二", 1, True), ("普通", 2, False)],
        )

    def test_nonsense_want_gives_no_picks(self):
        self.assertEqual(choose_gifts(self.CARDS, 0), ())
        self.assertEqual(choose_gifts(self.CARDS, -3), ())
        self.assertEqual(self.picks([], 3, allow_unliked=True), [])
        self.assertEqual(self.picks(self.CARDS, True), [("甲", 1, True)])  # bool behaves as 1

    def test_unliked_gate_waits_for_purchase_pass(self):
        self.assertFalse(allow_unliked_gifts(GiftConfig(like_only=True)))
        self.assertFalse(allow_unliked_gifts(GiftConfig(like_only=True), buying=False))
        config = GiftConfig(like_only=False)
        self.assertTrue(allow_unliked_gifts(config, buying=False))
        self.assertFalse(allow_unliked_gifts(config, buying=True))
        self.assertIsInstance(choose_gifts(self.CARDS, 1)[0], GiftPick)
        with self.assertRaises(FrozenInstanceError):
            choose_gifts(self.CARDS, 1)[0].count = 9  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Coin budget and purchase planning
# ---------------------------------------------------------------------------


GOODS = [
    Good("永生花束", 10000),
    Good("大耳兔奶糖", 2000),
    Good("魔术扑克", 2000),
]
LIKED = ("永生花束", "大耳兔奶糖")


def _orders(plan: PurchasePlan) -> list[tuple[str, int]]:
    return [(order.good.name, order.count) for order in plan.orders]


def _buy(liked, goods, need, money, preference=PREFER_AFFINITY):
    plan = plan_purchase(liked, goods, need, money, preference)
    return _orders(plan), plan


class BudgetTests(TestCase):
    def test_reserve_is_a_balance_floor(self):
        self.assertEqual(budget(99999, 0, 0, 0), 99999)
        self.assertEqual(budget(99999, 1000, 0, 0), 98999)
        self.assertEqual(budget(99999, 0, 0, 5000), 99999)
        self.assertEqual(budget(99999, 1000, 0, 5000), 98999)
        self.assertEqual(budget(500, 1000, 0), 0)
        self.assertEqual(budget(1000, 1000, 0), 0)

    def test_limit_zero_means_unlimited(self):
        self.assertEqual(budget(10_000_000, 0, 0, 0), 10_000_000)
        self.assertEqual(budget(10_000_000, 0, 0, 9_999_999), 10_000_000)

    def test_limit_caps_run_spending(self):
        self.assertEqual(budget(99999, 0, 30000, 0), 30000)
        self.assertEqual(budget(99999, 1000, 30000, 0), 30000)
        self.assertEqual(budget(99999, 0, 30000, 5000), 25000)
        self.assertEqual(budget(99999, 0, 30000, 50000), 0)
        self.assertEqual(budget(99999, 1000, 30000, 1000), 29000)

    def test_limit_does_not_expand_a_small_balance(self):
        self.assertEqual(budget(5000, 0, 30000, 0), 5000)
        self.assertEqual(budget(5000, 1000, 30000, 0), 4000)

    def test_fractional_inputs_follow_real_money_calculations(self):
        self.assertEqual(budget(10_000_000, 0, 30000, 0), 30000)
        self.assertEqual(budget(2.5, 0, 0, 0), 2.5)
        self.assertEqual(budget(100, 0, 10.5, 0), 10.5)


class PurchasePlanTests(TestCase):
    def test_enough_money_buys_by_preference(self):
        self.assertEqual(_buy(LIKED, GOODS, 3, 99999)[0], [("永生花束", 3)])
        self.assertEqual(_buy(LIKED, GOODS, 3, 99999, PREFER_CHEAP)[0], [("大耳兔奶糖", 3)])
        self.assertEqual(_buy(LIKED, GOODS, 1, 99999)[0], [("永生花束", 1)])
        self.assertEqual(_buy(LIKED, GOODS, 1, 99999, PREFER_CHEAP)[0], [("大耳兔奶糖", 1)])

    def test_preference_spends_more_for_affinity_and_less_for_cheap(self):
        goods = GOODS + [Good("巧克力", 3000)]
        liked = LIKED + ("魔术扑克", "巧克力")
        affinity_orders, affinity = _buy(liked, goods, 3, 16000, PREFER_AFFINITY)
        self.assertEqual(affinity_orders, [("永生花束", 1), ("巧克力", 2)])
        self.assertEqual((affinity.total, affinity.cost, affinity.short), (3, 16000, False))
        cheap_orders, cheap = _buy(liked, goods, 3, 16000, PREFER_CHEAP)
        self.assertEqual(cheap_orders, [("魔术扑克", 3)])
        self.assertEqual((cheap.total, cheap.cost, cheap.short), (3, 6000, False))
        # Preference changes how the same basket size is priced, not its size.
        self.assertEqual(affinity.total, cheap.total)

    def test_short_budget_fills_maximum_count_before_caring_about_cost(self):
        cases = [
            (5000, PREFER_AFFINITY, [("大耳兔奶糖", 2)], 2, 4000, True),
            (5000, PREFER_CHEAP, [("大耳兔奶糖", 2)], 2, 4000, True),
            (15000, PREFER_AFFINITY, [("永生花束", 1), ("大耳兔奶糖", 2)], 3, 14000, False),
            (15000, PREFER_CHEAP, [("大耳兔奶糖", 3)], 3, 6000, False),
            (10000, PREFER_AFFINITY, [("大耳兔奶糖", 3)], 3, 6000, False),
            (6000, PREFER_AFFINITY, [("大耳兔奶糖", 3)], 3, 6000, False),
            (4000, PREFER_AFFINITY, [("大耳兔奶糖", 2)], 2, 4000, True),
        ]
        for money, preference, orders, total, cost, short in cases:
            with self.subTest(money=money, preference=preference):
                plan = plan_purchase(LIKED, GOODS, 3, money, preference)
                self.assertEqual(_orders(plan), orders)
                self.assertEqual(plan.total, total)
                self.assertEqual(plan.cost, cost)
                self.assertIs(plan.short, short)
                self.assertEqual(plan.need, 3)
                self.assertEqual(plan.money, money)
                self.assertEqual(plan.preference, preference)

    def test_buys_only_liked_goods_that_are_missing(self):
        self.assertEqual(purchase(LIKED, GOODS, 0, 99999), ())
        self.assertEqual(purchase(("没得卖",), GOODS, 3, 99999), ())
        # 魔术扑克 is in the shop but not on the liked list, so it is not bought.
        self.assertEqual(purchase(LIKED, GOODS, 1, 1999, PREFER_CHEAP), ())
        self.assertEqual(purchase(LIKED, GOODS, 1, 3000, PREFER_CHEAP)[0].good.name, "大耳兔奶糖")
        plan = plan_purchase(LIKED, GOODS, 3, 0)
        self.assertEqual(plan.orders, ())
        self.assertTrue(plan.short)
        self.assertEqual(purchase(LIKED, GOODS, 3, 1000), ())

    def test_misread_liked_name_still_matches_the_offer(self):
        plan = plan_purchase(("永生花東",), GOODS, 1, 20000)
        self.assertEqual(_orders(plan), [("永生花束", 1)])
        plan = plan_purchase("大耳兔奶塘", GOODS, 1, 9999, "cheap")
        self.assertEqual(_orders(plan), [("大耳兔奶糖", 1)])

    def test_need_more_than_stock_is_short_but_buys_all_available(self):
        goods = [Good("永生花束", 10000, stock=1), Good("大耳兔奶糖", 2000, stock=None)]
        plan = plan_purchase(LIKED, goods, 3, 99999, PREFER_AFFINITY)
        self.assertEqual(_orders(plan), [("永生花束", 1), ("大耳兔奶糖", 2)])
        self.assertEqual((plan.total, plan.cost, plan.short), (3, 14000, False))
        limited = plan_purchase(LIKED, goods, 1, 99999, PREFER_CHEAP)
        self.assertEqual(_orders(limited), [("大耳兔奶糖", 1)])
        shop = [Good("永生花束", 10000, stock=0), Good("大耳兔奶糖", 2000, stock=None)]
        self.assertEqual(_orders(plan_purchase(LIKED, shop, 3, 99999)), [("大耳兔奶糖", 3)])
        scarce_goods = [Good("永生花束", 10000, stock=1), Good("大耳兔奶糖", 2000, stock=1)]
        scarce = plan_purchase(LIKED, scarce_goods, 3, 99999)
        self.assertEqual(_orders(scarce), [("永生花束", 1), ("大耳兔奶糖", 1)])
        self.assertEqual((scarce.total, scarce.cost, scarce.short), (2, 12000, True))

    def test_short_plan_reports_honest_total_and_cost(self):
        plan = plan_purchase(LIKED, GOODS, 3, 5000)
        self.assertEqual((plan.need, plan.money, plan.total, plan.cost), (3, 5000, 2, 4000))
        self.assertIs(plan.short, True)
        self.assertEqual(len(plan.orders), 1)
        self.assertIsInstance(plan.orders[0], PurchaseOrder)
        self.assertIs(plan.orders[0].good, GOODS[1])

    def test_invalid_prices_and_bad_offers_are_skipped(self):
        goods = [
            Good("永生花束", 0),
            Good("大耳兔奶糖", -2000),
            Good("魔术扑克", 2000),
        ]
        plan = plan_purchase(LIKED, goods, 3, 99999)
        self.assertEqual(plan.orders, ())
        self.assertTrue(plan.short)
        self.assertEqual(budget, rules.budget)

    def test_money_and_need_zero_semantics(self):
        plan = plan_purchase(("永生",), [], 0, 0)
        self.assertEqual((plan.orders, plan.need, plan.money, plan.total, plan.cost, plan.short), ((), 0, 0, 0, 0, False))
        plan = plan_purchase(LIKED, GOODS, -2, -50)
        self.assertEqual((plan.orders, plan.need, plan.money, plan.total, plan.short), ((), 0, 0, 0, False))
        plan = plan_purchase(LIKED, GOODS, 3, -50)
        self.assertEqual((plan.orders, plan.need, plan.money, plan.total, plan.short), ((), 3, 0, 0, True))
        plan = plan_purchase(LIKED, GOODS, 1, 2000, PREFER_CHEAP)
        self.assertEqual((_orders(plan), plan.total, plan.cost, plan.short), ([("大耳兔奶糖", 1)], 1, 2000, False))
        plan = plan_purchase(LIKED, GOODS, 1, 1999, PREFER_CHEAP)
        self.assertEqual((plan.orders, plan.total, plan.short), ((), 0, True))

    def test_bad_argument_types_are_rejected(self):
        with self.assertRaises(TypeError):
            plan_purchase(LIKED, GOODS, 1.5, 1000)
        with self.assertRaises(TypeError):
            plan_purchase(LIKED, GOODS, True, 1000)
        with self.assertRaises(ValueError):
            plan_purchase(LIKED, GOODS, 1, 1000, "unknown")
        with self.assertRaises(ValueError):
            plan_purchase(LIKED, GOODS, 0, 0, "")

    def test_equal_count_equal_cost_tie_is_deterministic(self):
        goods = [Good("甲", 1000), Good("乙", 1000)]
        for preference in (PREFER_AFFINITY, PREFER_CHEAP):
            plan = plan_purchase(("甲", "乙"), goods, 2, 5000, preference)
            self.assertEqual(_orders(plan), [("乙", 2)])
            self.assertEqual((plan.total, plan.cost, plan.short), (2, 2000, False))

    def test_one_kind_appears_only_once_and_in_shop_order(self):
        goods = [Good("大耳兔奶糖", 2000), Good("永生花束", 10000)]
        plan = plan_purchase(LIKED, goods, 3, 16000)
        self.assertEqual(_orders(plan), [("大耳兔奶糖", 2), ("永生花束", 1)])
        names = [order.good.name for order in plan.orders]
        self.assertEqual(len(names), len(set(names)))

    def test_purchase_shortcut_matches_full_plan(self):
        for preference in (PREFER_AFFINITY, PREFER_CHEAP):
            for money in (0, 1999, 2000, 4000, 5000, 6000, 10000, 15000, 99999):
                plan = plan_purchase(LIKED, GOODS, 3, money, preference)
                self.assertEqual(purchase(LIKED, GOODS, 3, money, preference), plan.orders)

    def test_config_budget_reserve_limit_and_preference(self):
        config = GiftConfig(coin_reserve=45000, coin_limit=20000, preference=PREFER_CHEAP)
        self.assertEqual(purchase_budget(config, 100000, spent=12000), 8000)
        plan = plan_purchase_for(config, LIKED, GOODS, 3, 100000, spent=12000)
        self.assertEqual(_orders(plan), [("大耳兔奶糖", 3)])
        self.assertEqual((plan.money, plan.cost, plan.total, plan.short), (8000, 6000, 3, False))
        self.assertEqual(plan.preference, PREFER_CHEAP)
        self.assertFalse(plan.short)
        default = GiftConfig()
        self.assertEqual(purchase_budget(default, 50000, spent=99999), 50000)
        plan = plan_purchase_for(default, LIKED, GOODS, 3, 50000, spent=99999)
        self.assertEqual(_orders(plan), [("永生花束", 3)])
        self.assertEqual((plan.money, plan.cost, plan.total, plan.short), (50000, 30000, 3, False))
        capped = GiftConfig(coin_limit=3000, preference=PREFER_CHEAP)
        plan = plan_purchase_for(capped, LIKED, GOODS, 3, 99999)
        self.assertEqual(_orders(plan), [("大耳兔奶糖", 1)])
        self.assertEqual((plan.money, plan.cost, plan.total, plan.short), (3000, 2000, 1, True))

    def test_dp_matches_exhaustive_search_on_random_small_shops(self):
        rng = Random(20261225)
        names = ["甲礼", "乙礼", "丙礼", "丁礼"]
        for trial in range(120):
            pool = names[: rng.randint(1, 4)]
            goods = [
                Good(name, rng.choice([500, 1000, 2000, 3000]), rng.choice([None, 1, 2, 3]))
                for name in pool
            ]
            liked = tuple(name for name in pool if rng.random() < 0.75) or (pool[0],)
            need = rng.randint(0, 4)
            money = rng.choice([0, 1000, 2500, 4000, 6000, 9000, 15000])
            preference = rng.choice([PREFER_AFFINITY, PREFER_CHEAP])
            plan = plan_purchase(liked, goods, need, money, preference)

            options = []
            for good in goods:
                valid = good.name in liked and good.price > 0 and (good.stock is None or good.stock > 0)
                cap = 0 if not valid else (need if good.stock is None else min(need, good.stock))
                options.append(cap)

            best = None
            for counts in product(*(range(cap + 1) for cap in options)):
                total = sum(counts)
                if total == 0 or total > need:
                    continue
                cost = sum(count * good.price for count, good in zip(counts, goods))
                if cost > money:
                    continue
                signed = cost if preference == PREFER_AFFINITY else -cost
                key = (total, signed, tuple(-count for count in counts))
                if best is None or key > best[0]:
                    best = (key, counts, cost)

            if best is None:
                self.assertEqual(plan.orders, (), trial)
                self.assertEqual((plan.total, plan.cost, plan.short), (0, 0, need > 0), trial)
                continue
            _, counts, cost = best
            expected = [(good.name, count) for good, count in zip(goods, counts) if count > 0]
            self.assertEqual(_orders(plan), expected, trial)
            self.assertEqual(plan.total, sum(counts), trial)
            self.assertEqual(plan.cost, cost, trial)
            self.assertEqual(plan.short, sum(counts) < need, trial)


# ---------------------------------------------------------------------------
# Pending / failed / confirmed purchase markers
# ---------------------------------------------------------------------------


class PurchaseMarkerTests(TestCase):
    def test_markers_require_known_state_positive_count_and_name(self):
        self.assertEqual(PurchaseMarker("永生花束").state, "pending")
        self.assertEqual(PurchaseMarker("永生花束").count, 1)
        for state in ("pending", "failed", "confirmed"):
            self.assertEqual(PurchaseMarker("永生花束", state).state, state)
        for state in ("", "done", "PENDING", None, "unknown"):
            with self.assertRaises(ValueError):
                PurchaseMarker("永生花束", state)  # type: ignore[arg-type]
        for count in (0, -1, True, 1.0, None, "1"):
            with self.assertRaises(ValueError):
                PurchaseMarker("永生花束", "pending", count)  # type: ignore[arg-type]
        for gift in ("", "  ", "！！！", None):
            with self.assertRaises(ValueError):
                PurchaseMarker(gift)  # type: ignore[arg-type]
        marker = PurchaseMarker("永生花束", "pending", 2, "阿芙", "ref-1", "maybe spent")
        self.assertEqual(
            (marker.gift, marker.state, marker.count, marker.recipient, marker.reference, marker.note),
            ("永生花束", "pending", 2, "阿芙", "ref-1", "maybe spent"),
        )

    def test_constructors_set_state(self):
        self.assertEqual(pending_marker("永生花束", 2).state, "pending")
        self.assertEqual(failed_marker("永生花束", 2).state, "failed")
        self.assertEqual(confirmed_marker("永生花束", 2).state, "confirmed")
        self.assertEqual(confirmed_marker("永生花束", 2, recipient="阿芙", reference="r", note="n").count, 2)
        self.assertEqual(pending_marker(" 永生花束 ").count, 1)

    def test_pending_blocks_purchases_and_is_attention(self):
        marker = pending_marker("永生花束", 2, recipient="阿芙")
        self.assertTrue(purchase_blocked([marker]))
        summary = summarize_purchase_markers([marker], gift="永生花束", need=3)
        self.assertIsInstance(summary, MarkerSummary)
        self.assertTrue(summary.blocked)
        self.assertEqual((summary.owned, summary.missing), (0, 3))
        self.assertEqual((summary.pending_count, summary.failed_count), (1, 0))
        self.assertEqual(summary.attention, (marker,))

    def test_pending_does_not_count_as_stock_even_with_base_owned(self):
        summary = summarize_purchase_markers(
            [pending_marker("永生花束", 5), failed_marker("永生花束", 2)],
            gift="永生花束", base_owned=1, need=3,
        )
        self.assertEqual((summary.owned, summary.missing), (1, 2))
        self.assertEqual((summary.pending_count, summary.failed_count), (1, 1))
        self.assertEqual(len(summary.attention), 2)
        self.assertTrue(summary.blocked)

    def test_failed_does_not_block_retry_and_shows_in_attention(self):
        marker = failed_marker("永生花束", 4)
        self.assertFalse(purchase_blocked([marker]))
        summary = summarize_purchase_markers([marker], gift="永生花束", need=3)
        self.assertFalse(summary.blocked)
        self.assertEqual((summary.owned, summary.missing, summary.pending_count, summary.failed_count), (0, 3, 0, 1))
        self.assertEqual(summary.attention, (marker,))

    def test_empty_markers_do_not_block(self):
        self.assertFalse(purchase_blocked([]))
        summary = summarize_purchase_markers([], gift="永生花束", base_owned=1, need=3)
        self.assertFalse(summary.blocked)
        self.assertEqual((summary.owned, summary.missing), (1, 2))
        self.assertEqual(summary.attention, ())

    def test_confirmed_adds_stock_and_reduces_missing_only_for_confirmed(self):
        markers = [confirmed_marker("永生花束", 2), failed_marker("永生花束", 1), pending_marker("永生花束", 9)]
        self.assertEqual(marker_stock(markers), 2)
        self.assertEqual(marker_stock(markers, "永生花束"), 2)
        summary = summarize_purchase_markers(markers, gift="永生花束", base_owned=0, need=3)
        self.assertEqual((summary.owned, summary.missing), (2, 1))
        self.assertTrue(summary.blocked)
        self.assertEqual((summary.pending_count, summary.failed_count), (1, 1))

    def test_only_confirmed_reduces_missing(self):
        summary = summarize_purchase_markers(
            [confirmed_marker("永生花束", 3)], gift="永生花束", base_owned=0, need=3
        )
        self.assertFalse(summary.blocked)
        self.assertEqual((summary.owned, summary.missing), (3, 0))

    def test_stock_is_matched_by_cleaned_gift_name(self):
        markers = [confirmed_marker("「永生花束」", 1), confirmed_marker("大耳兔奶糖", 2)]
        self.assertEqual(marker_stock(markers), 3)
        self.assertEqual(marker_stock(markers, "永生花束"), 1)
        self.assertEqual(marker_stock(markers, "大耳兔奶糖★"), 2)
        self.assertEqual(marker_stock(markers, "魔术扑克"), 0)
        # Fuzzy readings are for offer matching, not for counting markers as stock.
        self.assertEqual(marker_stock(markers, "永生花東"), 0)

    def test_gift_filter_separates_stock_counts_but_blocking_is_global(self):
        markers = [
            pending_marker("魔术扑克", 1),
            confirmed_marker("永生花束", 1),
            confirmed_marker("大耳兔奶糖", 2),
            failed_marker("大耳兔奶糖", 1),
        ]
        flower = summarize_purchase_markers(markers, gift="永生花束", base_owned=0, need=3, )
        self.assertTrue(flower.blocked)
        self.assertEqual((flower.owned, flower.missing, flower.pending_count, flower.failed_count), (1, 2, 0, 0))
        self.assertEqual(flower.attention, ())
        candy = summarize_purchase_markers(markers, gift="大耳兔奶糖", base_owned=1, need=3)
        self.assertTrue(candy.blocked)
        self.assertEqual((candy.owned, candy.missing, candy.pending_count, candy.failed_count), (3, 0, 0, 1))
        self.assertEqual([m.gift for m in candy.attention], ["大耳兔奶糖"])
        everything = summarize_purchase_markers(markers, need=3)
        self.assertTrue(everything.blocked)
        self.assertEqual((everything.owned, everything.missing), (3, 0))
        self.assertEqual((everything.pending_count, everything.failed_count), (1, 1))

    def test_base_owned_never_negative_or_over_missing(self):
        summary = summarize_purchase_markers([], gift="永生花束", base_owned=-2, need=2)
        self.assertEqual((summary.owned, summary.missing), (0, 2))
        summary = summarize_purchase_markers([confirmed_marker("永生花束", 5)], gift="永生花束", base_owned=1, need=2)
        self.assertEqual((summary.owned, summary.missing), (6, 0))
        summary = summarize_purchase_markers([], gift="永生花束", need=-1)
        self.assertEqual((summary.owned, summary.missing), (0, 0))

    def test_unrecognised_external_marker_fails_closed(self):
        class LooseMarker:
            gift = "永生花束"
            state = "weird"
            count = 1

        loose = LooseMarker()
        self.assertTrue(purchase_blocked([loose]))  # type: ignore[list-item]
        summary = summarize_purchase_markers([loose], gift="永生花束", need=2)  # type: ignore[list-item]
        self.assertTrue(summary.blocked)
        self.assertEqual((summary.owned, summary.missing), (0, 2))
        self.assertEqual(summary.attention, (loose,))
        self.assertEqual((summary.pending_count, summary.failed_count), (0, 0))

    def test_markers_are_immutable(self):
        marker = confirmed_marker("永生花束", 1)
        with self.assertRaises(FrozenInstanceError):
            marker.state = "failed"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Legacy gift config migration
# ---------------------------------------------------------------------------


OLD_ROWS = [
    {"recipient": "阿芙", "allow": ["purple", "gold"], "qualities": ["gold", "blue"], "max_price": 30000},
    {"recipient": "库拉蒂", "allow": ["Gold", "purple"], "enabled": True},
]


class GiftConfigMigrationTests(TestCase):
    def test_fresh_old_default_shape_is_not_migrated(self):
        config = {
            LEGACY_PLAN_KEY: {"rows": [], "quality": [], "qualities": []},
            LEGACY_PROGRESS_KEY: {},
            LEGACY_SWITCH_KEY: False,
            "other_task_setting": 7,
        }
        result = migrate_gift_config(config)
        self.assertIsInstance(result, GiftConfigMigration)
        self.assertFalse(result.migrated)
        self.assertFalse(result.scan.detected)
        self.assertEqual(result.scan.row_count, 0)
        self.assertIsNone(result.backup)
        self.assertIs(result.enabled, False)
        self.assertNotIn(GIFT_BACKUP_KEY, result.config)
        self.assertEqual(result.version, GIFT_RULES_VERSION)
        self.assertEqual(result.config[GIFT_RULES_VERSION_KEY], GIFT_RULES_VERSION)
        self.assertEqual(result.config["other_task_setting"], 7)
        self.assertNotIn(LEGACY_PLAN_KEY, result.config)
        self.assertNotIn(LEGACY_PROGRESS_KEY, result.config)
        self.assertIs(result.config[LEGACY_SWITCH_KEY], False)
        self.assertEqual(normalize_config(result.config), GiftConfig())

    def test_old_quality_rows_are_detected_and_archived_read_only(self):
        config = {
            LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)},
            LEGACY_PROGRESS_KEY: {"阿芙": {"done": 2}},
            LEGACY_SWITCH_KEY: True,
        }
        original = deepcopy(config)
        result = migrate_gift_config(config)
        self.assertEqual(config, original)  # input never mutated
        self.assertTrue(result.migrated)
        self.assertTrue(result.scan.detected)
        self.assertTrue(result.scan.has_rows)
        self.assertTrue(result.scan.has_progress)
        self.assertTrue(result.scan.switch_on)
        self.assertEqual(result.scan.row_count, 2)
        self.assertEqual(result.scan.quality_tokens, ("blue", "purple", "gold"))
        backup = result.backup
        self.assertIsNotNone(backup)
        self.assertIs(backup["archived"], True)
        self.assertIs(backup["read_only"], True)
        self.assertEqual(backup["plan"]["rows"], OLD_ROWS)
        self.assertEqual(backup["progress"], {"阿芙": {"done": 2}})
        self.assertIs(backup["switch"], True)
        self.assertEqual(backup["quality_tokens"], ["blue", "purple", "gold"])
        self.assertEqual(result.config[GIFT_BACKUP_KEY], backup)
        # Active legacy keys are gone or off in the live config.
        self.assertNotIn(LEGACY_PLAN_KEY, result.config)
        self.assertNotIn(LEGACY_PROGRESS_KEY, result.config)
        self.assertIs(result.config[LEGACY_SWITCH_KEY], False)
        self.assertEqual(result.backup, backup)

    def test_migrated_config_stays_disabled_until_explicit_new_enable(self):
        legacy = {
            LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)},
            LEGACY_SWITCH_KEY: True,
            FIELD_KEYS["enabled"]: True,  # old-style truthy value on the same key: still explicit below
        }
        # A legacy switch never authorizes; only an explicit new-enabled True does,
        # and the archived backup / old switch are still produced.
        result = migrate_gift_config(legacy)
        self.assertTrue(result.migrated)
        self.assertIs(result.enabled, True)
        self.assertIs(result.config[FIELD_KEYS["enabled"]], True)
        self.assertIs(result.config[LEGACY_SWITCH_KEY], False)
        self.assertNotIn(LEGACY_PLAN_KEY, result.config)

        off = migrate_gift_config(
            {LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)}, LEGACY_SWITCH_KEY: True}
        )
        self.assertTrue(off.migrated)
        self.assertIs(off.enabled, False)
        self.assertIs(off.config[FIELD_KEYS["enabled"]], False)
        self.assertIs(off.config[LEGACY_SWITCH_KEY], False)

        # A non-boolean "enabled" value is not explicit authorization.
        for bad in ("true", 1, "yes"):
            bad_result = migrate_gift_config(
                {LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)}, FIELD_KEYS["enabled"]: bad}
            )
            self.assertIs(bad_result.enabled, False, bad)
            self.assertIs(bad_result.config[FIELD_KEYS["enabled"]], False)

    def test_no_arg_or_empty_config_gets_defaults(self):
        for source in ({}, {LEGACY_SWITCH_KEY: False}):
            result = migrate_gift_config(source)
            self.assertFalse(result.migrated)
            self.assertIs(result.enabled, False)
            self.assertEqual(normalize_config(result.config), GiftConfig())
        for key, value in default_gift_config().items():
            self.assertEqual(migrate_gift_config({}).config[key], value)

    def test_rows_as_bare_list_and_plain_quality_fields_are_detected(self):
        result = migrate_gift_config({LEGACY_PLAN_KEY: [{"quality": "purple"}]})
        self.assertTrue(result.scan.has_rows)
        self.assertEqual(result.scan.row_count, 1)
        self.assertEqual(result.scan.quality_tokens, ("purple",))
        result = migrate_gift_config({LEGACY_PLAN_KEY: {"rows": [], "quality": ["GOLD"]}})
        self.assertTrue(result.migrated)
        self.assertEqual(result.scan.quality_tokens, ("gold",))
        self.assertFalse(result.scan.has_rows)

    def test_quality_tokens_on_rows_and_switch_progress_each_detect(self):
        cases = [
            ({"rows": [{"allow": ["blue"]}]}, ("blue",)),
            ({"rows": [{"quality": "gold"}]}, ("gold",)),
            ({"rows": [{"qualities": "purple"}]}, ("purple",)),
            ({"rows": [{"tier": "gold", "ties": []}]}, ("gold",)),
            ({"rows": [{"tiers": ["purple", "gold"]}]}, ("purple", "gold")),
            ({"rows": [{"quality": "red"}]}, ()),
            ({"rows": [{"recipient": "阿芙"}]}, ()),
        ]
        for plan, tokens in cases:
            with self.subTest(plan=plan):
                result = migrate_gift_config({LEGACY_PLAN_KEY: plan})
                self.assertTrue(result.migrated)
                self.assertEqual(result.scan.quality_tokens, tokens)
        # Progress or a switched-on old switch alone is legacy activity.
        self.assertTrue(migrate_gift_config({LEGACY_PROGRESS_KEY: {"x": 1}}).migrated)
        self.assertTrue(scan_legacy_gift_config({LEGACY_PROGRESS_KEY: [1]}).has_progress)
        self.assertFalse(scan_legacy_gift_config({LEGACY_PROGRESS_KEY: {}}).has_progress)
        self.assertTrue(migrate_gift_config({LEGACY_SWITCH_KEY: True}).migrated)
        self.assertTrue(scan_legacy_gift_config({LEGACY_SWITCH_KEY: True}).switch_on)
        # Only a truly on switch counts as legacy activity.
        self.assertFalse(scan_legacy_gift_config({LEGACY_SWITCH_KEY: False}).detected)
        # Any non-empty legacy switch value counts as legacy activity (fail-closed).
        self.assertTrue(scan_legacy_gift_config({LEGACY_SWITCH_KEY: "false"}).detected)
        for off in (False, 0, "", None, [], {}):
            self.assertFalse(scan_legacy_gift_config({LEGACY_SWITCH_KEY: off}).detected, off)

    def test_empty_backup_placeholder_still_archives_legacy_rows(self):
        rows = deepcopy(OLD_ROWS)
        result = migrate_gift_config({
            LEGACY_PLAN_KEY: {"rows": rows},
            LEGACY_PROGRESS_KEY: {"阿芙": 2},
            LEGACY_SWITCH_KEY: True,
            GIFT_BACKUP_KEY: {},
        })
        self.assertTrue(result.migrated)
        self.assertIsNotNone(result.backup)
        self.assertIs(result.backup["archived"], True)
        self.assertEqual(result.backup["plan"]["rows"], rows)
        self.assertEqual(result.config[GIFT_BACKUP_KEY], result.backup)
        # A real existing archive stays untouched even when legacy data is
        # still present for some reason.
        keeper = {"archived": True, "plan": {"rows": [{"name": "旧档"}]}}
        preserved = migrate_gift_config({
            LEGACY_PLAN_KEY: {"rows": rows}, GIFT_BACKUP_KEY: keeper,
        })
        self.assertEqual(preserved.backup, keeper)
        self.assertEqual(preserved.config[GIFT_BACKUP_KEY], keeper)

    def test_existing_backup_is_preserved_and_not_overwritten(self):
        first = migrate_gift_config({LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)}, LEGACY_SWITCH_KEY: True})
        archived = deepcopy(first.backup)
        assert archived is not None
        second_input = deepcopy(first.config)
        second_input[LEGACY_PLAN_KEY] = {"rows": [{"recipient": "新人", "allow": ["purple"]}]}
        second = migrate_gift_config(second_input)
        self.assertEqual(second.backup, archived)
        self.assertEqual(second.config[GIFT_BACKUP_KEY], archived)
        self.assertNotIn(LEGACY_PLAN_KEY, second.config)
        self.assertTrue(second.migrated)

        # The archived copy handed to callers is decoupled from the saved one.
        second.backup["plan"]["rows"].append({"tampered": True})
        self.assertEqual(second.config[GIFT_BACKUP_KEY]["plan"]["rows"], archived["plan"]["rows"])

    def test_migration_is_idempotent_and_keeps_explicit_choice(self):
        first = migrate_gift_config(
            {
                LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)},
                LEGACY_SWITCH_KEY: True,
                FIELD_KEYS["enabled"]: True,
                FIELD_KEYS["people_per_day"]: 2,
                FIELD_KEYS["items_per_person"]: 2,
                FIELD_KEYS["only"]: ["库拉蒂"],
                FIELD_KEYS["preference"]: "cheap",
                GIFT_RULES_VERSION_KEY: 3,
            }
        )
        self.assertTrue(first.enabled)
        self.assertEqual(first.version, 3)
        self.assertEqual(first.config[FIELD_KEYS["people_per_day"]], 2)
        self.assertEqual(first.config[FIELD_KEYS["preference"]], "cheap")
        again = migrate_gift_config(first.config)
        self.assertFalse(again.migrated)
        self.assertEqual(again.config, first.config)
        self.assertEqual(again.backup, first.backup)
        self.assertEqual(again.version, 3)
        self.assertTrue(again.enabled)

    def test_aliases_move_to_canonical_keys_without_changing_values(self):
        result = migrate_gift_config(
            {
                "enabled": False,
                "people_per_day": 3,
                "items_per_person": 2,
                "only": ["阿芙"],
                "like_only": False,
                "preference": "cheap",
                "coin_reserve": 500,
                "coin_limit": 600,
                "order": ["古科"],
            }
        )
        for name, key in FIELD_KEYS.items():
            self.assertNotIn(name, result.config)
            self.assertIn(key, result.config)
        self.assertEqual(normalize_config(result.config), GiftConfig(
            enabled=False, people_per_day=3, items_per_person=2, only=("阿芙",),
            like_only=False, preference="cheap", coin_reserve=500, coin_limit=600, order=("古科",),
        ))

    def test_old_backup_mapping_is_carried_without_detection(self):
        old_backup = {"archived": True, "plan": {"rows": [{"allow": ["purple"]}]}}
        result = migrate_gift_config({GIFT_BACKUP_KEY: deepcopy(old_backup)})
        self.assertFalse(result.migrated)
        self.assertEqual(result.backup, old_backup)
        self.assertEqual(result.config[GIFT_BACKUP_KEY], old_backup)
        self.assertIs(result.enabled, False)

    def test_non_mapping_input_raises(self):
        with self.assertRaises(TypeError):
            migrate_gift_config(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Default daily order and order migration
# ---------------------------------------------------------------------------


class DailyOrderMigrationTests(TestCase):
    def test_new_install_default_puts_gift_before_roam_and_footprint(self):
        order = new_install_daily_order()
        self.assertEqual(order, list(DAILY_DEFAULT_ORDER))
        self.assertIsInstance(order, list)
        self.assertEqual(order, [
            "training", "estate", "gifts", "roam", "pass", "plan", "activity", "mail",
        ])
        self.assertNotIn("coffee_idle", order)
        self.assertLess(order.index(GIFT_STEP_ID), order.index("roam"))
        self.assertLess(order.index(GIFT_STEP_ID), order.index("footprint") if "footprint" in order else 99)
        self.assertNotIn(GIFT_STEP_ID, LEGACY_DEFAULT_DAILY_ORDER[: LEGACY_DEFAULT_DAILY_ORDER.index("roam")])
        self.assertEqual(LEGACY_DEFAULT_DAILY_ORDER[-2], GIFT_STEP_ID)
        # Every call returns an independent list.
        order.append("hack")
        self.assertEqual(new_install_daily_order(), list(DAILY_DEFAULT_ORDER))

    def test_place_gifts_before_footprint_handles_roam_and_footprint(self):
        for footprint in ("roam", "footprint"):
            moved = place_gifts_before_footprint(["training", "estate", footprint, "pass", GIFT_STEP_ID])
            self.assertEqual(moved, ("training", "estate", GIFT_STEP_ID, footprint, "pass"))
        self.assertEqual(place_gifts_before_footprint(["gifts", "roam"]), ("gifts", "roam"))
        self.assertEqual(place_gifts_before_footprint(["a", "footprint", "roam", "gifts"]), ("a", "gifts", "footprint", "roam"))
        self.assertEqual(place_gifts_before_footprint(["a", "b"]), ("a", "b", "gifts"))
        self.assertEqual(place_gifts_before_footprint(["gifts", "a"]), ("gifts", "a"))
        custom = place_gifts_before_footprint(["x", "y"], gift="note", footprint=("y",))
        self.assertEqual(custom, ("x", "note", "y"))

    def test_legacy_default_order_is_migrated_once(self):
        for legacy in (
            LEGACY_DEFAULT_DAILY_ORDER,
            tuple("footprint" if step == "roam" else step for step in LEGACY_DEFAULT_DAILY_ORDER),
        ):
            result = migrate_daily_order(list(legacy), version=0)
            expected = tuple(
                "footprint" if step == "roam" and "footprint" in legacy else step
                for step in DAILY_DEFAULT_ORDER
            )
            self.assertIsInstance(result, DailyOrderMigration)
            self.assertEqual(result.order, expected)
            self.assertTrue(result.migrated_legacy_default)
            self.assertTrue(result.changed)
            self.assertEqual(result.version, GIFT_ORDER_VERSION)
            # Second pass sees the migrated order as a custom arrangement and keeps it.
            again = migrate_daily_order(result.order, version=result.version)
            self.assertEqual(again.order, expected)
            self.assertFalse(again.changed)
            self.assertFalse(again.migrated_legacy_default)
            self.assertEqual(again.version, GIFT_ORDER_VERSION)

    def test_custom_user_order_is_preserved_exactly(self):
        custom = ("mail", "gifts", "training", "roam", "estate")
        for version in (0, 1, 6, GIFT_ORDER_VERSION, GIFT_ORDER_VERSION + 4):
            result = migrate_daily_order(custom, version=version)
            self.assertEqual(result.order, custom)
            self.assertFalse(result.changed)
            self.assertFalse(result.migrated_legacy_default)
            self.assertEqual(result.version, max(version, GIFT_ORDER_VERSION))
        legacy_shaped_random = ("mail", "training", "estate", "roam", "pass", "plan", "activity", "gifts", "coffee_idle")
        retired = migrate_daily_order(legacy_shaped_random)
        self.assertEqual(retired.order, tuple(step for step in legacy_shaped_random if step != "coffee_idle"))
        self.assertTrue(retired.changed)
        self.assertEqual(retired.version, GIFT_ORDER_VERSION)
        self.assertNotIn("coffee_idle", retired.order)

    def test_missing_order_yields_new_default(self):
        for version in (0, 6):
            result = migrate_daily_order(None, version=version)
            self.assertEqual(result.order, DAILY_DEFAULT_ORDER)
            self.assertTrue(result.changed)
            self.assertFalse(result.migrated_legacy_default)

    def test_version_marker_prevents_reapplying_legacy_default_migration(self):
        # A user on the current version may deliberately put gifts back at the end.
        current_shape = tuple(step for step in LEGACY_DEFAULT_DAILY_ORDER if step != "coffee_idle")
        result = migrate_daily_order(current_shape, version=GIFT_ORDER_VERSION)
        self.assertEqual(result.order, current_shape)
        self.assertFalse(result.changed)
        self.assertFalse(result.migrated_legacy_default)
        self.assertEqual(result.version, GIFT_ORDER_VERSION)
        missing = migrate_daily_order(None, version=GIFT_ORDER_VERSION)
        self.assertEqual(missing.order, DAILY_DEFAULT_ORDER)
        self.assertFalse(missing.changed)
        # A newer saved version stays untouched and is not lowered.
        newer = migrate_daily_order(("a", "b", "gifts"), version=GIFT_ORDER_VERSION + 1)
        self.assertEqual(newer.version, GIFT_ORDER_VERSION + 1)
        self.assertEqual(newer.order, ("a", "b", "gifts"))

    def test_malformed_version_is_treated_as_unmigrated(self):
        for version in ("bad", None, -1, ""):
            result = migrate_daily_order(LEGACY_DEFAULT_DAILY_ORDER, version=version)  # type: ignore[arg-type]
            self.assertEqual(result.order, DAILY_DEFAULT_ORDER, version)
            self.assertTrue(result.migrated_legacy_default, version)
        result = migrate_daily_order(LEGACY_DEFAULT_DAILY_ORDER, version=str(GIFT_ORDER_VERSION))
        self.assertEqual(
            result.order,
            tuple(step for step in LEGACY_DEFAULT_DAILY_ORDER if step != "coffee_idle"),
        )
        self.assertTrue(result.changed)
        self.assertFalse(result.migrated_legacy_default)

    def test_input_order_is_not_mutated(self):
        source = ["x", "roam", "y", "gifts"]
        snapshot = list(source)
        migrate_daily_order(source, version=0)
        self.assertEqual(source, snapshot)
        place_gifts_before_footprint(source)
        self.assertEqual(source, snapshot)


# ---------------------------------------------------------------------------
# Cross-cutting sanity: defaults flow through the pure layer
# ---------------------------------------------------------------------------


class DefaultFlowTests(TestCase):
    def test_default_config_schema_round_trips_into_rules(self):
        plan = normalize_config(default_gift_config())
        self.assertEqual(plan, GiftConfig())
        self.assertEqual(plan.people_per_day, 1)
        self.assertEqual(plan.items_per_person, 3)
        self.assertTrue(plan.like_only)
        self.assertTrue(plan.buy_missing)
        self.assertEqual(purchase_budget(plan, 100000), 100000)
        self.assertEqual(plan_purchase_for(plan, LIKED, GOODS, 3, 30000).cost, 30000)

    def test_old_archive_values_cannot_be_fed_back_as_new_config(self):
        legacy = {
            LEGACY_PLAN_KEY: {"rows": deepcopy(OLD_ROWS)},
            LEGACY_SWITCH_KEY: True,
        }
        result = migrate_gift_config(legacy)
        backup = result.backup
        assert backup is not None
        # The archive alone is inert data; it carries no live gift field, so it
        # normalizes only to the disabled defaults.
        self.assertEqual(normalize_config(backup), GiftConfig())
        self.assertIs(result.config[FIELD_KEYS["enabled"]], False)
        self.assertEqual(purchase_budget(normalize_config(result.config), 100000), 100000)
        self.assertEqual(normalize_config({GIFT_BACKUP_KEY: backup}), GiftConfig())

    def test_threshold_values_are_constants_used_consistently(self):
        self.assertEqual(rules.DAILY_LIMIT, 3)
        self.assertEqual(rules.MAX_PEOPLE, 4)
        self.assertEqual(rules.MAX_LEVEL, 10)
        self.assertEqual(DEFAULTS[FIELD_KEYS["coin_limit"]], 0)
        self.assertEqual(DEFAULTS[FIELD_KEYS["coin_reserve"]], 0)
        self.assertIs(DEFAULTS[FIELD_KEYS["buy_missing"]], True)
        self.assertIs(DEFAULTS[FIELD_KEYS["like_only"]], True)
        self.assertIs(DEFAULTS[FIELD_KEYS["enabled"]], False)
