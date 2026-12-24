# -*- coding: utf-8 -*-
"""Offline tests for the pure bounty rules.

Nothing here reads a frame, touches the game, clicks, or consults a clock;
every case is plain text, counts and configuration mappings.
"""
from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from src.bounty import rules
from src.bounty.model import ResultKind


class BountyConstantsTests(unittest.TestCase):
    def test_public_constants(self):
        self.assertEqual(rules.STAGES, 6)
        self.assertEqual(rules.WALK_ATTEMPTS, 2)
        self.assertEqual(rules.TALK_TIMEOUT, 120.0)
        self.assertIsInstance(rules.TALK_TIMEOUT, float)
        self.assertEqual(rules.CLUE_CLICKS, 30)
        self.assertEqual(rules.WAIT_CAP, 360)
        self.assertEqual(rules.WAIT_MARGIN, 2)


class BountyPlanTests(unittest.TestCase):
    def test_default_plan(self):
        plan = rules.BountyPlan()
        self.assertEqual(plan.max_bounties, 0)
        self.assertIs(plan.wait_for_refill, True)
        self.assertEqual(plan.skip_words, ())
        self.assertEqual(plan, rules.BountyPlan(0, True, ()))

    def test_short_aliases_are_available(self):
        plan = rules.BountyPlan(limit=5, wait=False, skip=("哈曼特",))
        self.assertEqual(plan.max_bounties, 5)
        self.assertIs(plan.wait_for_refill, False)
        self.assertEqual(plan.skip_words, ("哈曼特",))
        self.assertEqual(plan.limit, 5)
        self.assertIs(plan.wait, False)
        self.assertEqual(plan.skip, ("哈曼特",))
        self.assertEqual(plan, rules.BountyPlan(max_bounties=5, wait_for_refill=False, skip_words=("哈曼特",)))

    def test_plan_is_frozen(self):
        plan = rules.BountyPlan()
        with self.assertRaises(FrozenInstanceError):
            plan.max_bounties = 3  # type: ignore[misc]

    def test_empty_config_uses_defaults(self):
        self.assertEqual(rules.parse_plan({}), rules.BountyPlan(0, True, ()))
        self.assertEqual(rules.settings({}), rules.BountyPlan(0, True, ()))
        self.assertEqual(rules.parse_plan({}), rules.settings({}))

    def test_settings_accepts_a_plain_dict(self):
        config = {
            "Max Bounties": 4,
            "Wait for Board Refresh": False,
            "Skip Bounties": "哈曼特， 银刃",
        }
        plan = rules.settings(dict(config))
        self.assertEqual(plan.max_bounties, 4)
        self.assertIs(plan.wait_for_refill, False)
        self.assertEqual(plan.skip_words, ("哈曼特", "银刃"))

    def test_valid_config_is_read(self):
        plan = rules.parse_plan(
            {"Max Bounties": 5, "Wait for Board Refresh": False, "Skip Bounties": "哈曼特， 银刃"}
        )
        self.assertEqual(plan, rules.BountyPlan(5, False, ("哈曼特", "银刃")))

    def test_limit_bounds_are_accepted(self):
        for value in (0, 1, 50, 99):
            with self.subTest(value=value):
                self.assertEqual(rules.parse_plan({"Max Bounties": value}).max_bounties, value)

    def test_invalid_limit_falls_back_to_unlimited(self):
        for value in (-1, -99, 100, 1000, True, False, "5", "99", 5.0, None, [], {}):
            with self.subTest(value=value):
                self.assertEqual(rules.parse_plan({"Max Bounties": value}).max_bounties, 0)

    def test_wait_flag_requires_a_real_bool(self):
        self.assertIs(rules.parse_plan({"Wait for Board Refresh": True}).wait_for_refill, True)
        self.assertIs(rules.parse_plan({"Wait for Board Refresh": False}).wait_for_refill, False)
        for value in (0, 1, "False", "false", "true", None, [], ""):
            with self.subTest(value=value):
                self.assertIs(rules.parse_plan({"Wait for Board Refresh": value}).wait_for_refill, True)

    def test_skip_separators_and_deduplication(self):
        raw = " 哈曼特 ，银刃、狼来了;哈曼特；放贷者哈曼特\n\n银刃,  狼来了 ;  "
        plan = rules.parse_plan({"Skip Bounties": raw})
        self.assertEqual(plan.skip_words, ("哈曼特", "银刃", "狼来了", "放贷者哈曼特"))

    def test_skip_keeps_inner_spaces_and_case(self):
        plan = rules.parse_plan({"Skip Bounties": " Wolf , 放贷者 哈曼特, wolf "})
        self.assertEqual(plan.skip_words, ("Wolf", "放贷者 哈曼特", "wolf"))

    def test_skip_only_separators_is_empty(self):
        self.assertEqual(rules.parse_plan({"Skip Bounties": " ,，;；、\n\r\n "}).skip_words, ())
        self.assertEqual(rules.parse_plan({"Skip Bounties": ""}).skip_words, ())

    def test_non_string_skip_is_treated_as_empty(self):
        for value in (None, 5, True, ["哈曼特"], {"哈曼特": 1}, 1.5):
            with self.subTest(value=value):
                self.assertEqual(rules.parse_plan({"Skip Bounties": value}).skip_words, ())

    def test_unknown_keys_are_ignored(self):
        self.assertEqual(rules.parse_plan({"Other": 1}), rules.BountyPlan())


class ShouldSkipTests(unittest.TestCase):
    def test_keyword_substring_skips(self):
        plan = rules.BountyPlan(skip_words=("哈曼特", "银刃", "？？？"))
        self.assertTrue(rules.should_skip(plan, "放贷者哈曼特"))
        self.assertTrue(rules.should_skip(plan, "劫匪头目“银刃”"))
        self.assertTrue(rules.should_skip(plan, "？？？"))
        self.assertFalse(rules.should_skip(plan, "狼来了"))
        self.assertFalse(rules.should_skip(plan, ""))

    def test_should_skip_accepts_plain_words(self):
        self.assertTrue(rules.should_skip(("哈曼特", "银刃"), "放贷者哈曼特"))
        self.assertFalse(rules.should_skip(("哈曼特",), "狼来了"))
        self.assertTrue(rules.should_skip(["银刃"], "劫匪头目“银刃”"))
        self.assertFalse(rules.should_skip((), "银刃"))

    def test_no_keywords_never_skips(self):
        self.assertFalse(rules.should_skip(rules.BountyPlan(), "哈曼特"))

    def test_match_is_case_sensitive_and_not_a_regex(self):
        plan = rules.BountyPlan(skip_words=("Wolf", "[x]"))
        self.assertTrue(rules.should_skip(plan, "银刃Wolf"))
        self.assertFalse(rules.should_skip(plan, "银刃wolf"))
        self.assertTrue(rules.should_skip(plan, "代号[x]"))
        self.assertFalse(rules.should_skip(plan, "x"))

    def test_wanted_negates_skip_and_rejects_empty_names(self):
        plan = rules.BountyPlan(skip_words=("哈曼特",))
        self.assertFalse(rules.wanted(plan, "放贷者哈曼特"))
        self.assertTrue(rules.wanted(plan, "银刃"))
        self.assertFalse(rules.wanted(plan, ""))
        self.assertFalse(rules.wanted(("银刃",), "劫匪头目“银刃”"))
        self.assertTrue(rules.wanted(("银刃",), "哈曼特"))


class CompactTests(unittest.TestCase):
    def test_removes_ascii_and_cjk_whitespace(self):
        self.assertEqual(rules.compact(" 悬赏 目标\t已达成\n"), "悬赏目标已达成")
        self.assertEqual(rules.compact("银刃\u3000狼\u00a0来了\r\n"), "银刃狼来了")
        self.assertEqual(rules.compact("   \t\n"), "")
        self.assertEqual(rules.compact(""), "")


class JoinNamesTests(unittest.TestCase):
    def test_joins_fragments_in_given_order(self):
        self.assertEqual(rules.join_names(["放贷者哈", "曼特"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["银刃", "劫匪头目"]), "银刃劫匪头目")
        self.assertEqual(rules.join_names(iter(["放贷者哈", "曼特"])), "放贷者哈曼特")

    def test_removes_shared_boundary_characters(self):
        self.assertEqual(rules.join_names(["放贷者哈", "哈曼特"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["银刃", "刃来了"]), "银刃来了")

    def test_drops_duplicate_fragments(self):
        self.assertEqual(rules.join_names(["放贷者哈曼特", "哈曼特"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["放贷者哈曼特", "放贷者哈曼特"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["放贷者哈曼特", "贷者哈"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["银刃", "银刃"]), "银刃")

    def test_wider_reread_covers_the_assembled_part(self):
        self.assertEqual(rules.join_names(["曼特", "放贷者哈曼特"]), "放贷者哈曼特")
        self.assertEqual(rules.join_names(["放贷者哈", "放贷者哈曼特"]), "放贷者哈曼特")

    def test_ignores_fragments_with_disallowed_characters(self):
        self.assertEqual(
            rules.join_names(["Lv.5", "（悬赏）", "...", "银刃", "哈曼特！", " 哈 曼 特 "]),
            "银刃哈曼特",
        )
        self.assertEqual(rules.join_names(["银刃!", "哈曼特"]), "哈曼特")
        self.assertIsNone(rules.join_names(["Lv.5", "（悬赏）", "...", "!"]))

    def test_letters_digits_and_middle_dots_are_allowed(self):
        self.assertEqual(rules.join_names(["Dr·Wolf", "银刃"]), "Dr·Wolf银刃")
        self.assertEqual(rules.join_names(["银刃", "MK2"]), "银刃MK2")
        self.assertEqual(rules.join_names(["银刃", "ＭＫ２"]), "银刃ＭＫ２")
        self.assertIsNone(rules.join_names(["ABC", "12"]))
        self.assertEqual(rules.join_names(["银刃", "A-1"]), "银刃")

    def test_min_han_threshold(self):
        self.assertIsNone(rules.join_names(["银"]))
        self.assertIsNone(rules.join_names(["银刃"], min_han=3))
        self.assertEqual(rules.join_names(["银刃"], min_han=2), "银刃")
        self.assertEqual(rules.join_names(["银刃"], min_han=1), "银刃")
        self.assertEqual(rules.join_names(["银刃"], min_han=0), "银刃")
        self.assertEqual(rules.join_names(["A1", "银刃"], min_han=2), "A1银刃")
        self.assertIsNone(rules.join_names([]))
        self.assertIsNone(rules.join_names(["", "   ", "Lv.1"]))

    def test_question_mark_titles_survive_the_threshold(self):
        self.assertEqual(rules.join_names(["？？？"]), "？？？")
        self.assertEqual(rules.join_names(["？", "？", "？"]), "？？？")
        self.assertEqual(rules.join_names(["?", "？", "?"]), "?？?")
        self.assertEqual(rules.join_names(["？？？", "？？？"]), "？？？")
        self.assertTrue(rules.is_secret_name(rules.join_names(["?", "？"])))
        self.assertIsNone(rules.join_names(["？曼"]))
        self.assertEqual(rules.join_names(["？曼"], min_han=1), "？曼")
        self.assertEqual(rules.join_names(["放贷者", "？？"]), "放贷者？？")


class TitleNormalizationTests(unittest.TestCase):
    def test_normalize_title_removes_whitespace_and_unifies_question_marks(self):
        self.assertEqual(rules.normalize_title(" 放贷者 哈曼特 "), "放贷者哈曼特")
        self.assertEqual(rules.normalize_title("???"), "？？？")
        self.assertEqual(rules.normalize_title("? ？ ?"), "？？？")
        self.assertEqual(rules.normalize_title("劫匪头目“银刃”"), "劫匪头目“银刃”")
        self.assertEqual(rules.normalize_title(""), "")

    def test_normalize_title_collapses_ellipsis_spellings(self):
        self.assertEqual(rules.normalize_title("追踪结论..."), "追踪结论…")
        self.assertEqual(rules.normalize_title("追踪结论……"), "追踪结论…")
        self.assertEqual(rules.normalize_title("追踪结论。。。"), "追踪结论…")
        self.assertEqual(rules.normalize_title("银刃"), "银刃")

    def test_secret_name(self):
        for value in ("？", "?", "？？？", "???", "? ？ ?", " ？？\u3000"):
            with self.subTest(value=value):
                self.assertTrue(rules.is_secret_name(value))
                self.assertTrue(rules.is_progress_name(value))
        for value in ("", "   ", "？A", "放贷者？？", "银刃", "Lv.5", None):
            with self.subTest(value=value):
                self.assertFalse(rules.is_secret_name(value))

    def test_progress_name_markers(self):
        for value in ("追踪结论…", "追踪结论...", "追踪结论。。。", "放贷者？？", "放贷者?？", "？？", "？", "??"):
            with self.subTest(value=value):
                self.assertTrue(rules.is_progress_name(value))
        for value in ("银刃", "银刃？", "银刃·哈曼特", "放贷者哈曼特", "Lv.5", "", "   ", None):
            with self.subTest(value=value):
                self.assertFalse(rules.is_progress_name(value))


class WaitParsingTests(unittest.TestCase):
    def test_parse_wait_basic_and_boundaries(self):
        cases = {
            "00:00:00": 0,
            "00:00:01": 1,
            "00:05:00": 300,
            "01:02:03": 3723,
            "23:59:59": 86399,
            "99:59:59": 359999,
            "倒计时 00:10:30 后刷新": 630,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(rules.parse_wait(text), expected)

    def test_parse_wait_accepts_fullwidth_colons_and_ocr_spaces(self):
        self.assertEqual(rules.parse_wait("12：34：56"), 45296)
        self.assertEqual(rules.parse_wait("12 : 34 : 56"), 45296)
        self.assertEqual(rules.parse_wait(" 00：05 : 01 "), 301)
        self.assertEqual(rules.parse_wait("12 34 56"), 45296)
        self.assertEqual(rules.parse_wait("0 0:0 5:0 1"), 301)

    def test_parse_wait_rejects_out_of_range_or_incomplete(self):
        for text in (
            "00:60:00",
            "00:00:60",
            "99:59:60",
            "99:60:00",
            "100:00:00",
            "0:00:00",
            "1:02:03",
            "12:34",
            "12:34:5",
            "abc",
            "",
            "00-00-00",
        ):
            with self.subTest(text=text):
                self.assertIsNone(rules.parse_wait(text))

    def test_min_wait_seconds_picks_smallest_valid(self):
        self.assertEqual(rules.min_wait_seconds(["00:05:00", "无效", "00:03:20", "99:00:00"]), 200)
        self.assertEqual(rules.min_wait_seconds(iter(["00:01:00"])), 60)
        self.assertIsNone(rules.min_wait_seconds([]))
        self.assertIsNone(rules.min_wait_seconds(["无效", "", "00:60:00"]))

    def test_min_wait_seconds_handles_timer_split_across_fragments(self):
        self.assertEqual(rules.min_wait_seconds(["00:0", "5:00"]), 300)
        self.assertEqual(rules.min_wait_seconds(["00:01:00", "00:0", "0:30"]), 60)


class WaitSecondsTests(unittest.TestCase):
    def test_none_stays_none(self):
        self.assertIsNone(rules.wait_seconds_for(None))

    def test_margin_and_lower_bound(self):
        self.assertEqual(rules.wait_seconds_for(0), 2.0)
        self.assertEqual(rules.wait_seconds_for(1), 3.0)
        self.assertEqual(rules.wait_seconds_for(10), 12.0)
        self.assertEqual(rules.wait_seconds_for(-5), 2.0)
        self.assertIsInstance(rules.wait_seconds_for(10), float)

    def test_cap(self):
        self.assertEqual(rules.wait_seconds_for(357), 359.0)
        self.assertEqual(rules.wait_seconds_for(358), 360.0)
        self.assertEqual(rules.wait_seconds_for(359), 360.0)
        self.assertEqual(rules.wait_seconds_for(360), 360.0)
        self.assertEqual(rules.wait_seconds_for(10_000), 360.0)


class EnemyCountTests(unittest.TestCase):
    def test_parses_normal_and_cleared_counts(self):
        cases = [
            (["击败所有敌人：0/1"], (1, 1)),
            (["击败所有敌人:1/3"], (2, 3)),
            (["击败所有敌人 0 / 2"], (2, 2)),
            (["击败所有敌人：3/3"], (0, 3)),
            (["击败所有敌人：10/12"], (2, 12)),
        ]
        for texts, expected in cases:
            with self.subTest(texts=texts):
                self.assertEqual(rules.parse_enemy_count(texts), expected)

    def test_tolerates_fragments_and_ocr_noise(self):
        self.assertEqual(rules.parse_enemy_count(["击败所有敌", "人：0/1"]), (1, 1))
        self.assertEqual(rules.parse_enemy_count(["任务目标", "击败所有敌人 剩余：0/1"]), (1, 1))
        self.assertEqual(rules.parse_enemy_count(["击败所有敌人：０／１"]), (1, 1))
        self.assertEqual(rules.parse_enemy_count(iter(["击败 所有 敌人 ： 1 / 4"])), (3, 4))

    def test_rejects_invalid_counts(self):
        for texts in (
            [],
            ["", "abc"],
            ["0/1"],
            ["线索 0/1"],
            ["击败所有敌人：2/1"],
            ["击败所有敌人：0/0"],
            ["击败所有敌人：1/0"],
            ["击败所有敌人：1/-2"],
            ["击败所有敌人："],
        ):
            with self.subTest(texts=texts):
                self.assertIsNone(rules.parse_enemy_count(texts))


class ClueProgressTests(unittest.TestCase):
    def test_parses_valid_counts(self):
        cases = [
            (["线索 1/3"], (1, 3)),
            (["线索：0/3"], (0, 3)),
            (["线索3/3"], (3, 3)),
            (["线索 1／3"], (1, 3)),
            (["线索 1 / 3"], (1, 3)),
            (["线索：０/３"], (0, 3)),
            (["已找到线索 2/5，继续观察"], (2, 5)),
        ]
        for texts, expected in cases:
            with self.subTest(texts=texts):
                self.assertEqual(rules.parse_clue_progress(texts), expected)

    def test_tolerates_split_fragments(self):
        self.assertEqual(rules.parse_clue_progress(["线索", "1/3"]), (1, 3))
        self.assertEqual(rules.parse_clue_progress(["线索 1", "/3"]), (1, 3))
        self.assertEqual(rules.parse_clue_progress(["找到线索2/5", "观察中"]), (2, 5))
        self.assertEqual(rules.parse_clue_progress(iter(["２/３", "线索"])), (2, 3))

    def test_requires_clue_context(self):
        for texts in (["1/3"], ["2/3", "观察中"], ["击败所有敌人：0/1"], ["3/4", "银刃"]):
            with self.subTest(texts=texts):
                self.assertIsNone(rules.parse_clue_progress(texts))

    def test_rejects_invalid_counts(self):
        for texts in (
            ["线索 4/3"],
            ["线索 0/0"],
            ["线索 10/12"],
            ["线索 1/10"],
            ["线索 12/3"],
            ["线索 0/10"],
            ["线索 a/b"],
            ["线索 1-3"],
            [],
        ):
            with self.subTest(texts=texts):
                self.assertIsNone(rules.parse_clue_progress(texts))


class ResultClassificationTests(unittest.TestCase):
    def test_success_needs_challenge_success_and_outcome(self):
        for outcome in ("悬赏目标已达成", "悬赏目标已发现", "追踪结论已归纳"):
            with self.subTest(outcome=outcome):
                self.assertEqual(rules.classify_result(["挑战成功", outcome]), ResultKind.SUCCESS)

    def test_success_tolerates_split_and_spaced_text(self):
        self.assertEqual(rules.classify_result(["挑 战 成 功", "悬赏目标已达成"]), ResultKind.SUCCESS)
        self.assertEqual(rules.classify_result(["挑战成", "功", "悬赏目标已达", "成"]), ResultKind.SUCCESS)
        self.assertEqual(rules.classify_result(["挑战成", "功", "追踪结论已", "归纳"]), ResultKind.SUCCESS)
        self.assertEqual(rules.classify_result(["悬赏目标已发", "现", "挑战成", "功"]), ResultKind.SUCCESS)

    def test_failure_needs_beaten_and_revive(self):
        self.assertEqual(rules.classify_result(["战斗失败", "复苏"]), ResultKind.FAILURE)
        self.assertEqual(rules.classify_result(["战 斗 失 败", "复 苏"]), ResultKind.FAILURE)
        self.assertEqual(rules.classify_result(["战斗失", "败复", "苏"]), ResultKind.FAILURE)
        self.assertEqual(rules.classify_result(iter(["复苏", "战斗失败"])), ResultKind.FAILURE)

    def test_single_keyword_is_not_a_result(self):
        for texts in (
            [],
            ["挑战成功"],
            ["悬赏目标已达成"],
            ["悬赏目标已发现"],
            ["追踪结论已归纳"],
            ["战斗失败"],
            ["复苏"],
            ["挑战成功", "战斗失败"],
            ["复苏", "悬赏目标已达成"],
        ):
            with self.subTest(texts=texts):
                self.assertIsNone(rules.classify_result(texts))

    def test_success_needs_no_revive_button(self):
        self.assertEqual(
            rules.classify_result(["挑战成功", "悬赏目标已发现", "战斗失败"]), ResultKind.SUCCESS
        )

    def test_failure_wins_when_both_complete_signals_are_present(self):
        texts = ["挑战成功", "悬赏目标已达成", "战斗失败", "复苏"]
        self.assertEqual(rules.classify_result(texts), ResultKind.FAILURE)

    def test_has_challenge_success(self):
        self.assertTrue(rules.has_challenge_success(["挑战成功"]))
        self.assertTrue(rules.has_challenge_success(["挑 战", "成功"]))
        self.assertTrue(rules.has_challenge_success(iter(["挑", "战", "成", "功"])))
        self.assertFalse(rules.has_challenge_success(["挑战失败"]))
        self.assertFalse(rules.has_challenge_success(["悬赏目标已达成"]))
        self.assertFalse(rules.has_challenge_success([]))

    def test_is_bounty_caught_only_for_caught_outcome(self):
        self.assertTrue(rules.is_bounty_caught(["悬赏目标已达成"]))
        self.assertTrue(rules.is_bounty_caught(["挑战成功", "悬赏目标已达成"]))
        self.assertTrue(rules.is_bounty_caught(["悬赏目标已达", "成"]))
        self.assertFalse(rules.is_bounty_caught(["悬赏目标已发现"]))
        self.assertFalse(rules.is_bounty_caught(["追踪结论已归纳"]))
        self.assertFalse(rules.is_bounty_caught(["挑战成功", "悬赏目标已发现"]))
        self.assertFalse(rules.is_bounty_caught(["挑战成功", "追踪结论已归纳"]))
        self.assertFalse(rules.is_bounty_caught([]))


class ResultActionTests(unittest.TestCase):
    def test_failure_action(self):
        self.assertEqual(rules.result_action_name(["战斗失败", "复苏"]), "复苏")

    def test_success_actions(self):
        self.assertEqual(rules.result_action_name(["挑战成功", "悬赏目标已发现", "前往"]), "前往")
        self.assertEqual(
            rules.result_action_name(["挑战成功", "悬赏目标已达成", "查看其他悬赏"]), "查看其他悬赏"
        )

    def test_priority_is_revive_then_go_then_other(self):
        self.assertEqual(rules.result_action_name(["查看其他悬赏", "前往", "复苏"]), "复苏")
        self.assertEqual(rules.result_action_name(["查看其他悬赏", "前往"]), "前往")
        self.assertEqual(rules.result_action_name(["查看其他悬赏"]), "查看其他悬赏")

    def test_matching_is_containment_on_merged_text(self):
        self.assertEqual(rules.result_action_name(["点击复苏"]), "复苏")
        self.assertEqual(rules.result_action_name(["立 即 前 往"]), "前往")
        self.assertEqual(rules.result_action_name(["查 看 其 他 悬 赏"]), "查看其他悬赏")
        self.assertEqual(rules.result_action_name(["查", "看其他", "悬赏"]), "查看其他悬赏")
        self.assertEqual(rules.result_action_name(iter(["按 复", "苏 继续"])), "复苏")

    def test_no_action_returns_none(self):
        for texts in ([], ["挑战成功", "悬赏目标已达成"], ["确认"], ["查看"]):
            with self.subTest(texts=texts):
                self.assertIsNone(rules.result_action_name(texts))


if __name__ == "__main__":
    unittest.main()
