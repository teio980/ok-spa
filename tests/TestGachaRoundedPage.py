import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class GachaRoundedPageTest(unittest.TestCase):
    """The gacha sheet is rounded in paint, not only in its inner cards."""

    def test_painted_sheet_has_soft_corners_and_rounded_control_contract(self):
        script = textwrap.dedent(
            """
            from PySide6.QtWidgets import (
                QApplication, QFrame, QLabel, QPushButton, QToolButton, QWidget,
            )
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QImage
            from ok.ui.qt.kit.theme import Theme, theme
            from src.gacha_analysis_ui import tool_button_style
            from src.gacha_page import GachaPage, PAPER_RADIUS, _GachaPaperSurface

            app = QApplication([])
            assert 20 <= PAPER_RADIUS <= 28, PAPER_RADIUS
            for mode in (Theme.LIGHT, Theme.DARK):
                theme.set_theme(mode)
                surface = _GachaPaperSurface()
                surface.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                surface.resize(320, 180)
                # Render the widget's paintEvent onto a transparent canvas: the
                # corners must be left unpainted for the window behind it.
                image = QImage(320, 180, QImage.Format.Format_RGBA8888)
                image.fill(Qt.GlobalColor.transparent)
                surface.render(image)
                w, h = image.width(), image.height()
                assert (w, h) == (320, 180), (w, h)

                def alpha(x, y):
                    return image.pixelColor(x, y).alpha()

                # All four corner tips stay transparent and the arc is visibly
                # painted at 1:1 rather than a hairline bevel.
                for x, y in ((0, 0), (2, 2), (5, 5), (w - 1, 0), (w - 6, 5),
                             (0, h - 1), (5, h - 6), (w - 1, h - 1), (w - 6, h - 6)):
                    assert alpha(x, y) == 0, (mode, x, y, alpha(x, y))
                for x, y in ((w // 2, 1), (1, h // 2), (w // 2, h - 2), (w - 2, h // 2),
                             (w // 2, h // 2), (PAPER_RADIUS + 5, PAPER_RADIUS + 5)):
                    assert alpha(x, y) == 255, (mode, x, y, alpha(x, y))
                assert alpha(8, 8) > 0, (mode, "rounded arc has no antialiased coverage")
                surface.deleteLater()
                app.processEvents()

            for mode in (Theme.LIGHT, Theme.DARK):
                theme.set_theme(mode)

                class Dummy:
                    pass

                dummy = Dummy()
                dummy._style_top_buttons = lambda: GachaPage._style_top_buttons(dummy)
                dummy.controls = object()
                dummy.content = QWidget()
                dummy.refresh_button = QToolButton()
                dummy.settings_button = QToolButton()
                GachaPage._style_page_surface(dummy)
                css = dummy.content.styleSheet()
                assert "QWidget#gachaControlsCard" in css and "border-radius: 18px" in css
                assert "QComboBox#gachaAccount" in css and "border-radius: 12px" in css
                for button in (dummy.refresh_button, dummy.settings_button):
                    assert "border-radius: 12px" in button.styleSheet()
                assert "border-radius: 10px" in tool_button_style()

                class HistoryView:
                    def set_surface_palette(self, *_args, **_kwargs):
                        pass

                dummy._panel_dark = None
                dummy._panel_overlay = False
                dummy.history_focus_open = False
                dummy.analytics_panel = QFrame()
                dummy.history_panel = QFrame()
                dummy.insight_buttons = {"score": QPushButton(), "trend": QPushButton(), "odds": QPushButton()}
                dummy.history_five_button = QPushButton()
                dummy.history_all_button = QPushButton()
                dummy.history_zoom_button = QPushButton()
                dummy.history_title = QLabel()
                dummy.history_view = HistoryView()
                GachaPage._style_pool_panels(dummy, force=True)
                assert "border-radius: 14px" in dummy.analytics_panel.styleSheet()
                assert "border-radius: 14px" in dummy.history_panel.styleSheet()
                for button in (*dummy.insight_buttons.values(), dummy.history_five_button,
                               dummy.history_all_button, dummy.history_zoom_button):
                    assert "border-radius: 9px" in button.styleSheet()
            print("ROUNDED-PAGE-OK", flush=True)
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        output = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("ROUNDED-PAGE-OK", result.stdout, output)
        self.assertNotIn("Traceback", result.stderr, output)


if __name__ == "__main__":
    unittest.main()
