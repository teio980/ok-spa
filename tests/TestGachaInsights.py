import unittest
from dataclasses import asdict
from datetime import date, datetime, timezone

from src import gacha_analysis as ga
from src import gacha_insights as gi


def row(pool="2001", level=0, at="2026-12-01 10:00:00", name=None, **extra):
    return {"pool_id": pool, "level": level, "time": at, "name": name or f"物品{level}", **extra}


def at(second):
    return f"2026-12-01 10:{second // 60:02d}:{second % 60:02d}"


def records_for(pool, levels, start_second=0, day="2026-12-01"):
    rows = []
    for index, level in enumerate(levels):
        stamp = datetime.fromisoformat(f"{day} 10:00:00").replace(tzinfo=ga.CST).timestamp() + start_second + index
        rows.append(row(pool=pool, level=level, at=datetime.fromtimestamp(stamp, ga.CST).strftime("%Y-%m-%d %H:%M:%S"),
                        name=f"{pool}-{index}-{level}"))
    return ga.normalise_records("10001", rows)


class RangeTest(unittest.TestCase):
    def test_shanghai_today_and_presets(self):
        utc = datetime(2025, 12, 31, 16, 30, tzinfo=timezone.utc)
        self.assertEqual(gi.today_shanghai(utc), date(2026, 1, 1))
        today = date(2026, 1, 30)
        self.assertEqual(tuple(gi.date_range("all", today=today)), (None, None, True))
        self.assertEqual(tuple(gi.date_range("30", today=today)), ("2026-01-01", "2026-01-30", True))
        self.assertEqual(tuple(gi.date_range("90", today=today)), ("2025-11-02", "2026-01-30", True))
        self.assertEqual(tuple(gi.date_range("180", today=today)), ("2025-08-04", "2026-01-30", True))
        # A date-only `today` is used as-is; an aware UTC instant is not.
        self.assertEqual(gi.date_range("30", today="2026-03-01").start, "2026-01-31")

    def test_custom_open_sides_and_invalid_inputs(self):
        self.assertEqual(tuple(gi.date_range("custom", "2026-01-02", "", today=date(2026, 3, 1))),
                         ("2026-01-02", None, True))
        self.assertEqual(tuple(gi.date_range("custom", None, "2026-01-02")), (None, "2026-01-02", True))
        self.assertFalse(gi.date_range("custom", "2026-01-03", "2026-01-02").valid)
        self.assertTrue(gi.date_range("custom", "2026-01-02", "2026-01-02").valid)
        for preset, start, end in [("custom", "2026-02-30", None), ("custom", "bad", None),
                                   ("custom", "2026-1-2", None), ("weekly", None, None)]:
            with self.subTest(preset=preset, start=start):
                self.assertFalse(gi.date_range(preset, start, end).valid)

    def test_invalid_interval_keeps_previous_active_range(self):
        previous = gi.apply_range(None, "90", today=date(2026, 1, 30))
        self.assertEqual(previous.active.start, "2025-11-02")
        invalid = gi.apply_range(previous, "custom", "2026-02-03", "2026-02-01")
        self.assertFalse(invalid.active is previous.active and invalid.active.valid is False)
        self.assertEqual(invalid.active, previous.active)
        self.assertEqual((invalid.preset, invalid.start, invalid.end), ("custom", "2026-02-03", "2026-02-01"))
        self.assertEqual(invalid.error, gi.RANGE_ERROR_TEXT)
        valid = gi.apply_range(invalid, "30", today=date(2026, 2, 10))
        self.assertEqual((valid.active.start, valid.active.end), ("2026-01-12", "2026-02-10"))
        self.assertIsNone(valid.error)
        self.assertIsNone(gi.apply_range(previous, "custom", "bad", None).active.error if False else None)
        malformed = gi.apply_range(previous, "custom", "bad", None)
        self.assertEqual(malformed.active, previous.active)
        self.assertTrue(malformed.error)


class DrawTest(unittest.TestCase):
    def test_draw_order_interval_featured_and_filter_uses_full_history(self):
        # Positions 1..10: five(standard), three x3, five(UP), three x4, five(UP).
        levels = [3, 0, 0, 0, 4, 0, 0, 0, 0, 4]
        records = records_for("2001", levels)
        draws = gi.prepare_pool_draws(records)
        self.assertEqual([draw.name for draw in draws], [f"2001-{i}-{levels[i]}" for i in range(9, -1, -1)])
        self.assertEqual([draw.index for draw in draws], list(range(10)))
        fives = [draw for draw in draws if draw.rank == 5]
        self.assertEqual([draw.interval for draw in fives], [5, 4, None])
        self.assertEqual([draw.is_standard for draw in fives], [False, False, None])
        self.assertEqual([draw.featured_interval for draw in fives], [5, None, None])
        stats = gi.summarise_draws(draws)
        self.assertEqual((stats.counted, stats.featured_count, stats.featured_counted), (10, 2, 10))
        self.assertEqual(stats.intervals, [5, 4])
        self.assertEqual(stats.featured_intervals, [5])
        self.assertAlmostEqual(stats.average, 10 / 3)
        self.assertEqual(stats.average_featured, 5.0)

        # Date filter keeps the metadata calculated from the complete pool.
        end = gi.filter_draws(draws, start="2026-12-01", end="2026-12-01")
        self.assertEqual(len(end), 10)
        late = gi.filter_draws(draws, start="2026-12-01", end="2026-12-01")
        self.assertEqual(len(late), 10)

    def test_filter_keeps_full_pool_intervals_even_when_previous_drop_outside_range(self):
        levels = [3, 0, 0, 0, 4, 0, 0, 0, 0, 4]
        records = records_for("2001", levels)
        draws = gi.prepare_pool_draws(records)
        # Keep only the newest four pulls (positions 7..10). It has one five at
        # position 10 whose previous same-rank/featured drops are outside the range.
        latest = draws[:4]
        self.assertEqual(len(latest), 4)
        stats = gi.summarise_draws(latest)
        self.assertEqual(stats.intervals, [5])
        self.assertEqual(stats.featured_intervals, [5])
        self.assertEqual((stats.counted, stats.featured_count, stats.featured_counted), (4, 1, 4))
        self.assertEqual(stats.average_featured, 4.0)
        oldest = draws[-4:]
        old_stats = gi.summarise_draws(oldest)
        self.assertEqual((old_stats.intervals, old_stats.featured_intervals), ([], []))
        self.assertEqual((old_stats.counted, old_stats.featured_count, old_stats.featured_counted), (1, 0, 0))
        self.assertEqual(old_stats.average, 1.0)
        self.assertIsNone(old_stats.average_featured)

    def test_day_filter_bounds_missing_and_invalid_days(self):
        records = [
            {"time": "2026-01-31 23:59:59", "name": "a"}, {"time": "2026-02-01 00:00:00", "name": "b"},
            {"time": "bad", "name": "c"}, {"name": "d"}, {"time": "2026-03-01 00:00:00", "name": "e"},
        ]
        self.assertEqual(gi.record_day(records[2]), None)
        self.assertEqual([r["name"] for r in gi.filter_records(records)], list("abcde"))
        self.assertEqual([r["name"] for r in gi.filter_records(records, start="2026-02-01", end="2026-02-28")], ["b"])
        self.assertEqual([r["name"] for r in gi.filter_records(records, start="2026-02-01")], ["b", "e"])
        self.assertEqual([r["name"] for r in gi.filter_records(records, end="2026-02-01")], ["a", "b"])
        # Non-mapping and non-dict rows are tolerated and never crash filtering.
        self.assertEqual(gi.filter_records([None, "x", 3], start="2026-01-01"), [])
        self.assertEqual(gi.prepare_pool_draws([None, {}]), [])

    def test_chronological_ties_and_non_five_intervals(self):
        # Same-second order follows the normalized seen order (higher is newer).
        recs = [
            {"time": "2026-01-01 10:00:00", "rarity": 4, "is_up": False, "seen_order": 0, "name": "old"},
            {"time": "2026-01-01 10:00:00", "rarity": 3, "is_up": False, "seen_order": 1, "name": "mid"},
            {"time": "2026-01-01 10:00:00", "rarity": 4, "is_up": False, "seen_order": 2, "name": "new"},
        ]
        draws = gi.prepare_pool_draws(recs)
        self.assertEqual([d.name for d in draws], ["new", "mid", "old"])
        self.assertEqual([d.interval for d in draws], [2, None, None])

    def test_silver_helpers(self):
        self.assertEqual(gi.canonical_pool_name("2001"), "限时剧目")
        self.assertEqual(gi.canonical_pool_name("限時劇目"), "限时剧目")
        self.assertEqual(gi.canonical_pool_name("不存在"), None)
        self.assertTrue(gi.has_up("限时独白"))
        self.assertFalse(gi.has_up("首演剧目"))
        self.assertEqual(gi.canonical_pool_name("1002"), "固定独白")
        self.assertEqual(gi.to_chronological(records_for("2001", [0, 0])), sorted(
            records_for("2001", [0, 0]), key=gi.record_order_key))


class SummaryTest(unittest.TestCase):
    def test_build_cards_order_overview_and_pool_view(self):
        levels = [3, 0, 0, 0, 4, 0, 0, 0, 0, 4]
        records = records_for("2001", levels)
        cards = gi.build_silver_cards(records)
        self.assertEqual([card.name for card in cards], ["限时剧目"])
        card = cards[0]
        self.assertTrue(card.has_up)
        self.assertEqual((card.view.total, card.view.counts[5], card.view.counts[4], card.view.counts[3]), (10, 3, 0, 7))
        self.assertEqual(card.view.avg5, 3.33)
        self.assertEqual(card.view.average_up, 5.0)
        self.assertEqual((card.view.featured_count, card.view.current_pity, card.view.remaining), (2, 0, 100))
        self.assertEqual(card.view.status, "ok")
        self.assertEqual(card.full_view.average_up, 5.0)
        overview = gi.overview_metrics(records, cards=cards)
        self.assertEqual((overview.total, overview.five, overview.four), (10, 3, 0))
        self.assertEqual(overview.avg5, 3.33)
        self.assertEqual(overview.avg_up, 5.0)
        self.assertEqual(overview.crystals, 1600)
        self.assertIsNone(gi.overview_metrics([]).avg5)
        self.assertIsNone(gi.overview_metrics([]).avg_up)

    def test_fixed_pool_is_not_given_up_average_and_cards_follow_display_order(self):
        fixed = records_for("1001", [3, 0, 1, 0])
        up = records_for("3001", [0, 0, 4, 0, 0])
        cards = gi.build_silver_cards(fixed + up)
        self.assertEqual([c.name for c in cards], ["限时独白", "固定剧目"])
        fc = next(c for c in cards if c.name == "固定剧目")
        self.assertFalse(fc.has_up)
        self.assertIsNone(fc.stats.average_featured)
        self.assertIsNone(fc.view.average_up)
        self.assertEqual((fc.view.counts[5], fc.view.counts[4]), (1, 1))
        self.assertEqual((fc.view.remaining, fc.view.current_pity), (77, 3))
        uc = next(c for c in cards if c.name == "限时独白")
        self.assertEqual((uc.view.current_pity, uc.view.remaining), (2, 78))
        self.assertEqual(uc.view.avg5, 3.0)
        self.assertEqual(uc.view.average_up, 3.0)
        self.assertEqual([c.name for c in gi.build_silver_cards([])], [])

    def test_date_filter_recomputes_draw_stats_but_keeps_full_pity(self):
        records = records_for("2001", [0, 0, 0, 0, 0], day="2026-01-01")
        records += records_for("2001", [3, 0, 0, 0, 4], day="2026-02-01")
        cards = gi.build_silver_cards(records, start="2026-02-01", end="2026-02-01")
        card = cards[0]
        self.assertEqual((card.view.total, card.view.counts[5], card.view.avg5), (5, 2, 2.5))
        self.assertEqual(card.view.average_up, 5.0)
        self.assertEqual((card.full_view.total, card.full_view.current_pity), (10, 0))
        self.assertEqual((card.summary.total, card.summary.current_pity), (5, 0))

    def test_pity_status_text_uses_full_history(self):
        self.assertEqual(gi.pity_text("empty", total=0, current_pity=0, remaining=None, hard_pity=50), "暂无破幕记录")
        self.assertEqual(gi.pity_text("lower_bound", total=3, current_pity=3, remaining=47, hard_pity=50, has_up=False),
                         "已垫 3 抽 · 距保底 47 抽")
        self.assertEqual(gi.pity_text("ok", total=10, current_pity=2, remaining=98, hard_pity=100, has_up=True, since_any=2,
                                     history_error=True),
                         "已垫 2 抽 · 距 UP 保底 98 抽 · 距上次五星 2 抽 · 历史记录异常")
        self.assertEqual(gi.pity_text("invalid", total=101, current_pity=100, remaining=None, hard_pity=100),
                         "已垫 100 抽，已超过 100 抽保底，请核对记录")
        self.assertEqual(gi.pity_text("debut_limit", total=50, current_pity=0, remaining=None, hard_pity=50),
                         "已记录 50 抽，首演 50 抽保底已达成")
        self.assertEqual(gi.pity_text("ok", total=1, current_pity=1, remaining=79, hard_pity=80, has_up=False), "已垫 1 抽 · 距保底 79 抽")

    def test_js_to_fixed_rounding_and_formatting_golden(self):
        cases = [((0.0045, 1), "0.0"), ((0.0045 * 100, 1), "0.4"), ((1.005, 2), "1.00"),
                 ((2.25, 1), "2.3"), ((0.45, 1), "0.5"), ((1.45, 1), "1.4"), ((0.9996, 4), "0.9996"),
                 ((0.15, 1), "0.1"), ((0.25, 1), "0.3"), ((0.35, 1), "0.3"), ((0.005, 2), "0.01"),
                 ((0.015, 2), "0.01"), ((2.675, 2), "2.67"), ((-1.25, 1), "-1.3"), ((1.25, 1), "1.3"),
                 ((0.4, 1), "0.4"), ((1.4000000000000001, 1), "1.4"), ((0.9995, 4), "0.9995"), ((30, 1), "30.0")]
        for (value, digits), expected in cases:
            with self.subTest(value=value, digits=digits):
                self.assertEqual(gi.js_to_fixed(value, digits), expected)
        self.assertEqual(gi.js_round(10 / 3, 2), 3.33)
        self.assertEqual(gi.format_average(None), "—")
        self.assertEqual(gi.format_average(5), "5.00")
        self.assertEqual(gi.format_average(float("nan")), "—")
        self.assertEqual(gi.format_interval_range([7, 3]), "3 / 7 抽")
        self.assertEqual(gi.format_interval_range([7]), "—")
        self.assertEqual(gi.format_interval_range([]), "—")
        self.assertEqual(gi.format_count(1234), "1,234")
        self.assertEqual(gi.format_percent(1), "100%")
        self.assertEqual(gi.format_percent(0.9996), "≈100%")
        self.assertEqual(gi.format_percent(0.9994), "99.9%")
        self.assertEqual(gi.format_percent(0.30000000000000004), "30.0%")
        self.assertEqual(gi.format_percent(None), "—")


class RatingAndChartTest(unittest.TestCase):
    def test_rating_tables_boundaries_fallback_and_context(self):
        self.assertEqual(len(gi.RATING_RANKS), 9)
        self.assertEqual(len(gi.FEATURED_RATING_RANKS), 11)
        self.assertIn("尊贵欧皇", gi.RATING_RANKS)
        self.assertNotIn("尊贵欧皇", gi.FEATURED_RATING_RANKS)
        self.assertEqual(set(gi.RATING_ART), set(gi.RATING_RANKS) | set(gi.FEATURED_RATING_RANKS))
        self.assertEqual(gi.rating_for("固定剧目", 15), "万里挑一至尊欧皇")
        self.assertEqual(gi.rating_for("固定剧目", 15.01), "万里挑一欧皇")
        self.assertEqual(gi.rating_for("固定剧目", 25), "万里挑一欧皇")
        self.assertEqual(gi.rating_for("固定剧目", 25.01), "尊贵欧皇")
        self.assertEqual(gi.rating_for("固定剧目", 1000), "万里挑一绝世非酋")
        self.assertEqual(gi.rating_for("限时剧目", 999, 15), "万里挑一至臻欧皇")
        self.assertEqual(gi.rating_for("限时剧目", 999, 30.01), "万里挑一欧皇")
        self.assertEqual(gi.rating_for("限时剧目", 999, 95), "万里挑一非酋")
        self.assertEqual(gi.rating_for("限时剧目", 999, 95.01), "万里挑一绝世非酋")
        self.assertEqual(gi.rating_for("未知池", 20), "万里挑一欧皇")
        self.assertEqual(gi.rating_for("未知池", 999, 20.01), "万里挑一至尊欧皇")
        self.assertEqual(gi.rating_for("固定剧目", None), "")
        self.assertEqual(gi.RATING_ART["尊贵欧皇"], "#8de6c7")
        career = gi.DateRange()
        ranged = gi.date_range("custom", "2026-01-01", None)
        self.assertEqual(gi.rating_heading(career), "生涯评级")
        self.assertEqual(gi.rating_heading(ranged), "区间评级")
        self.assertEqual(gi.rating_summary("固定剧目", 50, None, career).title, "薛定谔的欧皇")
        self.assertEqual(gi.rating_summary("固定剧目", None, None, career).title, "手气待揭晓")
        self.assertEqual(gi.rating_summary("固定剧目", None, None, career).tooltip, "出货后解锁娱乐评级")
        self.assertEqual(gi.rating_summary("限时剧目", 20, 25, career).tooltip, "按平均 UP 间隔评级")
        self.assertEqual(gi.rating_summary("固定剧目", 20, None, career).tooltip, "按截止最后一个最高稀有度的抽数评级")
        # A featured average must not leak into a pool that has no UP mechanic.
        self.assertEqual(gi.rating_summary("固定剧目", 45, 15, career).title, "尊贵欧皇")

    def test_metric_and_ring_projection(self):
        up = gi.silver_metric("限时剧目", gi.DrawStats(top=[], intervals=[], featured_intervals=[], counted=0, average=3.0,
                                                     featured_count=2, featured_counted=10, average_featured=5.0))
        self.assertEqual((up["label"], up["value"], up["small"]), ("平均UP", "5.00", "2 次 UP"))
        no_feature = gi.silver_metric("限时剧目", gi.DrawStats(top=[], intervals=[], featured_intervals=[], counted=0,
                                                               average=None, featured_count=0, featured_counted=0,
                                                               average_featured=None))
        self.assertEqual((no_feature["label"], no_feature["value"], no_feature["small"]), ("平均UP", "—", ""))
        fixed = gi.silver_metric("固定剧目", gi.DrawStats(top=[], intervals=[], featured_intervals=[], counted=0,
                                                        average=2.0, featured_count=0, featured_counted=0,
                                                        average_featured=None), five=4, four=7)
        self.assertEqual((fixed["label"], fixed["value"], fixed["small"], fixed["title"]),
                         ("五星 / 四星", "4 / 7", "", "按破幕记录的颜色统计"))
        ring = gi.rarity_ring({5: 3, 4: 2, 3: 5})
        self.assertEqual(ring.total, 10)
        self.assertEqual([e.label for e in ring.entries], ["五星", "四星", "三星"])
        self.assertEqual([e.count for e in ring.entries], [3, 2, 5])
        self.assertEqual(ring.entries[0].color, "#f3c981")
        self.assertAlmostEqual(sum(e.fraction for e in ring.entries), 1.0)
        other = gi.rarity_ring({5: 1, 4: 1, 3: 1, 2: 2})
        self.assertEqual(other.entries[-1].label, "其他")
        self.assertEqual((other.entries[-1].count, other.entries[-1].color), (2, "#a9d68b"))
        self.assertEqual(gi.rarity_ring({}).total, 0)
        self.assertEqual(gi.rarity_ring({}).entries, [])

    def test_recent_bars_and_intervals(self):
        draws = gi.prepare_pool_draws(records_for("2001", [0, 3, 0, 4, 0, 0, 0, 3]))
        stats = gi.summarise_draws(draws)
        bars = gi.recent_bars(stats, hard=100, pool_has_up=True)
        # Newest to oldest five-stars reversed to old -> new; the first (no interval) is omitted.
        self.assertEqual([bar.interval for bar in bars], [2, 4])
        self.assertEqual([bar.color for bar in bars], ["#71dfc3", "#71dfc3"])
        self.assertEqual([bar.outcome for bar in bars], ["", "歪"])
        self.assertEqual([bar.title for bar in bars][-1], "2001-7-3 · 4 抽 · 歪")
        self.assertEqual(bars[0].height_percent, 10)  # max(10, 2% )
        self.assertEqual(gi.recent_caption(bars, 100), "提前出货  ·  2 / 2 次")
        self.assertEqual(gi.recent_tooltip(100), "以完整间隔中 39 抽内出货为准，仅供娱乐")
        early_late = [gi.RecentBar(interval=39, height_percent=39.0, color="#71dfc3"), gi.RecentBar(interval=73, height_percent=73.0, color="#f595b1")]
        self.assertEqual(gi.recent_caption(early_late, 100), "提前出货  ·  1 / 2 次")
        self.assertEqual(gi.bar_color(39, 100), "#71dfc3")
        self.assertEqual(gi.bar_color(73, 100), "#f595b1")
        self.assertEqual(gi.bar_height(200, 100), 100)

    def test_trends_daily_monthly_sparse_and_empty(self):
        def draw(day):
            return {"day": day, "rank": 3}
        self.assertEqual((gi.draw_trend([]).labels, gi.draw_trend([]).values), ([], []))
        single = gi.draw_trend([draw("2026-01-02"), draw("2026-01-02")])
        self.assertEqual((single.labels, single.values, single.daily), (["2026-01-02"], [2], True))
        sixty = gi.draw_trend([draw("2026-01-01"), draw("2026-03-02")])  # 60 days inclusive difference
        self.assertTrue(sixty.daily)
        self.assertEqual(len(sixty.labels), 61)
        self.assertEqual((sixty.labels[0], sixty.labels[-1], sum(sixty.values)), ("2026-01-01", "2026-03-02", 2))
        sixty_one = gi.draw_trend([draw("2026-01-01"), draw("2026-03-03")])
        self.assertFalse(sixty_one.daily)
        self.assertEqual((sixty_one.labels, sixty_one.values), (["2026-01", "2026-02", "2026-03"], [1, 0, 1]))
        cross_year = gi.draw_trend([draw("2025-11-30"), draw("2026-02-01")])
        self.assertEqual(cross_year.labels, ["2025-11", "2025-12", "2026-01", "2026-02"])
        self.assertEqual(cross_year.values, [1, 0, 0, 1])
        # More than 120 months in range: only months that actually have records.
        sparse = gi.draw_trend([draw("2015-12-15"), draw("2025-12-31")])
        self.assertFalse(sparse.daily)
        self.assertEqual((sparse.labels, sparse.values), (["2015-12", "2025-12"], [1, 1]))
        bounded = gi.draw_trend([draw("2026-01-02")], start="2026-01-01", end="2026-01-03")
        self.assertEqual((bounded.labels, bounded.values), (["2026-01-01", "2026-01-02", "2026-01-03"], [0, 1, 0]))
        self.assertEqual(gi.trend_title(sixty), "每日抽卡")
        self.assertEqual(gi.trend_title(sixty_one), "每月抽卡")
        self.assertEqual(gi.trend_title(gi.draw_trend([])), "抽卡走势")

    def test_drop_buckets_overflow_empty_and_peak(self):
        buckets = gi.drop_buckets([1, 20, 21, 100, 101], hard=100)
        self.assertEqual(list(buckets.counts), [2, 1, 0, 0, 1, 1])
        self.assertEqual(list(buckets.captions), ["1–20 抽", "21–40 抽", "41–60 抽", "61–80 抽", "81–100 抽", ">100 抽"])
        auto = gi.drop_buckets([1, 21])
        self.assertEqual((list(auto.counts), list(auto.captions)), ([1, 1], ["1–20 抽", "21–21 抽"]))
        empty = gi.drop_buckets([], hard=80)
        self.assertEqual(list(empty.counts), [0] * 4)
        self.assertEqual(empty.peak, 0)
        self.assertEqual(gi.bucket_heights([2, 1, 0]), [100.0, 50.0, 0.0])
        self.assertEqual(gi.drop_buckets([20], hard=80).captions, ["1–20 抽", "21–40 抽", "41–60 抽", "61–80 抽"])
        self.assertEqual(gi.DROP_BUCKET_EMPTY_TEXT, "再抽到一次同稀有度，就能统计本区间的出货间隔。")
        self.assertEqual(gi.bucket_count_text(3), "3 次")


class HistoryTest(unittest.TestCase):
    def test_month_carry_groups_and_header_contract(self):
        records = records_for("2001", [0, 0], day="2025-12-02")
        records += records_for("2001", [0, 0, 0], day="2025-11-02")
        records += records_for("2001", [0, 3, 4, 0], day="2025-10-02")
        draws = gi.prepare_pool_draws(records)
        history = gi.group_draw_months(draws)
        # Dec and Nov have no five-stars and merge under the original Dec key;
        # Oct has a five-star and starts its own group.
        self.assertEqual(list(history.groups), ["2025-12", "2025-10"])
        dec = history.groups["2025-12"]
        self.assertEqual((dec.total, dec.top, dec.start), (5, 0, "2025-10"))
        self.assertEqual((dec.latest.day, dec.oldest.day), ("2025-12-02", "2025-11-02"))
        octo = history.groups["2025-10"]
        self.assertEqual((octo.total, octo.top, octo.start), (4, 2, "2025-10"))
        self.assertEqual((octo.featured.name, octo.first_drop.name), ("2001-2-4", "2001-2-4"))
        self.assertEqual([history.keys_by_draw[i] for i in range(len(draws))], ["2025-12"] * 5 + ["2025-10"] * 4)
        header = gi.month_header(history, "2025-12")
        self.assertEqual((header.title, header.span, header.tooltip),
                         ("2025 年 10–12 月", "合计 5 抽   ·   五星 × 0", "2025-11-02 至 2025-12-02 的记录"))
        self.assertEqual(gi.month_header(history, "2025-10").banner_draw.name, "2001-2-4")
        self.assertEqual(gi.month_label(None, None), "日期未知")
        self.assertEqual(gi.month_label("2025-11", "2025-12"), "2025 年 11–12 月")
        self.assertEqual(gi.month_label("2025-11", "2026-01"), "2025 年 11 月 – 2026 年 01 月")
        self.assertEqual(gi.month_label("2026-01", "2026-01"), "2026 年 01 月")

    def test_history_rows_filters_paging_and_meter(self):
        # Chronological: 3*, 4*, 3*, 5*(standard), 4*, 3*, 3*, 5*(standard).
        levels = [0, 2, 0, 3, 2, 0, 0, 3]
        records = records_for("2001", levels)
        draws = gi.prepare_pool_draws(records)
        top = gi.history_mode_draws(draws, "top")
        self.assertEqual([d.rank for d in top], [5, 5])
        self.assertEqual(len(gi.history_mode_draws(draws, "all")), 8)
        page = gi.history_page(draws, "all", rendered=3)
        self.assertEqual((len(page.items), page.total, page.rendered), (3, 8, 3))
        self.assertEqual(page.status, "向下滚动查看更多")
        self.assertEqual(gi.history_page(draws, "all", rendered=8).status, "已显示全部 8 条")
        self.assertEqual(gi.history_page(draws, "all", rendered=11, first=2).status, "上下滚动查看更多")
        self.assertEqual(gi.history_page([], "all").status, "已显示全部 0 条")
        first_five = next(d for d in draws if d.rank == 5 and d.interval is None)
        meter = gi.luck_meter(first_five, full_draw_count=len(draws), hard=100)
        self.assertEqual((meter.gap, meter.fraction, meter.color, meter.badge, meter.label), (4, 0.04, "#65e2bc", "超欧", "4 抽"))
        self.assertEqual(meter.tooltip, "首次出货只知道已导入的抽数下限")
        second_five = next(d for d in draws if d.rank == 5 and d.interval is not None)
        meter2 = gi.luck_meter(second_five, full_draw_count=len(draws), hard=100)
        self.assertEqual((meter2.gap, meter2.fraction, meter2.luck, meter2.color), (4, 0.04, "early", "#65e2bc"))
        self.assertEqual(meter2.tooltip, "距上次五星的抽数")
        row_view = gi.history_row(draws[0])  # newest standard five-star
        self.assertEqual(row_view.label, "五星")
        self.assertEqual(row_view.color, "#f3c981")
        self.assertEqual(row_view.result_text, "4 抽")
        self.assertEqual(row_view.detail, "2026-12-01 10:00:07 · 五星 · 距上次同稀有度 4 抽")
        four = next(d for d in draws if d.rank == 4 and d.interval is not None)
        four_row = gi.history_row(four)
        self.assertEqual(four_row.label, "四星")
        self.assertEqual(four_row.result_text, "3 抽")
        three_row = gi.history_row(draws[-1])
        self.assertEqual(three_row.result_text, "")
        self.assertFalse(three_row.missed)
        # UP pool off-banner five-star gets the stamp only for top drops.
        stamp = gi.history_row(next(d for d in draws if d.rank == 5 and d.is_standard is None), pool_has_up=True)
        self.assertTrue(stamp.missed)
        self.assertEqual(stamp.stamp_title, "非 UP 五星，不重置 UP 保底")
        normal = gi.luck_meter(gi.Draw({"name": "x", "rarity": 5}, None, None, 5, interval=50), 1, 100)
        self.assertEqual((normal.luck, normal.color, normal.badge), ("normal", "#ffd46e", None))
        high = gi.luck_meter(gi.Draw({"name": "x", "rarity": 5}, None, None, 5, interval=85), 1, 100)
        self.assertEqual((high.luck, high.badge, high.color), ("late", "超非", "#fc91ae"))

    def test_to_dict_is_plain_and_non_mutating(self):
        records = records_for("2001", [0, 0, 3, 4])
        original = [dict(r) for r in records]
        card = gi.build_silver_cards(records)[0]
        self.assertEqual(records, original)
        payload = gi.card_to_dict(card)
        self.assertEqual(payload["name"], "限时剧目")
        self.assertEqual(payload["stats"]["average_featured"], 4.0)
        self.assertEqual(payload["view"]["avg5"], 2.0)
        self.assertIsInstance(asdict(card.view), dict)
        self.assertIsInstance(payload["draws"], list)


if __name__ == "__main__":
    unittest.main()
