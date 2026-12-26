import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


COMMON = textwrap.dedent(
    """
    import tempfile
    import time
    from datetime import datetime, timedelta
    from pathlib import Path

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    import src.gacha_page as page_module
    from src.gacha_page import GachaPage
    from src.gacha_history_ui import BATCH, ROW_ESTIMATE, GachaRecordRow
    from src.gacha_art_ui import GachaArtBridge
    from src.gacha_visuals import GachaEventRow, gacha_palette
    from ok.ui.qt.common.config import Language, cfg

    cfg.language = Language.CHINESE_SIMPLIFIED

    def pump(rounds=30):
        for _ in range(rounds):
            app.processEvents()
            time.sleep(0.004)

    def make_records(total):
        rows = []
        start = datetime(2026, 1, 1, 12, 0, 0)
        for index in range(total):
            rows.append({
                "id": f"history-{index}", "pool_id": "2001", "pool_name": "限时剧目",
                "name": f"旅人{index:04d}", "item_type": "角色",
                "time": (start + timedelta(minutes=index)).strftime("%Y-%m-%d %H:%M:%S"),
                "level": 4, "rarity": 5, "is_up": index % 2 == 0, "uid": "10001",
                "seen_order": index,
            })
        return rows

    class FakeStore:
        def __init__(self, records):
            self.records = records

        def accounts(self):
            return ["10001"]

        def load(self, uid):
            return self.records

    def make_page(folder, records):
        settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
        return GachaPage(FakeStore(records), settings=settings, art_bridge=GachaArtBridge(None))
    """
)
class GachaHistoryPageTest(unittest.TestCase):
    """Exercise the real month-grouped, lazy history in an offscreen Qt process."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-c", COMMON + textwrap.dedent(body)],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def test_history_is_lazy_grouped_and_preserves_full_statistics(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                page = make_page(folder, make_records(95))
                page.resize(1100, 1000)
                page.show()
                pump()
                # The upstream layout keeps analytics/history inside the active card.
                page._select_pool(page._selected_pool)
                pump()
                view = page.history_view

                # Only one 32-record batch is materialised initially; overview
                # figures still describe all 95 pulls.
                assert BATCH == 32
                assert len(view.all_draws) == 95
                assert (view.offset_records, view.loaded_records, view.total_records) == (0, 32, 95)
                assert view.row_model.rowCount() == 33  # one month banner + first batch
                assert view.status_text == "向下滚动查看更多", view.status_text
                assert view.findChildren(GachaRecordRow) == []
                view.reset_paint_log()
                view.grab()
                pump()
                painted = view.rendered_row_keys()
                assert 0 < len(painted) < 32, len(painted)
                assert len(set(painted)) == len(painted)
                cells = page.overview.cells
                assert (cells["total"].text(), cells["five"].text()) == ("95", "95")
                assert (cells["avg5"].text(), cells["avg_up"].text()) == ("1.00", "1.98")
                assert len(page.findChildren(GachaEventRow)) == 0  # old event wall is gone

                # Scrolling down appends bounded batches; 32 -> 64 -> 95.
                assert view.load_more_down() is True
                assert (view.offset_records, view.loaded_records) == (0, 64)
                assert view.row_model.rowCount() == 65
                assert view.status_text == "向下滚动查看更多"
                assert view.load_more_down() is True
                assert (view.offset_records, view.loaded_records) == (0, 95)
                assert view.row_model.rowCount() == 96
                assert view.status_text == "已显示全部 95 条", view.status_text
                assert view.load_more_down() is False
                pump()

                scroll_bar = view.scroll.verticalScrollBar()
                assert scroll_bar.maximum() > 0
                scroll_bar.setValue(scroll_bar.maximum())
                pump()
                view.reset_paint_log()
                view.grab()
                pump()
                tail_painted = view.rendered_row_keys()
                assert 0 < len(tail_painted) < 32, len(tail_painted)
                assert view.indexAt(view.viewport().rect().center()).isValid()
                assert view.status_text == "已显示全部 95 条", view.status_text
                assert (cells["total"].text(), cells["five"].text()) == ("95", "95")

                # The mode switch is a view filter only and never changes stats.
                # Default is five-star only; choose all to exercise a rebuild.
                page._set_history_mode("all")
                pump()
                assert page.history_all_button.isChecked() and not page.history_five_button.isChecked()
                assert len(view.display_draws) == 95
                # Switching filters keeps the reader's anchor in the long list;
                # the delegate still paints only the visible tail.
                assert scroll_bar.value() > ROW_ESTIMATE, (
                    "mode switch must restore the anchor after layout",
                    scroll_bar.value(), scroll_bar.maximum(), view.start, view.end)
                view.reset_paint_log()
                view.grab()
                pump()
                assert 0 < len(view.rendered_row_keys()) < 32
                assert view.rendered_header_keys() == []
                # The mode switch starts a new window around the same record;
                # scrolling upward reveals earlier batches without jumping.
                assert view.offset_records > 0
                assert view.status_text == "上下滚动查看更多"
                rounds = 0
                while view.offset_records > 0 and rounds < 4:
                    assert view.load_more_up() is True
                    pump()
                    rounds += 1
                assert view.offset_records == 0 and rounds <= 4
                scroll_bar.setValue(0)
                pump()
                assert scroll_bar.value() == 0 and view._first_visible_index() == 0
                view.reset_paint_log()
                view.grab()
                pump()
                # With no artwork available the month header is typography only,
                # so it is visible but no art-painted banner key is logged.
                assert view.rendered_header_keys() == []
                first_item = view.row_model.item(view._first_visible_index())
                assert first_item is not None and first_item[0] == "header"
                assert 0 < len(view.rendered_row_keys()) < 32
                assert view.status_text == "已显示全部 95 条"
                page._set_history_mode("top")
                pump()
                assert page.history_five_button.isChecked() and not page.history_all_button.isChecked()
                assert len(view.display_draws) == 95
                assert (cells["total"].text(), cells["five"].text()) == ("95", "95")
                assert page._summary["total_pulls"] == 95
                page.shutdown()
                page.deleteLater()
                pump()
            """
        )

    def test_two_thousand_records_never_materialise_the_whole_history(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                page = make_page(folder, make_records(2000))
                page.resize(900, 1000)
                page.show()
                pump()
                page._select_pool(page._selected_pool)
                pump()
                view = page.history_view
                assert page._summary["total_pulls"] == 2000
                assert len(view.all_draws) == 2000
                assert page.overview.cells["total"].text() == "2,000", page.overview.cells["total"].text()
                assert page.overview.cells["five"].text() == "2,000"
                assert (view.offset_records, view.loaded_records, view.total_records) == (0, 32, 2000)
                assert view.row_model.rowCount() == 33
                assert view.status_text == "向下滚动查看更多"
                assert view.findChildren(GachaRecordRow) == []
                view.reset_paint_log()
                view.grab()
                pump()
                assert 0 < len(view.rendered_row_keys()) <= BATCH
                assert len(view.rendered_row_keys()) < 2000
                for expected in (64, 96, 128):
                    assert view.load_more_down() is True
                    assert view.loaded_records == expected
                    assert view.row_model.rowCount() == expected + 1
                assert view.row_model.rowCount() < 2001
                assert view.status_text == "向下滚动查看更多"
                assert len(page._pool_cards) == 1
                assert len(page._pool_cards[0].findChildren(GachaRecordRow)) == 0
                page.shutdown()
            """
        )

    def test_history_paints_ready_art_only_and_keeps_meter_semantics_safe(self):
        self._run_script(
            """
            from PySide6.QtCore import QRectF
            from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

            class ReadyBridge:
                def __init__(self):
                    self.calls = []
                    self.pixmap = QPixmap(16, 16)
                    self.pixmap.fill(QColor("#33aa66"))

                def cached(self, name, kind):
                    self.calls.append((name, kind))
                    return self.pixmap if name and kind in ("avatar", "banner") else None

                def subscribe(self, name, kind, callback):
                    return self.cached(name, kind)

                def focus(self, name, kind):
                    return None

                def is_failed(self, name, kind):
                    return False

            with tempfile.TemporaryDirectory() as folder:
                page = make_page(folder, make_records(8))
                page.resize(900, 760)
                page.show()
                pump()
                page._select_pool(page._selected_pool)
                pump()
                view = page.history_view
                assert view.loaded_records == 8

                # Identity is per record, never the shared month-group key.
                keys = [view.record_key_of(draw) for draw in view.display_draws]
                assert len(keys) == len(set(keys)) == 8
                assert all(key.startswith("history-") for key in keys)

                # Missing history: the known lower bound gets >= and never a
                # misleading "super lucky"/"super unlucky" verdict badge.
                bounded = next(draw for draw in view.display_draws if draw.interval is None)
                label = view.meter_label(bounded)
                assert label.startswith("≥") and label.endswith("抽"), label
                assert "超" not in label
                precise = next(draw for draw in view.display_draws if draw.interval is not None)
                assert "超欧" in view.meter_label(precise)
                assert page.history_view.meter_for(bounded).tooltip

                # Expanding affects exactly the clicked record, not its month.
                view.expanded.add(view.record_key_of(bounded))
                expanded_index = precise_index = None
                for row in range(view.row_model.rowCount()):
                    item = view.row_model.item(row)
                    if item[0] != "row":
                        continue
                    if item[1] is bounded:
                        expanded_index = view.row_model.index(row, 0)
                    if item[1] is precise:
                        precise_index = view.row_model.index(row, 0)
                assert expanded_index is not None and precise_index is not None
                assert view.size_for(expanded_index).height() > 62
                assert view.size_for(precise_index).height() == 62
                assert view.findChildren(GachaRecordRow) == []

                # Offline/no bridge: typographic month header and rarity badges
                # only; no art key is logged and no placeholder is painted.
                view.expanded.clear()
                view.reset_paint_log()
                view.grab()
                pump()
                assert view.rendered_header_keys() == []
                assert 0 < len(view.rendered_row_keys()) <= 8

                image = QImage(24, 24, QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(QColor(0, 0, 0, 0))
                painter = QPainter(image)
                try:
                    attempt = view.row_delegate._draw_art(
                        painter, None, QRectF(0, 0, 24, 24), "No art", "banner", radius=4.0)
                    assert attempt is False
                finally:
                    painter.end()
                assert image.pixelColor(12, 12).alpha() == 0

                # Once the bridge supplies decoded art, header and avatar paths
                # actually paint and are recorded as ready artwork.
                ready = ReadyBridge()
                view.bridge = ready
                view._art_requested.clear()
                view.reset_paint_log()
                view.grab()
                pump()
                assert view.rendered_header_keys(), "ready banner was not painted"
                assert ("banner" in [kind for _name, kind in ready.calls])
                assert ("avatar" in [kind for _name, kind in ready.calls])

                page.shutdown()
                page.deleteLater()
                pump()
            """
        )

    def test_history_focus_overlay_surface_ink_survives_live_theme_changes(self):
        """The fixed deep focus panel must never inherit light-theme ink.

        Regression: opening the real enlarged history overlay in light mode left
        the title and delegate text at #52525b/#18181b over the fixed #1d1a29
        panel (2.21:1 and 1.21:1).  Checking only palette roles misses it, so
        this renders the real page/widgets and measures the pixels over the
        fixed panel, across live LIGHT -> DARK -> LIGHT while open, and after
        closing/reopening into the normal expanded history panel.
        """
        self._run_script(
            """
            from PySide6.QtCore import QPoint, QRect
            from PySide6.QtGui import QColor, QImage, QPixmap

            from ok.ui.qt.kit.theme import Theme, contrast_ratio, theme

            class HeroBridge:
                def __init__(self):
                    self.banner = QPixmap(160, 160)
                    self.banner.fill(QColor("#d94a4a"))
                    self.avatar = QPixmap(48, 48)
                    self.avatar.fill(QColor("#33d17a"))
                    self.calls = []

                def cached(self, name, kind):
                    self.calls.append((name, kind))
                    if kind == "banner":
                        return self.banner
                    if kind == "avatar":
                        return self.avatar
                    return None

                def subscribe(self, name, kind, callback):
                    return self.cached(name, kind)

                def focus(self, name, kind):
                    return None

                def is_failed(self, name, kind):
                    return False

            def rect_in(widget, panel):
                return QRect(widget.mapTo(panel, QPoint(0, 0)), widget.size())

            def contrast_pixels(image, rect, background, minimum=4.5):
                count = 0
                best = 0.0
                for y in range(max(0, rect.top()), min(image.height(), rect.bottom() + 1)):
                    for x in range(max(0, rect.left()), min(image.width(), rect.right() + 1)):
                        ratio = contrast_ratio(image.pixelColor(x, y), background)
                        best = max(best, ratio)
                        if ratio >= minimum:
                            count += 1
                return count, best

            def dominant_pixel(image, rect):
                counts = {}
                for y in range(max(0, rect.top()), min(image.height(), rect.bottom() + 1)):
                    for x in range(max(0, rect.left()), min(image.width(), rect.right() + 1)):
                        color = image.pixelColor(x, y)
                        counts[color.rgb()] = counts.get(color.rgb(), 0) + 1
                return QColor(max(counts, key=counts.get))

            def row_text_rects(row_rect):
                rect = row_rect.adjusted(1, 1, -3, -1)
                name_left = rect.left() + 11 + 34 + 10
                name_rect = QRect(int(name_left), rect.top() + 6, 110, 23)
                sub_rect = QRect(int(name_left), rect.top() + 28, 120, 18)
                badge_rect = QRect(rect.left() + 11, rect.top() + 7, 34, 34)
                return name_rect, sub_rect, badge_rect

            def assert_row_ink(image, row_rect, background, tag, *, overlay):
                name_rect, sub_rect, badge_rect = row_text_rects(row_rect)
                count, best = contrast_pixels(image, name_rect, background)
                assert count >= 100 and best >= 4.5, (tag, "row primary", count, round(best, 2))
                count, best = contrast_pixels(image, sub_rect, background)
                assert count >= 100 and best >= 4.5, (tag, "row secondary", count, round(best, 2))
                green = 0
                for y in range(badge_rect.top(), badge_rect.bottom() + 1):
                    for x in range(badge_rect.left(), badge_rect.right() + 1):
                        color = image.pixelColor(x, y)
                        if color.green() > 150 and color.red() < 120 and color.blue() < 160:
                            green += 1
                assert green >= 900, (tag, "avatar artwork", green)
                if overlay:
                    assert background.name().lower() == "#292735", (tag, background.name())

            def assert_banner_fade(image, header_rect, tag):
                # Mirrors the production delegate geometry: opaque banner plateau
                # starts at 34%, with the first third fading from the row surface.
                x0 = header_rect.x() + 1
                y0 = header_rect.y() + 1
                width = header_rect.width() - 4
                height = header_rect.height() - 2
                banner_w = 196.0 if width > 560 else min(196.0, max(96.0, width * 0.44))
                banner_h = min(64.0, height - 16.0)
                bx = x0 + width - 10.0 - banner_w
                midy = int(round(y0 + height / 2.0))
                left = int(round(bx))
                art = QColor("#d94a4a")
                ref = image.pixelColor(left - 5, midy)
                assert ref.name().lower() == "#292735", (tag, "header background", ref.name())
                for off in (0, 1, 2):
                    pixel = image.pixelColor(left + off, midy)
                    assert max(abs(pixel.red() - ref.red()), abs(pixel.green() - ref.green()),
                               abs(pixel.blue() - ref.blue())) <= 4, (tag, off, pixel.name(), ref.name())
                fade_end = int(bx + banner_w * 0.34)
                for x in range(left, fade_end + 1):
                    pixel = image.pixelColor(x, midy)
                    for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                              (ref.red(), ref.green(), ref.blue()),
                                              (art.red(), art.green(), art.blue())):
                        assert min(base, ink) - 4 <= got <= max(base, ink) + 4, (
                            tag, x, pixel.name(), ref.name(), "fade outside row-bg..art")
                    assert pixel.green() >= ref.green() - 1.0, (tag, x, pixel.name())
                x55 = int(round(bx + 0.55 * banner_w * 0.34))
                pixel = image.pixelColor(x55, midy)
                effective = 0.65 * (130.0 / 255.0)
                for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                          (ref.red(), ref.green(), ref.blue()),
                                          (art.red(), art.green(), art.blue())):
                    assert abs(got - (base * (1.0 - effective) + ink * effective)) <= 5, (tag, x55)
                for off in (80, 100, 120, 160, 190):
                    pixel = image.pixelColor(int(round(bx + off)), midy)
                    for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                              (ref.red(), ref.green(), ref.blue()),
                                              (art.red(), art.green(), art.blue())):
                        assert abs(got - (base * 0.35 + ink * 0.65)) <= 4, (
                            tag, off, pixel.name(), "opaque banner plateau")
                    assert max(abs(pixel.red() - ref.red()), abs(pixel.green() - ref.green()),
                               abs(pixel.blue() - ref.blue())) >= 60, (tag, off, pixel.name())
                assert banner_h > 0.0

            def assert_overlay(tag):
                overlay = page._history_overlay
                assert overlay.is_open and overlay.isVisible(), tag
                panel = overlay.panel
                # Render the whole page, never an isolated child widget, so the
                # pixels include the same scrim/composition as production.
                image = page.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                panel_origin = panel.mapTo(page, QPoint(0, 0))
                background = image.pixelColor(panel_origin + QPoint(panel.width() // 2, 6))
                assert background.name().lower() == "#1d1a29", (tag, "panel background", background.name())

                title_rect = rect_in(page.history_title, page)
                count, best = contrast_pixels(image, title_rect, background)
                assert count >= 40 and best >= 7.0, (tag, "title ink", count, round(best, 2))

                for name in ("history_five_button", "history_all_button", "history_zoom_button"):
                    button = getattr(page, name)
                    rect = rect_in(button, page)
                    local_background = dominant_pixel(image, rect)
                    count, best = contrast_pixels(image, rect, local_background)
                    assert count >= 20 and best >= 4.5, (
                        tag, name, local_background.name(), count, round(best, 2))

                assert page.history_view.status_label.styleSheet() != "", (tag, "status ink")
                assert page.history_view.empty_label.styleSheet() != "", (tag, "empty ink")

                view = page.history_view
                origin = view.viewport().mapTo(page, QPoint(0, 0))
                rows = [index for index in range(view.row_model.rowCount())
                        if view.row_model.item(index)[0] == "row"]
                headers = [index for index in range(view.row_model.rowCount())
                           if view.row_model.item(index)[0] == "header"]
                assert len(rows) >= 3 and headers, (tag, rows, headers)
                header_rect = view.visualRect(view.row_model.index(headers[0], 0)).translated(origin)
                assert_banner_fade(image, header_rect, tag)
                for index in rows[:2]:
                    row_rect = view.visualRect(view.row_model.index(index, 0)).translated(origin)
                    row_background = dominant_pixel(image, row_rect)
                    assert_row_ink(image, row_rect, row_background, f"{tag}/row{index}", overlay=True)

            def assert_closed(tag, expected_bg):
                overlay = page._history_overlay
                assert not overlay.is_open and not overlay.isVisible(), tag
                assert page.history_title.text() == "抽卡记录", (tag, page.history_title.text())
                assert not page.history_zoom_button.isChecked(), tag
                assert page.history_view.window() is page, tag
                assert page.history_card.parent() is page.history_panel, tag
                assert page.history_view.empty_label.styleSheet() == "", tag
                assert page.history_view.status_label.styleSheet() == "", tag
                panel = page.history_panel
                image = page.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                panel_origin = panel.mapTo(page, QPoint(0, 0))
                panel_background = image.pixelColor(panel_origin + QPoint(panel.width() // 2, 4))
                assert panel_background.name().lower() == expected_bg.lower(), (
                    tag, "restored panel", panel_background.name())
                title_rect = rect_in(page.history_title, page)
                count, best = contrast_pixels(image, title_rect, panel_background)
                assert count >= 20 and best >= 4.5, (tag, "restored title", count, round(best, 2))
                view = page.history_view
                origin = view.viewport().mapTo(page, QPoint(0, 0))
                rows = [index for index in range(view.row_model.rowCount())
                        if view.row_model.item(index)[0] == "row"]
                assert rows, tag
                row_rect = view.visualRect(view.row_model.index(rows[0], 0)).translated(origin)
                row_background = dominant_pixel(image, row_rect)
                assert row_background.name().lower() not in ("#1d1a29", "#292735"), (
                    tag, "normal row still on overlay surface", row_background.name())
                assert_row_ink(image, row_rect, row_background, f"{tag}/row", overlay=False)

            with tempfile.TemporaryDirectory() as folder:
                theme.set_theme(Theme.LIGHT)
                settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                page = GachaPage(FakeStore(make_records(8)), settings=settings, art_bridge=GachaArtBridge(None))
                theme.install(page)
                page.resize(1100, 900)
                page.show()
                pump(80)
                page.history_view.bridge = HeroBridge()
                page._select_pool(page._selected_pool)
                pump(80)

                page.history_zoom_button.click()
                pump(80)
                assert_overlay("light-open")
                theme.set_theme(Theme.DARK)
                pump(80)
                assert_overlay("dark-open")
                theme.set_theme(Theme.LIGHT)
                pump(80)
                assert_overlay("light-open-after-toggle")

                page.history_zoom_button.click()
                pump(80)
                assert_closed("light-closed", gacha_palette()["surface_alt"])
                theme.set_theme(Theme.DARK)
                pump(80)
                assert_closed("dark-closed", gacha_palette()["surface_alt"])
                page.history_zoom_button.click()
                pump(80)
                assert_overlay("dark-reopen")
                theme.set_theme(Theme.LIGHT)
                pump(80)
                assert_overlay("light-reopen-after-toggle")
                page.history_zoom_button.click()
                pump(80)
                assert_closed("light-closed-again", gacha_palette()["surface_alt"])

                page.shutdown()
                page.hide()
                page.deleteLater()
                pump()
            """
        )

    def test_month_banner_fade_preserves_row_background_and_aspect(self):
        """The month banner fade must not punch a bright slab into the row.

        Regression: DestinationOut on the live viewport erased the row
        background beneath the banner too, exposing the view's fallback base
        colour (#ffffff light / #333333-#393939 dark) as a vertical bar at the
        left edge instead of the real panel colour (#f7f6fa / #2e2e37).
        The banner is now faded on a private transparent layer, so its left
        edge must stay on the row background, blend only toward the artwork,
        keep the 0.65 opacity / 34% fade, and keep its uniform cover scale.
        """
        self._run_script(
            """
            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

            from ok.ui.qt.kit.theme import Theme, theme

            class HeroBridge:
                def __init__(self, pixmap):
                    self.pixmap = pixmap
                    self.calls = []

                def cached(self, name, kind):
                    self.calls.append((name, kind))
                    return self.pixmap if kind == "banner" else None

                def subscribe(self, name, kind, callback):
                    return self.cached(name, kind)

                def focus(self, name, kind):
                    return None

                def is_failed(self, name, kind):
                    return False

            def solid_pixmap():
                pixmap = QPixmap(160, 160)
                pixmap.fill(QColor("#d94a4a"))
                return pixmap

            def striped_pixmap():
                # Horizontal 10 px bands: after the 1.96x cover scale they
                # must render ~19.6 px tall. A squashed banner would compress
                # them to ~2 px bands.
                pixmap = QPixmap(100, 300)
                painter = QPainter(pixmap)
                for index, y in enumerate(range(0, 300, 10)):
                    painter.fillRect(0, y, 100, 10,
                                     QColor("#f2f2f2") if index % 2 == 0 else QColor("#d94a4a"))
                painter.end()
                return pixmap

            def chan_diff(a, b):
                return max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue()))

            def lum(color):
                return 0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()

            with tempfile.TemporaryDirectory() as folder:
                theme.set_theme(Theme.LIGHT)
                settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                page = GachaPage(FakeStore(make_records(8)), settings=settings, art_bridge=GachaArtBridge(None))
                theme.install(page)
                page.resize(1100, 900)
                page.show()
                pump(120)
                page._select_pool(page._selected_pool)
                pump(120)
                view = page.history_view
                panel = page.history_panel
                assert view.row_model.item(0)[0] == "header"
                solid_bridge = HeroBridge(solid_pixmap())
                art = QColor("#d94a4a")
                for mode, tag in ((Theme.LIGHT, "light"), (Theme.DARK, "dark")):
                    view.bridge = solid_bridge
                    view._art_requested.clear()
                    view.viewport().update()
                    theme.set_theme(mode)
                    pump(80)
                    image = panel.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    row_rect = view.visualRect(view.row_model.index(0, 0))
                    origin = view.viewport().mapTo(panel, QPoint(0, 0))
                    x0 = origin.x() + row_rect.x() + 1
                    y0 = origin.y() + row_rect.y() + 1
                    width = row_rect.width() - 4
                    height = row_rect.height() - 2
                    banner_w = 196.0 if width > 560 else min(196.0, max(96.0, width * 0.44))
                    banner_h = min(64.0, height - 16.0)
                    bx = x0 + width - 10.0 - banner_w
                    by = y0 + height / 2.0 - banner_h / 2.0
                    midy = int(round(y0 + height / 2.0))
                    left = int(round(bx))
                    ref = image.pixelColor(left - 5, midy)
                    assert ref.alpha() == 255, (tag, ref.getRgb())
                    # 1) The fade's left edge stays on the row background: no brighter or
                    #    inverted vertical slab where the old hole exposed the fallback base.
                    for off in (0, 1, 2):
                        pixel = image.pixelColor(left + off, midy)
                        assert chan_diff(pixel, ref) <= 4, (tag, off, pixel.name(), ref.name())
                    fade_end = int(bx + banner_w * 0.34)
                    for x in range(left, fade_end + 1):
                        pixel = image.pixelColor(x, midy)
                        for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                                  (ref.red(), ref.green(), ref.blue()),
                                                  (art.red(), art.green(), art.blue())):
                            assert min(base, ink) - 4 <= got <= max(base, ink) + 4, (
                                tag, x, pixel.name(), ref.name(), "fade pixel outside row-bg..art range")
                        # The blend moves only from the row surface toward the warm artwork:
                        # lighter in dark mode, darker in light mode.
                        if mode == Theme.LIGHT:
                            assert lum(pixel) <= lum(ref) + 1.0, (tag, x, pixel.name())
                        else:
                            assert lum(pixel) >= lum(ref) - 1.0, (tag, x, pixel.name())
                    # 2) The gradient retains its original strength at 55% of the fade run
                    #    (130/255 mask) and is fully opaque beyond 34%.
                    x55 = int(round(bx + 0.55 * banner_w * 0.34))
                    pixel = image.pixelColor(x55, midy)
                    effective = 0.65 * (130.0 / 255.0)
                    for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                              (ref.red(), ref.green(), ref.blue()),
                                              (art.red(), art.green(), art.blue())):
                        assert abs(got - (base * (1.0 - effective) + ink * effective)) <= 5, (
                            tag, x55, pixel.name())
                    for off in (80, 100, 120, 160, 190):
                        pixel = image.pixelColor(int(round(bx + off)), midy)
                        for got, base, ink in zip((pixel.red(), pixel.green(), pixel.blue()),
                                                  (ref.red(), ref.green(), ref.blue()),
                                                  (art.red(), art.green(), art.blue())):
                            assert abs(got - (base * 0.35 + ink * 0.65)) <= 4, (
                                tag, off, pixel.name(), ref.name(), "opaque banner plateau")
                        # Right-hand artwork stays visibly painted, not blank or row-coloured.
                        assert chan_diff(pixel, ref) >= 60, (tag, off, pixel.name(), ref.name())
                    assert ("banner" in [kind for _name, kind in solid_bridge.calls])
                    # 3) Uniform cover scale: horizontal source bands keep their ~19.6 px
                    #    period instead of being squashed to the 64 px banner height.
                    stripe_bridge = HeroBridge(striped_pixmap())
                    view.bridge = stripe_bridge
                    view._art_requested.clear()
                    view.viewport().update()
                    pump(80)
                    striped = panel.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    column = int(round(bx + 120))
                    top = int(round(by)) + 5
                    bottom = int(round(by + banner_h)) - 5
                    runs = []
                    previous = None
                    run_start = top
                    for y in range(top, bottom):
                        color = striped.pixelColor(column, y)
                        bright_band = color.green() > (140 if mode == Theme.DARK else 180)
                        if bright_band != previous:
                            if previous is not None:
                                runs.append((run_start, y - 1, previous))
                            previous, run_start = bright_band, y
                    runs.append((run_start, bottom - 1, previous))
                    expected_band = 10.0 * max(banner_w / 100.0, banner_h / 300.0)
                    assert len(runs) >= 3, (tag, runs)
                    for start, end, bright_band in runs[1:-1]:
                        length = end - start + 1
                        assert abs(length - expected_band) <= 3.0, (
                            tag, runs, "band", length, "expected", expected_band)
                page.shutdown()
                page.hide()
                page.deleteLater()
                pump()
            """
        )


if __name__ == "__main__":
    unittest.main()
