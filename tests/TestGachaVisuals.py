import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

from src.gacha_visuals import (
    UNKNOWN,
    event_initial,
    event_result,
    event_tone,
    format_metric,
    item_icon_name,
    pity_card_stats,
    pool_icon,
    pool_subtitle,
    pool_tone,
)
from src.ui_text import tr as _tr


ROOT = Path(__file__).resolve().parents[1]


def pool_stats(status="ok", current=3, hard=80, **extra):
    return {
        "pool_id": "2001", "pool_name": "限时剧目", "kind": "character",
        "has_up": True, "pulls": 20, "status": status, "current_pity": current,
        "hard_pity": hard, **extra,
    }


class GachaVisualHelpersTest(unittest.TestCase):
    def test_metric_formatting_keeps_missing_values_visible(self):
        self.assertEqual(format_metric(None), UNKNOWN)
        self.assertEqual(format_metric(0), "0.00")
        self.assertEqual(format_metric(49.25), "49.25")

    def test_known_pools_have_distinct_original_icons_and_tones(self):
        expected = {
            "2001": ("character", "gold"),
            "1001": ("constellation", "blue"),
            "3001": ("motive", "violet"),
            "1002": ("prism", "teal"),
            "4001": ("debut", "rose"),
        }
        for pool_id, (icon, tone) in expected.items():
            self.assertEqual((pool_icon(pool_id), pool_tone(pool_id)), (icon, tone))
        self.assertEqual((pool_icon("unknown"), pool_tone("unknown")), ("star", "accent"))

    def test_pool_subtitle_describes_both_pool_families(self):
        self.assertIn("100", pool_subtitle(pool_stats(hard=100)))
        self.assertIn(_tr("首演", "Debut"), pool_subtitle({"pool_id": "4001", "hard_pity": 50, "has_up": True, "kind": "character"}))
        self.assertIn(_tr("动机", "motive"), pool_subtitle(pool_stats(has_up=False, kind="motive")))

    def test_pity_card_preserves_uncertainty_and_limit_states(self):
        self.assertEqual(pity_card_stats(pool_stats(status="invalid"))[0], _tr("记录异常", "Invalid records"))
        self.assertEqual(pity_card_stats(pool_stats(status="invalid"))[3], "danger")
        self.assertEqual(pity_card_stats(pool_stats(status="empty"))[:3], (UNKNOWN, _tr("当前垫抽", "Current pity"), 0.0))

        limit = pity_card_stats(pool_stats(status="debut_limit", current=0, hard=50))
        self.assertEqual(limit[0], _tr("已满 {n} 抽", "{n}-pull limit").format(n=50))
        self.assertEqual(limit[2:], (1.0, "warning"))

        lower = pity_card_stats(pool_stats(status="lower_bound", current=40, hard=80))
        self.assertEqual(lower, ("≥40", _tr("缺更早记录", "Partial history"), 0.5, "warning"))

        exact = pity_card_stats(pool_stats(current=3, hard=80))
        self.assertEqual(exact, ("3 / 80", _tr("当前垫抽", "Current pity"), 3 / 80, "gold"))

    def test_event_result_and_tone_are_independent(self):
        up = {"limited": True, "is_up": True}
        off = {"limited": True, "is_up": False}
        standard = {"limited": False, "is_up": False}
        self.assertEqual(event_result(up), (_tr("UP", "UP"), "accent"))
        self.assertEqual(event_result(off), (_tr("未UP", "Off-rate"), "danger"))
        self.assertEqual(event_result(standard), (_tr("常驻", "Standard"), "neutral"))
        self.assertEqual((event_tone(up), event_tone(off), event_tone(standard)), ("gold", "violet", "teal"))

    def test_tokens_handle_characters_motives_and_missing_names(self):
        self.assertEqual(item_icon_name("角色"), "character")
        self.assertEqual(item_icon_name("动机"), "motive")
        self.assertEqual(item_icon_name("Motive shard"), "motive")
        self.assertEqual(item_icon_name(""), "character")
        self.assertEqual(event_initial("  旅人"), "旅")
        self.assertEqual(event_initial("abby"), "A")
        self.assertEqual(event_initial(""), "★")

    def test_referenced_original_icons_exist(self):
        for name in ("character", "constellation", "motive", "prism", "debut",
                     "pulls", "star", "spark", "up", "rate", "info"):
            path = ROOT / "icons" / "gacha" / f"{name}.svg"
            self.assertTrue(path.is_file(), path)
            self.assertIn("<svg", path.read_text(encoding="utf-8"))


class GachaPageVisualSmokeTest(unittest.TestCase):
    """Render populated and empty pages offscreen in both languages/themes."""

    def test_silver_dashboard_and_layout_adapt_without_clipping(self):
        script = textwrap.dedent(
            """
            import tempfile
            import time
            from datetime import datetime, timedelta
            from pathlib import Path

            from PySide6.QtCore import QSettings
            from PySide6.QtWidgets import QApplication, QLabel, QWidget

            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.kit.theme import Theme, theme
            from src import gacha_analysis as ga
            from src.gacha_page import GachaPage, SilverPoolCard
            from src.gacha_art_ui import GachaArtBridge
            from src.gacha_visuals import GachaEmptyState

            app = QApplication([])
            theme.set_theme(Theme.DARK)

            plans = {
                "2001": (187, {72: (3, "夜航星"), 105: (4, "星辉旅人"), 160: (4, "月下奏者")}),
                "3001": (79, {30: (3, "旧日回声"), 79: (4, "群星动机")}),
                "1001": (110, {47: (3, "雾都旅人"), 105: (3, "银翼信使")}),
                "1002": (23, {}),
                "4001": (50, {50: (3, "晨星旅人")}),
            }
            names = {0: ("微光结晶", "道具"), 1: ("星尘", "道具")}
            rows = []
            at = datetime(2026, 10, 1, 20, 0, 0)
            for pool_id, (total, fives) in plans.items():
                for pull in range(1, total + 1):
                    if pull in fives:
                        level, name = fives[pull]
                        item_type = "动机" if pool_id in ("3001", "1002") else "角色"
                    else:
                        level = 1 if pull % 3 == 0 else 0
                        name, item_type = names[level]
                    rows.append({
                        "pool_id": pool_id, "level": level, "name": name,
                        "item_type": item_type,
                        "time": at.strftime("%Y-%m-%d %H:%M:%S"),
                        "seen_order": len(rows),
                    })
                    at += timedelta(minutes=2)

            records = ga.normalise_records("900000001", rows)

            class FakeStore:
                def accounts(self):
                    return ["900000001"]

                def load(self, uid):
                    return records

            class EmptyStore:
                def accounts(self):
                    return []

            def pump():
                for _ in range(30):
                    app.processEvents()
                    time.sleep(0.004)

            def grid_columns(grid, count):
                return sum(grid.columnStretch(column) > 0 for column in range(count))

            def check_geometry(page, width):
                viewport = page.viewport().width()
                assert page.content.width() <= viewport + 1, (width, page.content.width(), viewport)
                assert page.history_card.width() <= viewport + 1, (width, page.history_card.width(), viewport)
                for card in page._pool_cards:
                    assert card.width() <= viewport + 1, (width, card.width(), viewport)
                    bounds = card.rect().adjusted(-1, -1, 1, 1)
                    for child in card.children():
                        if isinstance(child, QWidget) and child.isVisible():
                            assert bounds.contains(child.geometry()), (width, child.objectName(), child.geometry())
                # Row geometry belongs to the internal history scroll viewport;
                # it must not leak out into the outer page width.
                for row in page.history_view.row_widgets():
                    assert row.width() <= page.history_view.scroll.viewport().width() + 2
                for label in page.findChildren(QLabel):
                    if not label.isVisible() or not label.parent() or not label.parent().isVisible():
                        continue
                    if "<" in label.text():
                        continue  # rich-text markup is not the painted plain text
                    assert label.fontMetrics().horizontalAdvance(label.text()) <= label.width() + 1 or label.wordWrap(), (
                        width, label.objectName(), label.text(), label.width()
                    )

            def make_page(store, folder):
                settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                return GachaPage(store, settings=settings, art_bridge=GachaArtBridge(None))

            for language in (Language.CHINESE_SIMPLIFIED, Language.ENGLISH):
                cfg.language = language
                theme.set_theme(Theme.DARK)
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(FakeStore(), folder)
                    theme.install(page)
                    page.resize(1480, 1230)
                    page.show()
                    pump()
                    assert (page.total_label.text(), page.five_label.text()) == ("449", "8"), page._summary
                    assert (page.average_label.text(), page.average_up_label.text()) == ("49.25", "79.67"), page._summary
                    assert page.overview.cells["four"].text() == "143"
                    assert page.overview.cells["crystals"].text() == "71,840"
                    assert len(page._pool_cards) == 5
                    assert len(page.findChildren(SilverPoolCard)) == 5
                    assert page.rating_panel.stats.heading_label.text() in ("生涯评级", "区间评级")
                    assert page.rating_panel.donut.entries
                    # Collapsed cards intentionally hold no history rows or
                    # forecast widget; opening a card materialises them.
                    assert page.history_view.all_draws == []
                    assert page.odds_panel is None
                    assert not page.overview.isVisible() and not page.expansion.isVisible()

                    for width in (1480, 1280, 900, 620):
                        page.resize(width, 1100)
                        pump()
                        check_geometry(page, width)
                        pools = grid_columns(page.pool_grid, 3)
                        actions = grid_columns(page.actions_grid, 4)
                        if width == 1480:
                            assert (pools, actions) == (3, 4), (language, width, pools, actions)
                        else:
                            assert 1 <= pools <= 3 and 1 <= actions <= 4, (language, width, pools, actions)
                        if width == 620:
                            assert pools == 1 and 1 <= actions <= 4, (language, width, pools, actions)

                    # Expanded state: one active card, tabbed analytics and history
                    # inside the same adaptive scroll surface.
                    page._select_pool(page._selected_pool)
                    pump()
                    assert page.expansion.isVisible()
                    assert page.history_view.all_draws and len(page.history_view.row_widgets()) <= 32
                    assert page.odds_panel is not None
                    assert page.rating_panel.isVisible() and not page.trend_panel.isVisible()
                    assert not page.odds_panel.isVisible()
                    for width in (1480, 900, 620):
                        page.resize(width, 1100)
                        pump()
                        check_geometry(page, width)
                        pools = grid_columns(page.pool_grid, 3)
                        assert 1 <= pools <= 3
                        if width == 620:
                            assert pools == 1
                    page.resize(1480, 1100)
                    pump()

                    # Selecting a card re-binds rating, odds and the lazy history
                    # while the lifetime card list stays complete.
                    page._select_pool("限时独白")
                    pump()
                    assert page.odds_panel.card.name == "限时独白"
                    assert page.history_view.all_draws == page.odds_panel.card.draws
                    assert all(draw.record.get("pool_id") == "3001" for draw in page.history_view.all_draws)
                    assert page.pool_detail_title.text().endswith("限时独白")
                    assert len(page._pool_cards) == 5
                    selected = [card for card in page._pool_cards if card.selected]
                    assert len(selected) == 1 and selected[0].card.name == "限时独白"

                    theme.set_theme(Theme.LIGHT)
                    page.resize(900, 1100)
                    pump()
                    check_geometry(page, 900)
                    assert not page.grab().toImage().isNull()
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    pump()

            cfg.language = Language.ENGLISH
            theme.set_theme(Theme.DARK)
            with tempfile.TemporaryDirectory() as folder:
                empty = make_page(EmptyStore(), folder)
                theme.install(empty)
                empty.resize(900, 1000)
                empty.show()
                pump()
                assert not empty.error_state.isVisible()
                assert empty._pool_cards == []
                assert empty.history_view.row_widgets() == []
                assert empty.total_label.text() == "0"
                assert empty.odds_panel is None
                assert empty.rating_panel.stats.rating_label.text() == ""
                assert not any(state.isVisible() for state in empty.findChildren(GachaEmptyState))
                for width in (900, 620):
                    empty.resize(width, 1000)
                    pump()
                    viewport = empty.viewport().width()
                    assert empty.content.width() <= viewport + 1, (width, empty.content.width(), viewport)
                    assert not empty.grab().toImage().isNull()
                empty.shutdown()
                empty.hide()
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

if __name__ == "__main__":
    unittest.main()
