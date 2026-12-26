"""Regression: theme-aware readability of the analysis widgets and tool buttons.

Round-2 readability defects:
* Under the dark theme the top-bar QToolButtons (refresh / display settings)
  and the overview toggle were painted by the OS palette because the kit
  stylesheet has no QToolButton rule: near-white button with near-white text.
* The hand-painted charts in ``src/gacha_analysis_ui.py`` hard-coded dark-theme
  colours, so on the light theme the donut centre number, track ring, chart
  frame, grid lines and axis labels were nearly invisible.

These tests lock the colour contract (dark keeps the original palette, light
uses readable ink) and render the real widgets offscreen in both themes.
"""

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _run(script: str) -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    if result.returncode != 0:
        raise AssertionError(f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")


class GachaAnalysisThemeTest(unittest.TestCase):
    def test_chart_palette_and_tool_button_style_contract(self):
        script = textwrap.dedent(
            """
            from PySide6.QtGui import QColor

            from ok.ui.qt.kit.theme import Theme, contrast_ratio, theme
            from src.gacha_analysis_ui import _chart_palette, chart_palette, tool_button_style

            theme.set_theme(Theme.DARK)
            assert chart_palette is _chart_palette  # single source: the private alias is the same function
            assert chart_palette() == _chart_palette()
            dark = _chart_palette()
            assert dark == _chart_palette(True)
            expected_dark = {
                "track": QColor(255, 255, 255, 26),
                "range_track": QColor(255, 255, 255, 18),
                "frame": QColor(255, 255, 255, 30),
                "frame_fill": QColor(255, 255, 255, 8),
                "grid": QColor(255, 255, 255, 26),
                "slot": QColor(255, 255, 255, 26),
                "hover": QColor(255, 255, 255, 90),
                "axis": QColor(163, 158, 184),
                "label": QColor(190, 185, 205),
                "value": QColor(220, 216, 238),
                "center": QColor(244, 241, 255),
                "legend_hits": QColor(130, 188, 255),
                "legend_cumulative": QColor(235, 199, 119),
            }
            assert dark == expected_dark, dark
            # Dark theme keeps the original light text on the dark analytics panel.
            assert contrast_ratio(dark["center"], QColor("#22222b")) >= 7

            theme.set_theme(Theme.LIGHT)
            light = _chart_palette()
            assert light == _chart_palette(False)
            panel = QColor("#f7f6fa")
            center_ratio = contrast_ratio(light["center"], panel)
            assert center_ratio >= 7, center_ratio
            for key in ("axis", "label"):
                ratio = contrast_ratio(light[key], panel)
                assert ratio >= 4.5, (key, ratio)
            assert contrast_ratio(light["value"], panel) >= 7
            # Legend captions use readable ink on pale panels, while the semantic
            # series strokes keep their original bright colours in both themes.
            for key in ("legend_hits", "legend_cumulative"):
                ratio = contrast_ratio(light[key], panel)
                assert ratio >= 4.5, (key, ratio)
                assert contrast_ratio(light[key], QColor("#ffffff")) >= 4.5, (key, ratio)
            for key in ("track", "range_track", "frame", "frame_fill", "grid", "slot", "hover"):
                color = light[key]
                assert color.red() == color.green() == color.blue() == 0, (key, color.getRgb())
                # frame_fill is a subtle tint by design; every other stroke needs a clear alpha.
                assert color.alpha() >= (6 if key == "frame_fill" else 20), (key, color.getRgb())
            # The visible strokes (ring track, frame, grid) must differ perceptibly from the panel.
            for key in ("track", "frame", "grid"):
                alpha = light[key].alphaF()
                blended = panel.red() * (1.0 - alpha)
                assert panel.red() - blended >= 14, (key, alpha, blended)

            for mode in (Theme.DARK, Theme.LIGHT):
                theme.set_theme(mode)
                style = tool_button_style()
                text = theme.color("text")
                surface = theme.color("control")
                assert f"background: {surface.name()}" in style, (mode, style)
                assert f"color: {text.name()}" in style, (mode, style)
                assert contrast_ratio(text, surface) >= 7, (mode, contrast_ratio(text, surface))
                for state in (":hover", ":pressed", ":checked", ":disabled"):
                    assert state in style, (mode, state)
            assert "padding: 4px 10px" in tool_button_style(True)
            assert "padding: 2px 4px" in tool_button_style(True, compact=True)
            assert "padding: 2px 4px" in tool_button_style(False, compact=True)
            print("PALETTE OK")
            """
        )
        _run(script)

    def test_painted_charts_readable_in_both_themes(self):
        script = textwrap.dedent(
            """
            import math
            import time
            from types import SimpleNamespace

            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QColor, QImage, QPainter
            from PySide6.QtWidgets import QApplication

            from ok.ui.qt.kit.theme import Theme, theme
            from src import gacha_analysis_ui as ui

            app = QApplication([])
            LIGHT_BG = "#f7f6fa"
            DARK_BG = "#22222b"

            def render(widget, width, height, background):
                widget.resize(width, height)
                image = QImage(width, height, QImage.Format.Format_ARGB32)
                image.fill(QColor(background))
                painter = QPainter(image)
                widget.render(painter, QPoint(0, 0))
                painter.end()
                return image

            def lum(color):
                return 0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()

            def diff(a, b):
                return max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue()))

            def count(image, x0, y0, x1, y1, predicate):
                total = 0
                for y in range(max(0, y0), min(image.height(), y1)):
                    for x in range(max(0, x0), min(image.width(), x1)):
                        if predicate(image.pixelColor(x, y)):
                            total += 1
                return total

            modes = ((Theme.LIGHT, LIGHT_BG), (Theme.DARK, DARK_BG))
            report = {}

            # --- GachaDonut: track ring and centre number --------------------------------
            for mode, bg in modes:
                theme.set_theme(mode)
                bgc = QColor(bg)
                donut = ui.GachaDonut()
                donut.set_data([], "")
                image = render(donut, 200, 200, bg)
                side = 200 - 14.0
                radius = side / 2.0 - 14.0
                visible = 0
                for deg in range(0, 360, 6):
                    x = int(round(100 + radius * math.cos(math.radians(deg))))
                    y = int(round(100 + radius * math.sin(math.radians(deg))))
                    if max(diff(image.pixelColor(x + dx, y + dy), bgc) for dx in (-1, 0, 1) for dy in (-1, 0, 1)) >= 12:
                        visible += 1
                assert visible >= 55, ("donut track", mode, visible)
                donut.set_data([], "449")
                image = render(donut, 200, 200, bg)
                if mode == Theme.LIGHT:
                    strong = count(image, 60, 80, 140, 120, lambda c: lum(c) < 110)
                else:
                    strong = count(image, 60, 80, 140, 120, lambda c: lum(c) > 190)
                assert strong >= 40, ("donut centre", mode, strong)
                report["donut", mode] = (visible, strong)

            # --- GachaLineChart: frame, tick labels, date labels, hover line -----------
            series = [{"name": "Pulls", "values": [3, 5, 2, 6, 4, 1], "color": "#82bcff"}]
            labels = ["11-01", "11-02", "11-03", "11-04", "11-05", "11-06"]
            for mode, bg in modes:
                theme.set_theme(mode)
                bgc = QColor(bg)
                chart = ui.GachaLineChart()
                chart.set_series(labels, series)
                image = render(chart, 420, 220, bg)
                # left tick labels (drawn in the 0..37px gutter)
                tick_ink = count(image, 0, 10, 38, 190, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 0, 10, 38, 190, lambda c: lum(c) > 120)
                assert tick_ink >= 40, ("line ticks", mode, tick_ink)
                # bottom date labels below the plot (plot bottom = 14 + 174 = 188)
                date_ink = count(image, 40, 192, 408, 208, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 40, 192, 408, 208, lambda c: lum(c) > 120)
                assert date_ink >= 30, ("line dates", mode, date_ink)
                # frame border on the top edge and frame fill inside the plot
                border = max(diff(image.pixelColor(220, y), bgc) for y in (13, 14, 15))
                assert border >= 12, ("line frame", mode, border)
                fill = diff(image.pixelColor(200, 120), bgc)
                assert fill >= 3, ("line frame fill", mode, fill)
                # hover marker (dashed vertical line at index 2 -> x = 42 + 364 * 2 / 5 = 187.6)
                chart.hover_index = 2
                image = render(chart, 420, 220, bg)
                hover = 0
                for y in range(20, 185):
                    if max(diff(image.pixelColor(x, y), bgc) for x in (186, 187, 188, 189)) >= 40:
                        hover += 1
                assert hover >= 20, ("line hover", mode, hover)
                chart.hover_index = -1
                # empty-data hint must stay readable
                chart.set_series([], [])
                image = render(chart, 420, 220, bg)
                hint = count(image, 42, 60, 406, 150, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 42, 60, 406, 150, lambda c: lum(c) > 120)
                assert hint >= 40, ("line hint", mode, hint)
                report["line", mode] = (tick_ink, date_ink, border, fill, hover, hint)

            # --- RhythmBars: grid lines, empty hint, interval labels -------------------
            bars = [SimpleNamespace(height_percent=60.0, color="#82bcff", interval=25),
                    SimpleNamespace(height_percent=80.0, color="#c084fc", interval=50),
                    SimpleNamespace(height_percent=40.0, color="#f3d594", interval=75)]
            for mode, bg in modes:
                theme.set_theme(mode)
                bgc = QColor(bg)
                widget = ui.RhythmBars()
                widget.set_bars([])
                image = render(widget, 300, 96, bg)
                grid = 0
                for y in (14, 15, 30, 31, 47, 48, 63, 64):
                    if max(diff(image.pixelColor(150, yy), bgc) for yy in (y, y + 1)) >= 8:
                        grid += 1
                assert grid >= 4, ("rhythm grid", mode, grid)
                hint = count(image, 6, 16, 294, 80, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 6, 16, 294, 80, lambda c: lum(c) > 130)
                assert hint >= 30, ("rhythm hint", mode, hint)
                widget.set_bars(bars)
                image = render(widget, 300, 96, bg)
                # interval labels are drawn below the plot area (y = area.bottom() + 3 = 83..95)
                labels_ink = count(image, 4, 83, 296, 96, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 4, 83, 296, 96, lambda c: lum(c) > 140)
                assert labels_ink >= 20, ("rhythm labels", mode, labels_ink)
                report["rhythm", mode] = (grid, hint, labels_ink)

            # --- DropBucketChart: count numbers, captions, empty slots ------------------
            buckets = SimpleNamespace(counts=[2, 5, 3, 1, 0], captions=["1-10", "11-20", "21-30", "31-40", "41+"])
            for mode, bg in modes:
                theme.set_theme(mode)
                widget = ui.DropBucketChart()
                widget.set_buckets(buckets)
                image = render(widget, 420, 150, bg)
                # captions sit below the plot area (area.bottom() = 14 + 110 = 124; text at 128..144)
                caption_ink = count(image, 0, 127, 420, 146, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 0, 127, 420, 146, lambda c: lum(c) > 140)
                assert caption_ink >= 25, ("bucket captions", mode, caption_ink)
                # count numbers above the bars (value colour; blue bars are excluded by threshold)
                if mode == Theme.LIGHT:
                    value_ink = count(image, 0, 0, 420, 124, lambda c: lum(c) < 110)
                else:
                    value_ink = count(image, 0, 0, 420, 124, lambda c: lum(c) > 200)
                assert value_ink >= 20, ("bucket values", mode, value_ink)
                widget.set_buckets(None)
                image = render(widget, 420, 150, bg)
                hint = count(image, 8, 14, 412, 124, lambda c: lum(c) < 130) if mode == Theme.LIGHT else count(
                    image, 8, 14, 412, 124, lambda c: lum(c) > 130)
                assert hint >= 30, ("bucket hint", mode, hint)
                report["buckets", mode] = (caption_ink, value_ink, hint)

            print("CHARTS OK", report)
            """
        )
        _run(script)

    def test_tool_buttons_readable_and_refresh_on_theme_switch(self):
        script = textwrap.dedent(
            """
            import tempfile
            import time
            from pathlib import Path

            from PySide6.QtCore import QPoint, QSettings
            from PySide6.QtGui import QColor, QImage, QPainter
            from PySide6.QtWidgets import QApplication, QToolButton

            from ok.ui.qt.kit.theme import Theme, contrast_ratio, theme
            from src.gacha_analysis_ui import GachaFilterBar, tool_button_style
            from src.gacha_page import GachaPage
            from src.gacha_art_ui import GachaArtBridge
            from src.gacha_visuals import gacha_palette

            app = QApplication([])

            def pump():
                for _ in range(20):
                    app.processEvents()
                    time.sleep(0.004)

            def lum(color):
                return 0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()

            # 1) A real QToolButton painted with tool_button_style(): the surface must be the
            # theme control colour (not the OS near-white) and the label must contrast with it.
            for mode, bg in ((Theme.DARK, "#121218"), (Theme.LIGHT, "#f7f8fa")):
                theme.set_theme(mode)
                button = QToolButton()
                button.setText("Refresh")
                button.setStyleSheet(tool_button_style())
                button.ensurePolished()
                button.resize(button.sizeHint())
                image = QImage(button.width(), button.height(), QImage.Format.Format_ARGB32)
                image.fill(QColor(bg))
                painter = QPainter(image)
                button.render(painter, QPoint(0, 0))
                painter.end()
                surface = theme.color("control")
                inner = [image.pixelColor(x, y) for y in range(4, button.height() - 4)
                         for x in range(8, button.width() - 8)]
                from_surface = sum(1 for c in inner if max(abs(c.red() - surface.red()), abs(c.green() - surface.green()),
                                                           abs(c.blue() - surface.blue())) <= 3)
                assert from_surface >= len(inner) * 0.45, (mode, from_surface, len(inner))
                text = theme.color("text")
                if mode == Theme.DARK:
                    label_pixels = sum(1 for c in inner if lum(c) > 150)
                else:
                    label_pixels = sum(1 for c in inner if lum(c) < 110)
                assert label_pixels >= 20, (mode, label_pixels)
                assert contrast_ratio(text, surface) >= 7
                button.deleteLater()
                pump()

            # 2) The filter-bar details toggle restyles itself when the theme flips.
            theme.set_theme(Theme.DARK)
            bar = GachaFilterBar()
            bar.set_result(449, True)
            assert bar.overview_button.objectName() == "gachaOverviewToggle"
            dark_style = bar.overview_button.styleSheet()
            assert f"background: {theme.color('control').name()}" in dark_style, dark_style
            assert f"color: {theme.color('text').name()}" in dark_style, dark_style
            theme.set_theme(Theme.LIGHT)
            light_style = bar.overview_button.styleSheet()
            assert light_style != dark_style
            assert f"background: {theme.color('control').name()}" in light_style, light_style
            assert f"color: {theme.color('text').name()}" in light_style, light_style
            # compact mode trims padding and spacing for narrow windows
            assert bar.layout().spacing() == 8
            bar.set_compact(True)
            assert bar.layout().spacing() == 6
            assert "padding: 2px 4px" in bar.overview_button.styleSheet()
            assert bar.minimumSizeHint().width() < 560, bar.minimumSizeHint().width()
            bar.set_compact(False)
            assert bar.layout().spacing() == 8
            assert "padding: 4px 10px" in bar.overview_button.styleSheet()
            bar.deleteLater()
            pump()

            # 3) The page's top-bar refresh / display buttons follow the theme as well.
            class FakeStore:
                def accounts(self):
                    return []

                def load(self, uid):
                    return []

            theme.set_theme(Theme.DARK)
            with tempfile.TemporaryDirectory() as folder:
                settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                page = GachaPage(FakeStore(), settings=settings, art_bridge=GachaArtBridge(None))
                theme.install(page)
                page.resize(1280, 800)
                page.show()
                pump()
                dark_palette = gacha_palette(True)
                for name in ("gachaRefresh", "gachaSettings"):
                    button = page.findChild(QToolButton, name)
                    assert button is not None, name
                    style = button.styleSheet()
                    assert f"background: {dark_palette['surface_alt']}" in style, (name, style)
                    assert f"color: {dark_palette['ink']}" in style, (name, style)
                toggle = page.range_bar.overview_button
                assert toggle.objectName() == "gachaOverviewToggle"
                assert f"background: {theme.color('control').name()}" in toggle.styleSheet()
                theme.set_theme(Theme.LIGHT)
                pump()
                light_palette = gacha_palette(False)
                for name in ("gachaRefresh", "gachaSettings"):
                    button = page.findChild(QToolButton, name)
                    style = button.styleSheet()
                    assert f"background: {light_palette['surface_alt']}" in style, (name, style)
                    assert f"color: {light_palette['ink']}" in style, (name, style)
                assert f"background: {theme.color('control').name()}" in toggle.styleSheet()
                page.shutdown()
                page.hide()
                page.deleteLater()
                pump()
            print("BUTTONS OK")
            """
        )
        _run(script)

    def test_odds_widgets_use_the_shared_palette_and_repaint_on_theme_switch(self):
        script = textwrap.dedent(
            """
            import math
            import time
            from types import SimpleNamespace

            from PySide6.QtCore import QEvent, QObject, QPoint
            from PySide6.QtGui import QColor, QImage, QPainter
            from PySide6.QtWidgets import QApplication

            from ok.ui.qt.kit.theme import Theme, contrast_ratio, theme
            from src.gacha_analysis_ui import chart_palette
            from src.gacha_odds_ui import OddsCurveChart, OddsDonut, OddsRangeBar

            app = QApplication([])
            LIGHT_BG = "#f7f6fa"
            DARK_BG = "#22222b"

            def pump(rounds=25):
                for _ in range(rounds):
                    app.processEvents()
                    time.sleep(0.004)

            def render(widget, width, height, background):
                widget.resize(width, height)
                image = QImage(width, height, QImage.Format.Format_ARGB32)
                image.fill(QColor(background))
                painter = QPainter(image)
                widget.render(painter, QPoint(0, 0))
                painter.end()
                return image

            def lum(color):
                return 0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()

            def diff(a, b):
                return max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue()))

            def count(image, x0, y0, x1, y1, predicate):
                total = 0
                for y in range(max(0, y0), min(image.height(), y1)):
                    for x in range(max(0, x0), min(image.width(), x1)):
                        if predicate(image.pixelColor(x, y)):
                            total += 1
                return total

            class PaintCounter(QObject):
                def __init__(self):
                    super().__init__()
                    self.count = 0

                def eventFilter(self, watched, event):
                    if event.type() == QEvent.Type.Paint:
                        self.count += 1
                    return False

            report = {}
            for mode, bg in ((Theme.LIGHT, LIGHT_BG), (Theme.DARK, DARK_BG)):
                theme.set_theme(mode)
                bgc = QColor(bg)
                palette = chart_palette()
                ink = (lambda c: lum(c) < 120) if mode == Theme.LIGHT else (lambda c: lum(c) > 120)

                # --- OddsDonut: ring track and the median-horizon centre number ----------------
                donut = OddsDonut()
                donut.set_data([], "")
                image = render(donut, 180, 160, bg)
                visible = 0
                for deg in range(0, 360, 6):
                    x = int(round(90 + 61 * math.cos(math.radians(deg))))
                    y = int(round(80 + 61 * math.sin(math.radians(deg))))
                    if max(diff(image.pixelColor(x + dx, y + dy), bgc) for dx in (-1, 0, 1) for dy in (-1, 0, 1)) >= 8:
                        visible += 1
                assert visible >= 55, ("odds donut track", mode, visible)
                donut.set_data([], "72")
                image = render(donut, 180, 160, bg)
                strong = count(image, 60, 60, 120, 100, ink)
                assert strong >= 30, ("odds donut centre", mode, strong)
                # A filled forecast keeps the semantic series colours on the ring.
                donut.set_data([("a", 0.4), ("b", 0.6)], "72")
                image = render(donut, 180, 160, bg)
                arc_like = count(image, 5, 5, 175, 155, lambda c: (c.blue() > c.red() + 25) or (c.red() > c.blue() + 25))
                assert arc_like >= 80, ("odds donut arcs", mode, arc_like)

                # --- OddsRangeBar: the unfilled track must contrast with the panel -------------
                bar = OddsRangeBar()
                bar.set_entries([])
                image = render(bar, 300, 34, bg)
                track = min(max(diff(image.pixelColor(x, 17), bgc) for x in range(12, 289)) for _ in [0])
                assert track >= 8, ("odds range track", mode, track)

                # --- OddsCurveChart: frame, frame fill, empty hint, axis labels ----------------
                chart = OddsCurveChart()
                chart.set_chart(None)
                image = render(chart, 420, 190, bg)
                border = max(diff(image.pixelColor(210, y), bgc) for y in (11, 12, 13))
                assert border >= 12, ("odds curve frame", mode, border)
                fill = diff(image.pixelColor(210, 100), bgc)
                assert fill >= 4, ("odds curve frame fill", mode, fill)
                hint = count(image, 44, 60, 404, 150, ink)
                assert hint >= 30, ("odds curve hint", mode, hint)
                primary = SimpleNamespace(
                    x_labels=["10", "20", "30", "40", "50", "60", "70", "80"],
                    when=[3.0, 6.0, 9.0, 12.0, 15.0, 18.0, 21.0, 24.0],
                    cumulative=[3.0, 8.0, 15.0, 24.0, 34.0, 45.0, 56.0, 67.0],
                )
                chart.set_chart(primary)
                image = render(chart, 420, 190, bg)
                # Left percentage labels are axis-coloured; bottom x labels sit above the legend.
                left_axis = count(image, 0, 8, 40, 100, ink)
                assert left_axis >= 20, ("odds curve y labels", mode, left_axis)
                x_axis = count(image, 42, 167, 406, 176, ink)
                assert x_axis >= 12, ("odds curve x labels", mode, x_axis)
                # Semantic series colours (#82bcff / #ebc777) are untouched by the theme.
                blue = count(image, 42, 12, 406, 164, lambda c: abs(c.red() - 130) <= 30 and abs(c.green() - 188) <= 30 and abs(c.blue() - 255) <= 30)
                gold = count(image, 42, 12, 406, 164, lambda c: abs(c.red() - 235) <= 30 and abs(c.green() - 199) <= 30 and abs(c.blue() - 119) <= 40)
                assert blue >= 40 and gold >= 40, ("odds curve semantic series", mode, blue, gold)
                # The two legend captions are real text on the chart surface. Render
                # with blank x labels so the bottom band measures only the legend,
                # then require actual glyph pixels to meet normal-text contrast in
                # both themes (the old bright captions scored 1.98:1 / 1.62:1 on white).
                legend_primary = SimpleNamespace(
                    x_labels=[""] * 8,
                    when=list(primary.when),
                    cumulative=list(primary.cumulative),
                )
                chart.set_chart(legend_primary)
                legend_image = render(chart, 420, 190, bg)
                legend_hits = count(
                    legend_image, 42, 176, 160, 190,
                    lambda c: contrast_ratio(c, bgc) >= 4.5,
                )
                legend_cumulative = count(
                    legend_image, 172, 176, 420, 190,
                    lambda c: contrast_ratio(c, bgc) >= 4.5,
                )
                assert legend_hits >= 12, ("odds legend hits contrast", mode, legend_hits)
                assert legend_cumulative >= 12, (
                    "odds legend cumulative contrast", mode, legend_cumulative)
                report[mode] = (
                    visible, strong, track, border, fill, hint, left_axis, x_axis, blue, gold,
                    legend_hits, legend_cumulative,
                )

            # Light text colours must be real ink, not translucent white.
            theme.set_theme(Theme.LIGHT)
            light = chart_palette()
            assert contrast_ratio(light["center"], QColor(LIGHT_BG)) >= 7
            assert contrast_ratio(light["axis"], QColor(LIGHT_BG)) >= 4.5
            assert light["range_track"].getRgb()[:3] == (0, 0, 0)
            theme.set_theme(Theme.DARK)
            dark = chart_palette()
            assert dark["range_track"] == QColor(255, 255, 255, 18)
            assert dark["center"] == QColor(244, 241, 255)

            # Flipping the theme must repaint already visible widgets through theme.changed.
            theme.set_theme(Theme.LIGHT)
            widgets = [OddsDonut(), OddsRangeBar(), OddsCurveChart()]
            widgets[2].set_chart(primary)
            for widget in widgets:
                widget.resize(320, 190)
                widget.show()
            pump(40)
            for widget in widgets:
                counter = PaintCounter()
                widget.installEventFilter(counter)
                theme.set_theme(Theme.DARK)
                pump(30)
                widget.removeEventFilter(counter)
                assert counter.count >= 1, (type(widget).__name__, counter.count)
                theme.set_theme(Theme.LIGHT)
                pump(30)
            for widget in widgets:
                widget.hide()
                widget.deleteLater()
            pump()
            print("ODDS OK", report)
            """
        )
        _run(script)

    def test_trend_zoom_buttons_share_the_tool_button_style_both_themes(self):
        script = textwrap.dedent(
            """
            import time
            from collections import Counter

            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QColor, QImage, QPainter
            from PySide6.QtWidgets import QApplication

            from ok.ui.qt.kit.theme import Theme, theme
            from src.gacha_analysis_ui import TrendPanel, tool_button_style
            from src.gacha_insights import Trend

            app = QApplication([])

            def pump(rounds=30):
                for _ in range(rounds):
                    app.processEvents()
                    time.sleep(0.004)

            def majority(pixmap):
                image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGB888)
                raw = bytes(image.constBits())
                pil = [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]
                return Counter(pil).most_common(1)[0][0]

            theme.set_theme(Theme.LIGHT)
            panel = TrendPanel()
            panel.resize(520, 560)
            theme.install(panel)
            panel.show()
            labels = [f"2020-{month:02d}-{(i % 28) + 1:02d}" for i, month in enumerate(range(1, 13))] * 5
            panel.set_data(Trend(labels, [(i * 7) % 11 for i in range(len(labels))], True), None)
            pump(80)
            # The zoom controls only appear when the trend has more than 35 points.
            assert panel.zoom_prev.isVisible() and panel.zoom_next.isVisible()
            for mode, expected_bg in ((Theme.LIGHT, (255, 255, 255)), (Theme.DARK, (34, 34, 43))):
                theme.set_theme(mode)
                pump(50)
                expected = tool_button_style()
                for button in (panel.zoom_prev, panel.zoom_next):
                    assert button.styleSheet() == expected, (mode, button.styleSheet())
                    assert button.isVisible()
                    assert majority(button.grab()) == expected_bg, (mode, majority(button.grab()))
                assert "color: #ededf2" in expected if mode == Theme.DARK else "color: #18181b" in expected
            panel.close()
            panel.deleteLater()
            pump()
            print("TREND ZOOM OK")
            """
        )
        _run(script)


if __name__ == "__main__":
    unittest.main()
