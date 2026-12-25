import math
import unittest

from src import gacha_analysis as ga
from src import gacha_insights as gi
from src import gacha_odds as go


def row(pool="2001", level=0, at="2026-12-01 10:00:00", name=None):
    return {"pool_id": pool, "level": level, "time": at, "name": name or f"物品{level}"}


def records_for(pool, levels, start_second=0):
    rows = []
    for index, level in enumerate(levels):
        stamp = 1764554400 + start_second + index  # 2025-12-01 10:00:00 +08:00
        import datetime
        text = datetime.datetime.fromtimestamp(stamp, ga.CST).strftime("%Y-%m-%d %H:%M:%S")
        rows.append(row(pool=pool, level=level, at=text, name=f"{pool}-{index}-{level}"))
    return ga.normalise_records("10001", rows)


class RuleAndCurveTest(unittest.TestCase):
    def test_silver_rules_and_aliases(self):
        expected = {"限时剧目": (0.004, 100, 0.30, 0.014), "限时独白": (0.004, 80, 0.144, 0.015),
                    "固定剧目": (0.008, 80, 0.358, 0.018), "固定独白": (0.008, 80, 0.358, 0.018)}
        for name, (base, hard, peak, consolidated) in expected.items():
            rule = go.rule_for_pool(name)
            self.assertEqual((rule.base, rule.hard, rule.peak, rule.consolidated), (base, hard, peak, consolidated))
            self.assertEqual(rule.soft, 66)
            self.assertTrue(rule.has_estimate)
        self.assertEqual(go.rule_for_pool("2001").name, "限时剧目")
        self.assertEqual(go.rule_for_pool("限時劇目").name, "限时剧目")
        debut = go.rule_for_pool("首演剧目")
        self.assertEqual((debut.base, debut.hard, debut.soft, debut.peak, debut.consolidated, debut.has_estimate),
                         (0.008, 50, None, None, None, False))
        self.assertIsNone(go.rule_for_pool("不存在"))
        self.assertIsNone(go.rule_for_pool(None))
        # Shared rule dictionary is immutable.
        with self.assertRaises(Exception):
            go.SILVER_ODDS_RULES["限时剧目"].base = 0.5

    def test_curve_fit_matches_expected_and_probability_shape(self):
        rule = go.rule_for_pool("限时剧目")
        debut = go.rule_for_pool("首演剧目")
        # The fitted curve has the published consolidated mean (duration to first hit).
        survival = 1.0
        expected_pulls = 0.0
        for pull in range(1, rule.hard + 1):
            expected_pulls += survival
            if pull < rule.hard:
                survival *= 1 - go.next_drop_rate(rule, pull)
        self.assertAlmostEqual(expected_pulls, 1 / 0.014, delta=1e-6)
        self.assertEqual(go.next_drop_rate(rule, 1), 0.004)
        self.assertEqual(go.next_drop_rate(rule, 65), 0.004)
        self.assertGreaterEqual(go.next_drop_rate(rule, 66), rule.base)  # soft rise begins at pull 66
        self.assertLess(go.next_drop_rate(rule, 66), go.next_drop_rate(rule, 67))
        self.assertAlmostEqual(go.next_drop_rate(rule, 99), 0.30)
        self.assertEqual(go.next_drop_rate(rule, 100), 1.0)
        self.assertGreater(go.next_drop_rate(rule, 99), go.next_drop_rate(rule, 98))
        for pull in range(66, 99):
            self.assertLess(go.next_drop_rate(rule, pull), go.next_drop_rate(rule, pull + 1))
            self.assertGreaterEqual(go.next_drop_rate(rule, pull), rule.base)
            self.assertLessEqual(go.next_drop_rate(rule, pull), rule.peak)
        for name in ("限时独白", "固定剧目", "固定独白"):
            rule2 = go.rule_for_pool(name)
            self.assertGreater(rule2.power, 0)
            self.assertLess(rule2.power, 16)
            self.assertAlmostEqual(rule2.rate_at(rule2.hard - 1), rule2.peak)
        self.assertEqual(go.next_drop_rate(debut, 1), 0.008)
        self.assertEqual(go.next_drop_rate(debut, 49), 0.008)
        self.assertEqual(go.next_drop_rate(debut, 50), 1.0)
        self.assertIsNone(go.next_drop_rate(None, 1))

    def test_rarity_drops_and_personal_override(self):
        rule = go.rule_for_pool("限时剧目")
        curve = go.rarity_drops(rule, 64)
        self.assertEqual(len(curve), 36)
        self.assertEqual(curve[0].chance, 0.004)  # pull 65
        self.assertAlmostEqual(curve[0].first_drop, 0.004)
        self.assertAlmostEqual(curve[0].cumulative, 0.004)
        self.assertAlmostEqual(curve[1].chance, go.next_drop_rate(rule, 66))
        self.assertEqual(curve[-1].chance, 1.0)
        self.assertAlmostEqual(curve[-1].cumulative, 1.0)
        self.assertAlmostEqual(sum(point.first_drop for point in curve), 1.0)
        for previous, point in zip(curve, curve[1:]):
            self.assertGreaterEqual(point.cumulative, previous.cumulative)
            self.assertAlmostEqual(point.first_drop, point.cumulative - previous.cumulative)
        personal = [None] * 101
        personal[65] = 0.0
        personal[66] = 0.5
        custom = go.rarity_drops(rule, 64, personal)
        self.assertEqual(custom[0].chance, 0.0)
        self.assertEqual(custom[1].chance, 0.5)
        self.assertEqual(custom[2].chance, go.next_drop_rate(rule, 67))
        personal[100] = 0.1
        self.assertEqual(go.rarity_drops(rule, 99, personal)[0].chance, 1.0)  # hard guarantee wins
        self.assertEqual(go.rarity_drops(rule, 100), [])

    def test_next_top_drop_validation_and_golden_forecast(self):
        rule = go.rule_for_pool("首演剧目")
        for bad in (-1, 50, 100, 1.5, float("nan"), float("inf"), None, True, "10"):
            with self.subTest(bad=bad):
                self.assertIsNone(go.next_top_drop(rule, bad))
        self.assertIsNotNone(go.next_top_drop(rule, 0))
        self.assertIsNotNone(go.next_top_drop(rule, 49.0))
        result = go.next_top_drop(rule, 0)
        self.assertEqual((result.remaining, len(result.curve), result.median), (50, 50, 50))
        self.assertAlmostEqual(result.expected, (1 - 0.992 ** 50) / 0.008)
        self.assertEqual(result.next_pull, 0.008)
        self.assertEqual(result.next_ten, result.curve[9].cumulative)

        up = go.rule_for_pool("限时剧目")
        self.assertEqual([label for label, _ in go.next_top_drop(up, 0).entries],
                         ["1–10 抽", "11–30 抽", "31–50 抽", "51–70 抽", "71–100 抽"])
        sparse = go.next_top_drop(up, 80)  # remaining 20 <= 30
        self.assertEqual(sparse.remaining, 20)
        self.assertEqual([label for label, _ in sparse.entries], ["1–5 抽", "6–10 抽", "11–20 抽"])
        near = go.next_top_drop(up, 95)  # remaining 5
        self.assertEqual([label for label, _ in near.entries], ["1–5 抽"])
        self.assertEqual([label for label, _ in go.next_top_drop(up, 99).entries], ["第 1 抽"])
        self.assertAlmostEqual(sum(p for _, p in near.entries), sum(p.first_drop for p in near.curve))
        # 64 -> next is pull 65 base; 65 -> pull 66; increasing through hard-2; hard-1 -> 100%.
        self.assertEqual(go.next_top_drop(up, 64).next_pull, 0.004)
        values = [go.next_top_drop(up, p).next_pull for p in range(65, 99)]
        self.assertTrue(all(a < b for a, b in zip(values, values[1:])))
        self.assertAlmostEqual(values[-1], 0.30)
        self.assertEqual(go.next_top_drop(up, 98).next_pull, 0.30)
        self.assertEqual(go.next_top_drop(up, 99).next_pull, 1.0)
        self.assertIsNone(go.next_top_drop(up, 100))
        self.assertIsNone(go.next_top_drop("未知池", 0))
        # A personal series with missing entries falls back to the fitted model per draw.
        sparse_personal = go.next_top_drop(up, 0, [])
        self.assertIsNotNone(sparse_personal)
        self.assertEqual(sparse_personal.next_pull, go.next_top_drop(up, 0).next_pull)
        self.assertEqual(sparse_personal.curve[-1].chance, 1.0)

    def test_personal_top_drop_rates_threshold_cycles_and_featured_mode(self):
        rule = go.rule_for_pool("限时剧目")
        short = [gi.Draw({"name": "x"}, i, "2026-01-01", 5, interval=5) for i in range(600)]
        self.assertIsNone(go.personal_top_drop_rates(rule, short))
        # 601 draws with complete intervals: 3 five-stars, newest at index 0.
        draws = [gi.Draw({"name": "x"}, i, "2026-01-01", 5 if i in (0, 5, 10) else 4, interval=5 if i in (0, 5, 10) else None,
                         is_standard=False if i in (0, 5, 10) else None) for i in range(601)]
        personal = go.personal_top_drop_rates(rule, draws)
        self.assertEqual(personal.cycles, 3)  # all three target draws carry a complete interval
        self.assertEqual(len(personal.rates), 101)
        self.assertIsNone(personal.rates[0])
        self.assertIsNone(personal.rates[100])
        self.assertGreater(personal.rates[5], go.next_drop_rate(rule, 5))
        self.assertGreater(go.next_drop_rate(rule, 5), 0)  # prior remains in the mixture
        self.assertLessEqual(max(r for r in personal.rates if r is not None), 0.99)
        # No target at all / no complete interval -> no personal rates.
        no_target = go.personal_top_drop_rates(rule, [gi.Draw({"name": "x"}, i, "2026-01-01", 4, interval=None)
                                                      for i in range(601)])
        self.assertIsNone(no_target)
        # When the newest draw itself is the target, its complete interval is
        # counted but no extra ongoing exposure is added.
        newest_target = [gi.Draw({"name": "x"}, 0, "2026-01-01", 5, interval=5, is_standard=False)] + [
            gi.Draw({"name": "x"}, i, "2026-01-01", 4, interval=None) for i in range(600)]
        latest_target = go.personal_top_drop_rates(rule, newest_target)
        self.assertEqual(latest_target.cycles, 1)
        self.assertIsNotNone(latest_target)
        # Only UP draws count when featured_only is requested.
        mixed = [gi.Draw({"name": "x"}, i, "2026-01-01", 5 if i in (0, 5, 10) else 4,
                         interval=5 if i in (0, 5, 10) else None,
                         is_standard=False if i in (0, 5) else None,
                         featured_interval=5 if i == 0 else None) for i in range(601)]
        featured = go.personal_top_drop_rates(rule, mixed, featured_only=True)
        self.assertEqual(featured.cycles, 1)
        self.assertGreater(featured.rates[5], go.next_drop_rate(rule, 5))
        # Invalid / out-of-range intervals never become data points.
        bad = [gi.Draw({"name": "x"}, i, "2026-01-01", 5 if i < 4 else 4,
                       interval=[0, 101, None, 5][i] if i < 4 else None, is_standard=False if i < 4 else None)
               for i in range(601)]
        bad_rates = go.personal_top_drop_rates(rule, bad)
        self.assertEqual(bad_rates.cycles, 1)
        self.assertIsNotNone(bad_rates)
        self.assertIsNone(go.personal_top_drop_rates(rule, []))

    def test_personal_rates_for_pool_uses_featured_only_for_up_pools(self):
        up_draws = [gi.Draw({"name": "x"}, i, "2026-01-01", 5 if i in (0, 5) else 4,
                            interval=5 if i in (0, 5) else None,
                            is_standard=False if i == 0 else (None if i == 5 else None),
                            featured_interval=5 if i == 0 else None) for i in range(601)]
        result = go.personal_rates_for_pool("2001", up_draws)
        self.assertEqual(result.cycles, 1)
        self.assertEqual(result.featured_only, True)
        self.assertIsNone(go.personal_rates_for_pool("未知池", up_draws))
        fixed = go.personal_rates_for_pool("1001", [gi.Draw({"name": "x"}, i, "2026-01-01", 5 if i in (0, 5) else 4,
                                                           interval=5 if i in (0, 5) else None) for i in range(601)])
        self.assertEqual((fixed.cycles, fixed.featured_only), (2, False))


class FormattingAndNoticeTest(unittest.TestCase):
    def test_percent_rising_expected_and_remaining_texts(self):
        self.assertEqual(go.percent(1), "100%")
        self.assertEqual(go.percent(0.9996), "≈100%")
        self.assertEqual(go.percent(0.9994), "99.9%")
        self.assertEqual(go.percent(0.30), "30.0%")
        self.assertEqual(go.percent(None), "—")
        rule = go.rule_for_pool("限时剧目")
        low = go.next_top_drop(rule, 64)
        mid = go.next_top_drop(rule, 65)
        self.assertEqual(go.next_odds_text(rule, 64, low), "0.4%")
        self.assertTrue(go.next_odds_text(rule, 65, mid).startswith("≈"))
        self.assertTrue(go.next_odds_text(rule, 97, go.next_top_drop(rule, 97)).startswith("≈"))
        self.assertEqual(go.next_odds_text(rule, 98, go.next_top_drop(rule, 98)), "30.0%")
        self.assertEqual(go.next_odds_text(rule, 99, go.next_top_drop(rule, 99)), "100%")
        self.assertEqual(go.next_odds_text(rule, 100, None), "—")
        self.assertEqual(go.expected_text(mid), f"还需 {gi.js_to_fixed(mid.expected, 1)} 抽")
        self.assertEqual(go.remaining_text(mid, target_is_up=True), "最迟 35 抽出 UP")
        self.assertEqual(go.remaining_text(mid, target_is_up=False), "距硬保底 35 抽")
        self.assertEqual(go.remaining_text(None, target_is_up=True), "")
        debut = go.rule_for_pool("首演剧目")
        self.assertFalse(go.is_rising(debut, 49))
        self.assertFalse(go.is_rising(rule, 64))
        self.assertTrue(go.is_rising(rule, 65))
        self.assertFalse(go.is_rising(rule, 98))
        self.assertEqual(go.target_label(rule, True), "UP")
        self.assertEqual(go.target_label(rule, False), "五星")
        self.assertEqual(go.expected_label(rule, True), "UP期望")
        self.assertEqual(go.expected_label(rule, False), "五星期望")
        self.assertEqual(go.next_label(rule, True), "下一抽 UP")
        self.assertEqual(go.ring_title(rule, True), "下一次 UP 落点")
        self.assertEqual(go.center_text(mid), f"{mid.median} 抽内")
        self.assertEqual(go.center_text(None), "")

    def test_curve_labels_and_chart_projection(self):
        rule = go.rule_for_pool("限时剧目")
        result = go.next_top_drop(rule, 90)
        self.assertEqual(go.segment_text("第 10 抽", 0.1234), "第 10 抽 · 12.3%")
        chart = go.odds_chart(result, target_is_up=True)
        self.assertEqual(len(chart.x_labels), len(result.curve))
        self.assertEqual(chart.x_labels[0], "+1 抽")
        self.assertEqual(chart.when[-1], 100.0)
        self.assertEqual(len(chart.cumulative), len(result.curve))
        self.assertEqual(chart.colors[:4], ["#f3c981", "#c8b7ff", "#80adff", "#a9d68b"])
        self.assertEqual(len(chart.colors), 8)
        self.assertEqual((chart.when_name, chart.cumulative_name), ("当抽出货", "累计至少一个 UP"))
        self.assertEqual(chart.cumulative_text[0], gi.format_percent(result.curve[0].cumulative))
        self.assertEqual(go.odds_chart(None).x_labels, [])
        self.assertEqual(go.community_estimate_notice(), "社区估算（非官方）")
        self.assertEqual(result.notice, "社区估算（非官方）")
        self.assertTrue(result.community_estimate)

    def test_explanations_and_tooltips_text(self):
        up = go.rule_for_pool("限时剧目")
        fixed = go.rule_for_pool("固定剧目")
        debut = go.rule_for_pool("首演剧目")
        self.assertEqual(go.odds_explanation(up, True),
                         "12 月 19 日公告中，UP基础概率为 0.4%，从第 66 抽开始提升，第 99 抽达到 30.0%，第 100 抽必出UP。"
                         "歪出常驻五星不会重置 UP 计数。中间每抽的概率未公布，曲线按综合概率 1.4% 拟合，仅供参考。")
        self.assertEqual(go.odds_explanation(fixed, False),
                         "12 月 19 日公告中，五星基础概率为 0.8%，从第 66 抽开始提升，第 79 抽达到 35.8%，第 80 抽必出五星。"
                         "中间每抽的概率未公布，曲线按综合概率 1.8% 拟合，仅供参考。")
        self.assertEqual(go.odds_explanation(debut, False),
                         "社区估算（非官方）：基础五星概率 0.8%，第 50 抽硬保底；达到 50 抽后不再预测后续。")
        self.assertEqual(go.odds_sample_text(debut, False, False, 0), "首演剧目 · 基础概率估算")
        self.assertEqual(go.odds_sample_text(up, True, False, 0), "第 66 抽起递增 · 逐抽概率为拟合值")
        self.assertEqual(go.odds_sample_text(up, True, True, 7), "7 个完整 UP 间隔 · 保留游戏硬保底")
        self.assertEqual(go.odds_sample_text(fixed, False, True, 7), "7 个完整出货间隔 · 保留游戏硬保底")
        auto = go.odds_tooltip(up, target_is_up=True, auto_pity=12)
        self.assertTrue(auto.startswith("默认按已导入记录推算，距上次 UP 12 抽。"))
        self.assertIn("单池超过 600 抽且有完整 UP 间隔时可按记录微调，虚线为原模型。", auto)
        self.assertTrue(go.odds_tooltip(fixed, target_is_up=False, auto_pity=12).startswith("默认按已导入记录推算，距上次五星 12 抽。"))
        manual = go.odds_tooltip(debut, target_is_up=False, auto_pity=12, manual_pity=5)
        self.assertTrue(manual.startswith("按手动输入的已垫抽数计算。社区估算（非官方）"))
        self.assertTrue(manual.endswith("单池超过 600 抽且有完整五星间隔时可按记录微调，虚线为原模型。单抽曲线假定此前还未取得目标，累计曲线表示截至该抽至少取得一次。圆环中心显示累计达到 50% 的抽数；期望是按首次出货分布计算的平均抽数。"))
        self.assertEqual(go.COMMUNITY_ESTIMATE_NOTE, "社区估算（非官方）")

    def test_manual_input_clamp_and_parse_are_distinct(self):
        for raw, expected in [(None, None), ("", None), ("  ", None), ("abc", None), (float("nan"), None),
                              (float("inf"), None), (True, None), (-3, 0), ("-0.1", 0), (5.9, 5), ("12.8", 12),
                              (99.9, 99), (1000, 99)]:
            with self.subTest(raw=raw):
                self.assertEqual(go.normalise_pity_input(raw, 100), expected)
        self.assertIsNone(go.parse_pity_for_forecast("12", 100))
        self.assertIsNone(go.parse_pity_for_forecast(1.5, 100))
        self.assertIsNone(go.parse_pity_for_forecast(-1, 100))
        self.assertIsNone(go.parse_pity_for_forecast(100, 100))
        self.assertEqual(go.parse_pity_for_forecast(99, 100), 99)
        self.assertEqual(go.parse_pity_for_forecast(5.0, 100), 5)
        state = go.pity_state(go.rule_for_pool("限时剧目"), manual_raw="12.8", auto_pity=7)
        self.assertEqual((state.input_value, state.used_manual, state.forecast.remaining, state.error), (12, True, 88, None))
        # No override: the input displays the automatically derived pity.
        auto = go.pity_state(go.rule_for_pool("限时剧目"), manual_raw=None, auto_pity=7)
        self.assertEqual((auto.input_value, auto.used_manual, auto.forecast.remaining), (7, False, 93))
        # A finite manual value is floored/clamped before prediction, so 1.5 becomes 1 抽.
        floored_manual = go.pity_state(go.rule_for_pool("限时剧目"), manual_raw="1.5", auto_pity=7)
        self.assertEqual((floored_manual.input_value, floored_manual.used_manual, floored_manual.forecast.remaining,
                          floored_manual.error), (1, True, 99, None))
        # Explicitly clearing the field means "no forecast", not "fall back to auto".
        cleared = go.pity_state(go.rule_for_pool("限时剧目"), manual_raw="", auto_pity=7)
        self.assertEqual((cleared.input_value, cleared.used_manual, cleared.forecast, cleared.error),
                         (None, False, None, None))
        invalid_manual = go.pity_state(go.rule_for_pool("限时剧目"), manual_raw="abc", auto_pity=7)
        self.assertEqual((invalid_manual.input_value, invalid_manual.used_manual, invalid_manual.forecast),
                         (None, False, None))
        self.assertTrue(invalid_manual.error)
        bad_auto = go.pity_state(go.rule_for_pool("首演剧目"), manual_raw=None, auto_pity=50)
        self.assertEqual((bad_auto.forecast, bad_auto.error), (None, "已导入记录超过保底抽数，请先核对记录。"))

    def test_blocking_notice_paths_and_silver_auto_pity(self):
        self.assertEqual(go.odds_notice(None), "暂未确认这个卡池适用的保底规则。")
        self.assertEqual(go.odds_notice("不存在", status="ok", total=0), "暂未确认这个卡池适用的保底规则。")
        self.assertEqual(go.odds_notice("首演剧目", status="debut_limit", total=50),
                         "首演已记录 50 抽，保底已达成，不再预测后续。")
        self.assertEqual(go.odds_notice("首演剧目", status="invalid", total=51),
                         "已导入记录超过保底抽数，请先核对记录。")
        self.assertIsNone(go.odds_notice("首演剧目", status="lower_bound", total=3))
        self.assertIsNone(go.odds_notice("限时剧目", status="ok", total=100))
        records = records_for("2001", [0, 0, 4, 0])
        card = gi.build_silver_cards(records)[0]
        self.assertEqual(go.silver_auto_pity(card.full_view), 1)
        fixed = gi.build_silver_cards(records_for("1001", [0, 3, 0, 0]))[0]
        self.assertEqual(go.silver_auto_pity(fixed.full_view), 2)
        self.assertEqual(go.silver_auto_pity(None), 0)

    def test_pool_data_helpers_use_rule_hardness(self):
        self.assertEqual(go.rule_hard("限时剧目"), 100)
        self.assertEqual(go.rule_hard("限时独白"), 80)
        self.assertEqual(go.rule_hard("首演剧目"), 50)
        self.assertEqual(go.rule_hard("未知"), 90)  # history display fallback
        self.assertEqual(go.pool_target_name("2001"), "限时剧目")
        self.assertTrue(go.pool_is_up("限时独白"))
        self.assertFalse(go.pool_is_up("固定剧目"))


if __name__ == "__main__":
    unittest.main()
