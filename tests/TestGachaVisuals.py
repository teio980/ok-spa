import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

from PySide6.QtGui import QColor

from ok.ui.qt.kit.theme import contrast_ratio
from src.gacha_visuals import (
    UNKNOWN,
    event_initial,
    event_result,
    event_tone,
    format_metric,
    gacha_palette,
    item_icon_name,
    pity_card_stats,
    pool_icon,
    pool_subtitle,
    pool_tone,
    pool_type_badge_colors,
    pool_type_label,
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

    def test_pool_type_labels_explain_banner_family_in_plain_language(self):
        expected = {
            "2001": ("限定角色", "Limited character"),
            "1001": ("常驻角色", "Standard character"),
            "3001": ("限定武器", "Limited weapon"),
            "1002": ("常驻武器", "Standard weapon"),
            "4001": ("新手池", "Beginner pool"),
        }
        for pool_id, (zh, en) in expected.items():
            self.assertEqual(pool_type_label(pool_id), _tr(zh, en))
        for unknown in ("9999", "unknown", "", None):
            self.assertEqual(pool_type_label(unknown), "")

    def test_warm_paper_and_indigo_palette_stays_literal_in_both_themes(self):
        light = gacha_palette(False)
        dark = gacha_palette(True)
        self.assertEqual(light["bg"], "#F3EAD8")
        self.assertEqual(light["surface"], "#FFFBF3")
        self.assertEqual(light["violet"], "#5946B2")
        self.assertEqual(light["gold"], "#B98232")
        self.assertEqual(dark["bg"], "#181521")
        self.assertEqual(dark["surface"], "#262033")
        self.assertEqual(light["muted"], "#8D7E7A")
        self.assertEqual(light["muted_text"], "#635855")
        self.assertEqual(light["gold_text"], "#85561A")
        self.assertEqual(dark["muted_text"], "#9F91AC")
        self.assertEqual(dark["gold_text"], "#E9B965")
        self.assertEqual(set(light), set(dark))
        self.assertTrue(all(light[key] != dark[key] for key in light))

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


class GachaReadableContrastTest(unittest.TestCase):
    """Small type stays readable over the gacha page's actual painted colours."""

    @staticmethod
    def _mix(base: QColor, tint: QColor, amount: float) -> QColor:
        ratio = max(0.0, min(1.0, float(amount)))
        return QColor(
            int(round(base.red() * (1.0 - ratio) + tint.red() * ratio)),
            int(round(base.green() * (1.0 - ratio) + tint.green() * ratio)),
            int(round(base.blue() * (1.0 - ratio) + tint.blue() * ratio)),
        )

    def _assert_readable(
        self, foreground: str, background: QColor, where: str, minimum: float = 4.5,
    ) -> None:
        ratio = contrast_ratio(QColor(foreground), background)
        self.assertGreaterEqual(
            ratio, minimum,
            f"{where}: {foreground} on {background.name()} is {ratio:.3f}:1",
        )

    def test_pool_type_badges_meet_wcag_aa_for_all_five_pools_in_both_themes(self):
        gold_ids = {"2001", "3001", "4001"}
        pool_ids = ("2001", "1001", "3001", "1002", "4001")
        for dark in (False, True):
            palette = gacha_palette(dark)
            for pool_id in pool_ids:
                foreground, background = pool_type_badge_colors(pool_id, palette)
                self._assert_readable(
                    foreground, QColor(background),
                    f"{'dark' if dark else 'light'} type badge {pool_id}",
                )
                if pool_id in gold_ids:
                    self.assertEqual(
                        (foreground, background),
                        (palette["gold_text"], palette["gold_soft"]),
                    )
                else:
                    self.assertEqual(
                        (foreground, background),
                        (palette["violet"], palette["violet_soft"]),
                    )
        light = gacha_palette(False)
        dark = gacha_palette(True)
        self.assertEqual(
            pool_type_badge_colors("2001", light), ("#85561A", "#F6E8C8"),
        )
        self.assertEqual(
            pool_type_badge_colors("2001", dark), ("#E9B965", "#3B3045"),
        )

    def test_auxiliary_copy_meets_wcag_aa_on_both_metric_gradient_ends(self):
        for dark in (False, True):
            palette = gacha_palette(dark)
            foreground = palette["muted_text"]
            theme_name = "dark" if dark else "light"
            for featured, soft_key in ((True, "violet_soft"), (False, "gold_soft")):
                # PoolMetricTile paints surface at 70% of the soft accent at
                # stop 0 and pure surface at stop 1; captions are 11px.
                top = self._mix(
                    QColor(palette["surface"]), QColor(palette[soft_key]), 0.70,
                )
                bottom = QColor(palette["surface"])
                tile_name = "UP" if featured else "average"
                self._assert_readable(
                    foreground, top, f"{theme_name} {tile_name} caption at gradient top",
                )
                self._assert_readable(
                    foreground, bottom, f"{theme_name} {tile_name} caption at gradient bottom",
                )

    def test_nav_hint_meets_wcag_aa_over_the_painted_paper_and_starlight(self):
        for dark in (False, True):
            palette = gacha_palette(dark)
            foreground = palette["muted_text"]
            theme_name = "dark" if dark else "light"
            top = QColor(palette["bg"])
            bottom = QColor(palette["bg_bottom"])
            self._assert_readable(foreground, top, f"{theme_name} nav hint at paper top")
            self._assert_readable(foreground, bottom, f"{theme_name} nav hint at paper bottom")
            # The transparent hint can sit over either radial starlight wash.
            # Use the stronger wash alpha from either theme as a conservative
            # bound for both endpoints of the paper gradient.
            over_violet = self._mix(top, QColor(palette["violet"]), 24 / 255)
            over_gold = self._mix(bottom, QColor(palette["gold"]), 18 / 255)
            self._assert_readable(
                foreground, over_violet, f"{theme_name} nav hint over upper violet wash",
            )
            self._assert_readable(
                foreground, over_gold, f"{theme_name} nav hint over lower gold wash",
            )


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
            from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.kit.theme import Theme, theme
            from src import gacha_analysis as ga
            from src.gacha_page import GachaPage, SilverPoolCard
            from src.gacha_art_ui import GachaArtBridge
            from src.gacha_preferences import GachaPreferences
            from src.gacha_visuals import (
                GachaEmptyState, gacha_palette, pool_type_badge_colors, pool_type_label,
            )

            app = QApplication([])
            theme.set_theme(Theme.DARK)
            expected_type_labels = {
                Language.CHINESE_SIMPLIFIED: {
                    "2001": "限定角色",
                    "1001": "常驻角色",
                    "3001": "限定武器",
                    "1002": "常驻武器",
                    "4001": "新手池",
                },
                Language.ENGLISH: {
                    "2001": "Limited character",
                    "1001": "Standard character",
                    "3001": "Limited weapon",
                    "1002": "Standard weapon",
                    "4001": "Beginner pool",
                },
            }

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

            unknown_rows = [{
                "pool_id": "9999", "level": 3, "name": "星外来客", "item_type": "角色",
                "time": "2026-10-01 20:00:00", "seen_order": 0,
            }]
            unknown_records = ga.normalise_records("900000002", unknown_rows)

            class UnknownStore:
                def accounts(self):
                    return ["900000002"]

                def load(self, uid):
                    return unknown_records

            def pump():
                for _ in range(30):
                    app.processEvents()
                    time.sleep(0.004)

            def observe_transition(page, fading=(), revealing=(), timeout=1.4):
                # Drive Qt timers while sampling, and prove a real animated midpoint existed.
                seen_fade = False
                seen_reveal = False
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.004)
                    for card in fading:
                        effect = card.graphicsEffect()
                        if effect is not None and 0.0 < effect.opacity() < 1.0:
                            seen_fade = True
                    for widget in revealing:
                        effect = widget.graphicsEffect()
                        if effect is not None and 0.0 < effect.opacity() < 1.0:
                            seen_reveal = True
                    settled = (
                        not page._pool_anim_groups
                        and page.expansion.graphicsEffect() is None
                        and all(card.graphicsEffect() is None for card in page._pool_cards)
                    )
                    if settled:
                        return seen_fade, seen_reveal
                raise AssertionError("pool transition did not settle")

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
                preferences = GachaPreferences(Path(folder) / "preferences.json")
                return GachaPage(store, settings=settings, preferences=preferences,
                                 art_bridge=GachaArtBridge(None))

            def assert_readable_styles(target, palette):
                for card in target._pool_cards:
                    foreground, background = pool_type_badge_colors(card.card.pool_id, palette)
                    type_css = card.styleSheet()
                    assert f"color: {foreground}; background: {background};" in type_css, (
                        card.card.pool_id, palette["gold_text"], palette["gold_soft"], type_css,
                    )
                    for tile in card._tiles:
                        tile_css = tile.styleSheet()
                        assert f"color: {palette['muted_text']}; font-size: 11px;" in tile_css, tile_css
                page_css = target.content.styleSheet()
                assert f"QLabel#gachaPoolNavHint {{ color: {palette['muted_text']};" in page_css

            for language in (Language.CHINESE_SIMPLIFIED, Language.ENGLISH):
                cfg.language = language
                theme.set_theme(Theme.DARK)
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(FakeStore(), folder)
                    theme.install(page)
                    page.resize(1480, 1230)
                    page.show()
                    pump()
                    labels = expected_type_labels[language]
                    assert (page.total_label.text(), page.five_label.text()) == ("449", "8"), page._summary
                    assert (page.average_label.text(), page.average_up_label.text()) == ("49.25", "79.67"), page._summary
                    assert page.overview.cells["four"].text() == "143"
                    assert page.overview.cells["crystals"].text() == "71,840"
                    assert len(page._pool_cards) == 5
                    assert len(page.findChildren(SilverPoolCard)) == 5
                    assert_readable_styles(page, gacha_palette())
                    for card in page._pool_cards:
                        assert card.type_label.isVisible()
                        assert card.type_label.text() == labels[card.card.pool_id]
                        assert labels[card.card.pool_id] in card.type_label.accessibleName()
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
                        # Import/export/delete/sync live in the toolbar and
                        # settings menu, never as a second row of buttons.
                        menu_actions = page.settings_button.menu().actions()
                        assert [action for action in (
                            page.import_action, page.export_action, page.remove_action
                        )] == [action for action in menu_actions if action in (
                            page.import_action, page.export_action, page.remove_action
                        )]
                        assert not hasattr(page, "actions_grid")
                        if width == 1480:
                            assert pools == 3, (language, width, pools)
                        else:
                            assert 1 <= pools <= 3, (language, width, pools)
                        if width == 620:
                            assert pools == 1, (language, width, pools)

                    # Expanded state: one active card, tabbed analytics and history
                    # inside the same adaptive scroll surface.
                    page._select_pool(page._selected_pool)
                    old_target = next(card for card in page._pool_cards if card.expanded)
                    others = [card for card in page._pool_cards if card is not old_target]
                    assert page.pool_nav.isVisible()
                    assert [button.text() for button in page.pool_nav.findChildren(QPushButton)] == [
                        str(card.card.name) for card in others
                    ]
                    assert old_target.graphicsEffect() is None
                    assert page.expansion.graphicsEffect() is not None
                    assert page.expansion.maximumHeight() == 0
                    assert all(card.isVisible() and card.graphicsEffect() is not None for card in others)
                    seen_fade, seen_reveal = observe_transition(page, others, [page.expansion])
                    assert seen_fade and seen_reveal
                    assert all(
                        not card.isVisible() and card.width() == 0 and card.graphicsEffect() is None
                        for card in others
                    )
                    assert all(card.maximumHeight() == 16777215 for card in page._pool_cards)
                    assert page.expansion.isVisible() and page.expansion.graphicsEffect() is None
                    assert page.expansion.maximumHeight() == 16777215 and page.expansion.height() > 0
                    assert all(
                        card.type_label.text() == pool_type_label(card.card.pool_id)
                        for card in page._pool_cards
                    )
                    assert all(
                        card.type_label.text() == labels[card.card.pool_id]
                        for card in page._pool_cards
                    )
                    assert old_target.type_label.isVisible()
                    assert labels[old_target.card.pool_id] in old_target.type_label.accessibleName()
                    page_style = page.content.styleSheet()
                    assert gacha_palette()["violet"] in page_style
                    assert "#0078d4" not in page_style.lower()
                    assert gacha_palette()["violet"] in page.refresh_button.styleSheet()
                    pump()
                    # The reveal must settle the enclosing card's layout, not
                    # merely make the expansion nonzero-height inside it.
                    expansion_bounds = page.expansion.geometry()
                    expanded_card = page.expansion.parentWidget()
                    assert expanded_card is not None and expanded_card.expanded
                    assert expanded_card.height() >= expansion_bounds.bottom() + 1, expansion_bounds
                    assert page.pool_card.height() >= expansion_bounds.bottom() + 1, expansion_bounds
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
                    new_target = next(card for card in page._pool_cards if card.card.name == "限时独白")
                    assert old_target.isVisible() and old_target.graphicsEffect() is not None
                    assert not old_target.expanded
                    assert new_target.isVisible() and new_target.expanded and new_target.graphicsEffect() is None
                    assert page.expansion.graphicsEffect() is not None and page.expansion.maximumHeight() == 0
                    untouched = [
                        card for card in page._pool_cards if card not in (old_target, new_target)
                    ]
                    assert all(
                        not card.isVisible() and card.width() == 0 and card.graphicsEffect() is None
                        for card in untouched
                    )
                    seen_fade, seen_reveal = observe_transition(page, [old_target], [page.expansion])
                    assert seen_fade and seen_reveal
                    assert not old_target.isVisible() and old_target.width() == 0
                    assert old_target.graphicsEffect() is None and old_target.maximumHeight() == 16777215
                    assert page.expansion.isVisible() and page.expansion.graphicsEffect() is None
                    assert page.expansion.maximumHeight() == 16777215 and page.expansion.height() > 0
                    assert [button.text() for button in page.pool_nav.findChildren(QPushButton)] == [
                        str(card.card.name) for card in page._pool_cards if card is not new_target
                    ]
                    assert page.odds_panel.card.name == "限时独白"
                    assert page.history_view.all_draws == page.odds_panel.card.draws
                    assert all(draw.record.get("pool_id") == "3001" for draw in page.history_view.all_draws)
                    assert page._expanded_pool == "限时独白"
                    assert not hasattr(page, "pool_detail")
                    assert len(page._pool_cards) == 5
                    selected = [card for card in page._pool_cards if card.selected]
                    assert len(selected) == 1 and selected[0].card.name == "限时独白"

                    # Collapsing returns every card in a staggered reveal, without
                    # waiting for an outgoing fade or leaving the expansion ghosted.
                    page._select_pool("限时独白")
                    restoring = [card for card in page._pool_cards if card is not new_target]
                    assert page._expanded_pool is None
                    assert not page.expansion.isVisible()
                    assert new_target.isVisible() and new_target.graphicsEffect() is None
                    assert new_target.maximumHeight() == 16777215
                    assert all(
                        card.isVisible()
                        and card.graphicsEffect() is not None
                        and card.graphicsEffect().opacity() == 0.0
                        and card.maximumHeight() == 0
                        for card in restoring
                    )
                    seen_fade, seen_reveal = observe_transition(page, [], restoring)
                    assert not seen_fade and seen_reveal
                    assert all(
                        card.isVisible() and card.graphicsEffect() is None
                        and card.maximumHeight() == 16777215 and card.width() > 0
                        for card in page._pool_cards
                    )
                    assert all(
                        card.type_label.isVisible()
                        and card.type_label.text() == labels[card.card.pool_id]
                        for card in page._pool_cards
                    )
                    assert not page.pool_nav.isVisible()
                    pump()
                    check_geometry(page, 1480)

                    # Reduced motion keeps the focus semantics and adds/removes
                    # cards immediately, with no graphics effects or animation groups.
                    page.reduced_motion_action.setChecked(True)
                    assert page.preferences.reduced_motion() is True
                    page._select_pool("限时独白")
                    assert page._expanded_pool == "限时独白"
                    assert page._pool_anim_groups == []
                    assert new_target.isVisible() and new_target.expanded
                    assert new_target.graphicsEffect() is None
                    assert all(
                        not card.isVisible() and card.width() == 0
                        and card.graphicsEffect() is None
                        for card in page._pool_cards if card is not new_target
                    )
                    assert page.expansion.isVisible() and page.expansion.graphicsEffect() is None
                    assert page.expansion.maximumHeight() == 16777215
                    assert page.pool_nav.isVisible()

                    other_name = str(old_target.card.name)
                    page._select_pool(other_name)
                    assert page._expanded_pool == other_name and page._pool_anim_groups == []
                    assert old_target.isVisible() and old_target.expanded
                    assert old_target.graphicsEffect() is None
                    assert all(
                        not card.isVisible() and card.width() == 0
                        and card.graphicsEffect() is None
                        for card in page._pool_cards if card is not old_target
                    )
                    assert page.expansion.isVisible() and page.expansion.graphicsEffect() is None
                    assert [button.text() for button in page.pool_nav.findChildren(QPushButton)] == [
                        str(card.card.name) for card in page._pool_cards if card is not old_target
                    ]

                    page._select_pool("限时独白")
                    assert new_target.isVisible() and new_target.expanded
                    assert page._pool_anim_groups == []
                    page.reduced_motion_action.setChecked(False)
                    assert page.preferences.reduced_motion() is False

                    theme.set_theme(Theme.LIGHT)
                    page.resize(900, 1100)
                    pump()
                    assert_readable_styles(page, gacha_palette(False))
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

            for language, expected in expected_type_labels.items():
                cfg.language = language
                with tempfile.TemporaryDirectory() as folder:
                    unknown_page = make_page(UnknownStore(), folder)
                    theme.install(unknown_page)
                    unknown_page.resize(900, 1000)
                    unknown_page.show()
                    pump()
                    assert len(unknown_page._pool_cards) == 1
                    card = unknown_page._pool_cards[0]
                    assert card.card.pool_id == "9999"
                    assert card.type_label.text() == ""
                    assert not card.type_label.isVisible()
                    assert card.type_label.accessibleName() == ""
                    assert card._grid.indexOf(card.type_label) == -1
                    assert card.title_button.accessibleName().startswith(card.card.name)
                    assert card._grid.itemAtPosition(1, 0).widget() is card.summary_row
                    unknown_page._select_pool(str(card.card.name))
                    pump()
                    assert card.expanded and card.type_label.text() == ""
                    assert not card.type_label.isVisible()
                    assert card._grid.indexOf(card.type_label) == -1
                    if card._wide:
                        assert card._grid.itemAtPosition(0, 1).widget() is card.summary_row
                        assert card._grid.itemAtPosition(2, 0).widget() is card._expansion
                    else:
                        assert card._grid.itemAtPosition(1, 0).widget() is card.summary_row
                        assert card._grid.itemAtPosition(3, 0).widget() is card._expansion
                    card.resize(560, card.height())
                    card._apply_layout()
                    assert not card._wide
                    assert card._grid.itemAtPosition(1, 0).widget() is card.summary_row
                    assert card._grid.itemAtPosition(3, 0).widget() is card._expansion
                    assert not any(label in card.accessibleName() for label in expected.values())
                    assert not any(label in card.type_label.accessibleName() for label in expected.values())
                    unknown_page.shutdown()
                    unknown_page.hide()
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("OK_SPA_REDUCED_MOTION", None)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")


class GachaMotionLifecycleTest(unittest.TestCase):
    """Pending pool-motion launches must never outlive their Qt targets."""

    def test_pending_motion_callbacks_are_cancelled_on_teardown_and_rebuild(self):
        script = textwrap.dedent(
            """
            import sys
            import tempfile
            import time
            import traceback
            from datetime import datetime, timedelta
            from pathlib import Path

            from PySide6.QtCore import QCoreApplication, QEvent, QSettings
            from PySide6.QtWidgets import QApplication

            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.kit.theme import Theme, theme
            from src import gacha_analysis as ga
            from src.gacha_art_ui import GachaArtBridge
            from src.gacha_page import GachaPage
            from src.gacha_preferences import GachaPreferences

            uncaught = []

            def record_uncaught(exc_type, exc, tb):
                text = "".join(traceback.format_exception(exc_type, exc, tb))
                uncaught.append(text)
                sys.__stderr__.write("UNCAUGHT CALLBACK:\\n" + text)
                sys.__stderr__.flush()

            sys.excepthook = record_uncaught
            app = QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            MAX_HEIGHT = 16777215

            plans = {
                "2001": (9, {3: (3, "星辉旅人")}),
                "3001": (7, {7: (4, "群星动机")}),
            }
            names = {0: ("微光结晶", "道具"), 1: ("星尘", "道具")}
            rows = []
            at = datetime(2026, 10, 1, 20, 0, 0)
            for pool_id, (total, fives) in plans.items():
                for pull in range(1, total + 1):
                    if pull in fives:
                        level, name = fives[pull]
                        item_type = "动机" if pool_id == "3001" else "角色"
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

            def advance(ms):
                deadline = time.monotonic() + ms / 1000.0
                while True:
                    app.processEvents()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()
                    if time.monotonic() >= deadline:
                        return
                    time.sleep(0.003)

            def wait_settled(page, timeout=2.5):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    app.processEvents()
                    if (not page._pool_anim_groups
                            and not getattr(page, "_pool_motion_timers", [])
                            and page.expansion.graphicsEffect() is None
                            and all(card.graphicsEffect() is None for card in page._pool_cards)):
                        return
                    time.sleep(0.003)
                raise AssertionError("pool motion did not settle")

            def make_page(folder):
                settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                preferences = GachaPreferences(Path(folder) / "preferences.json")
                assert preferences.path.parent == Path(folder)
                assert preferences.reduced_motion() is False
                page = GachaPage(FakeStore(), settings=settings, preferences=preferences,
                                 art_bridge=GachaArtBridge(None))
                theme.install(page)
                page.resize(1480, 1100)
                page.show()
                advance(30)
                assert len(page._pool_cards) == 2
                return page

            def assert_normal_paint(page):
                assert page._pool_motion_timers == []
                assert page._pool_motion_callbacks == {}
                assert page._pool_anim_groups == []
                assert page.expansion.graphicsEffect() is None
                assert page.expansion.maximumHeight() == MAX_HEIGHT
                assert all(card.graphicsEffect() is None for card in page._pool_cards)
                assert all(card.maximumHeight() == MAX_HEIGHT for card in page._pool_cards)

            def assert_expanded(page, name):
                assert page._expanded_pool == name
                assert_normal_paint(page)
                target = next(card for card in page._pool_cards if str(card.card.name) == name)
                others = [card for card in page._pool_cards if card is not target]
                assert target.isVisible() and target.expanded
                assert page.expansion.isVisible()
                assert page.expansion.height() > 0, (
                    name, target._wide, target.geometry().getRect(),
                    target.sizeHint().width(), target.sizeHint().height(),
                    page.expansion.geometry().getRect(),
                    page.expansion.sizeHint().width(), page.expansion.sizeHint().height(),
                    [(target._grid.itemAt(i).widget().objectName(), target._grid.itemAt(i).geometry().getRect())
                     for i in range(target._grid.count())
                     if target._grid.itemAt(i).widget() is not None],
                )
                assert page.pool_nav.isVisible()
                assert all(
                    not card.isVisible() and card.width() == 0 and not card.expanded
                    for card in others
                )

            def assert_collapsed(page):
                assert page._expanded_pool is None
                assert_normal_paint(page)
                assert not page.expansion.isVisible()
                assert not page.pool_nav.isVisible()
                assert all(
                    card.isVisible() and card.width() > 0 and not card.expanded
                    for card in page._pool_cards
                )

            for theme_value in (Theme.DARK, Theme.LIGHT):
                theme.set_theme(theme_value)

                # A pending 55ms focus launch must not run after shutdown+delete.
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(folder)
                    first = page._pool_cards[0]
                    name = str(first.card.name)
                    page._select_pool(name)
                    assert page.expansion.graphicsEffect() is not None
                    assert page.expansion.maximumHeight() == 0
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    advance(260)

                # A pending 35ms return launch must not run after shutdown+delete.
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(folder)
                    first = page._pool_cards[0]
                    name = str(first.card.name)
                    page._select_pool(name)
                    wait_settled(page)
                    page._select_pool(name)
                    restoring = [card for card in page._pool_cards if card is not first]
                    assert restoring
                    assert all(
                        card.graphicsEffect() is not None
                        and card.graphicsEffect().opacity() == 0.0
                        and card.maximumHeight() == 0
                        for card in restoring
                    )
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    advance(260)

                # shutdown() itself invalidates pending launches and settles paint state.
                for motion in ("expand", "collapse"):
                    with tempfile.TemporaryDirectory() as folder:
                        page = make_page(folder)
                        first = page._pool_cards[0]
                        name = str(first.card.name)
                        if motion == "collapse":
                            page._select_pool(name)
                            wait_settled(page)
                        token = page._pool_motion_token
                        page._select_pool(name)
                        assert len(page._pool_motion_timers) == 1
                        assert len(page._pool_motion_callbacks) == 1
                        page.shutdown()
                        assert page._pool_motion_token > token
                        assert_normal_paint(page)
                        page.hide()
                        page.deleteLater()
                        advance(80)

                # Rapid expand -> switch -> collapse, then cancel a pending return
                # by reopening another target. Only the last action may settle.
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(folder)
                    a = str(page._pool_cards[0].card.name)
                    b = str(page._pool_cards[1].card.name)
                    page._select_pool(a)
                    page._select_pool(b)
                    assert page._expanded_pool == b
                    page._select_pool(b)
                    wait_settled(page)
                    assert_collapsed(page)

                    page._select_pool(a)
                    wait_settled(page)
                    assert_expanded(page, a)
                    page._select_pool(a)
                    assert page._pool_motion_timers
                    page._select_pool(b)
                    wait_settled(page)
                    assert_expanded(page, b)
                    page._select_pool(b)
                    wait_settled(page)
                    assert_collapsed(page)

                    # Reduced motion while a reveal is pending reaches its final
                    # state immediately and leaves no queued callback behind.
                    page._select_pool(a)
                    assert page._pool_motion_timers
                    page.reduced_motion_action.setChecked(True)
                    assert page.preferences.reduced_motion() is True
                    assert page._expanded_pool == a
                    assert_normal_paint(page)
                    target = next(card for card in page._pool_cards if str(card.card.name) == a)
                    assert target.isVisible() and target.expanded
                    assert page.expansion.isVisible() and page.expansion.height() > 0
                    assert all(
                        not card.isVisible() and card.width() == 0
                        for card in page._pool_cards if card is not target
                    )
                    page.reduced_motion_action.setChecked(False)
                    assert page.preferences.reduced_motion() is False
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    advance(80)

                # Rebuilding cards during either delayed launch replaces the old
                # targets and must leave the new page in the matching final state.
                with tempfile.TemporaryDirectory() as folder:
                    page = make_page(folder)
                    a = str(page._pool_cards[0].card.name)
                    page._select_pool(a)
                    assert page._pool_motion_timers
                    page.refresh()
                    wait_settled(page)
                    assert_expanded(page, a)

                    page._select_pool(a)
                    assert page._pool_motion_timers
                    page.refresh()
                    wait_settled(page)
                    assert_collapsed(page)
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    advance(80)

            if uncaught:
                print("MOTION-LIFECYCLE-FAILED", flush=True)
                raise SystemExit(1)
            print("MOTION-LIFECYCLE-OK", flush=True)
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("OK_SPA_REDUCED_MOTION", None)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        output = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("MOTION-LIFECYCLE-OK", result.stdout, output)
        for marker in ("Traceback (most recent call last)", "RuntimeError", "already deleted", "Uncaught exception"):
            self.assertNotIn(marker, result.stdout, output)
            self.assertNotIn(marker, result.stderr, output)


if __name__ == "__main__":
    unittest.main()
