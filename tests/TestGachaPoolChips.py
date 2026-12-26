"""Regression: collapsed "最近五星" chips must show the full character name.

Round-2 bug: the chip name label was an eliding label whose size hint was
computed from the already-elided text, so the layout squeezed the label to
"…" (a shrink loop).  At the 1556px reference width every chip name that fits
inside the 92px cap must render without an ellipsis.
"""

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class GachaPoolChipsTest(unittest.TestCase):
    def test_collapsed_chip_names_are_not_squeezed(self):
        script = textwrap.dedent(
            """
            import tempfile
            import time
            from datetime import datetime, timedelta
            from pathlib import Path

            from PySide6.QtCore import QSettings
            from PySide6.QtWidgets import QApplication

            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.kit.theme import Theme, theme
            from src import gacha_analysis as ga
            from src.gacha_page import GachaPage
            from src.gacha_art_ui import GachaArtBridge

            app = QApplication([])

            plans = {
                "2001": (60, datetime(2026, 10, 2, 20, 0, 0), {25: (3, "尔阁", "角色"), 60: (4, "阿芙", "角色")}),
                "1001": (40, datetime(2026, 10, 20, 9, 0, 0), {40: (3, "格林", "角色")}),
                "3001": (30, datetime(2026, 11, 3, 12, 0, 0), {20: (3, "The Aberrant Mystery", "动机"), 30: (4, "The Adolescence Mystery", "动机")}),
                "1002": (10, datetime(2026, 11, 20, 18, 0, 0), {}),
                "4001": (15, datetime(2026, 12, 1, 10, 0, 0), {15: (3, "海基", "角色")}),
            }
            fillers = {0: ("微光结晶", "道具"), 1: ("星尘", "道具")}
            rows = []
            for pool_id, (total, start, fives) in plans.items():
                at = start
                for pull in range(1, total + 1):
                    if pull in fives:
                        level, name, item_type = fives[pull]
                    else:
                        level = 1 if pull % 3 == 0 else 0
                        name, item_type = fillers[level]
                    rows.append({
                        "pool_id": pool_id, "level": level, "name": name, "item_type": item_type,
                        "time": at.strftime("%Y-%m-%d %H:%M:%S"), "seen_order": len(rows),
                    })
                    at += timedelta(hours=6)
            records = ga.normalise_records("910000077", rows)

            class FakeStore:
                def accounts(self):
                    return ["910000077"]

                def load(self, uid):
                    return list(records)

            def pump():
                for _ in range(40):
                    app.processEvents()
                    time.sleep(0.004)

            checked = 0
            for language in (Language.CHINESE_SIMPLIFIED, Language.ENGLISH):
                cfg.language = language
                theme.set_theme(Theme.LIGHT)
                with tempfile.TemporaryDirectory() as folder:
                    settings = QSettings(str(Path(folder) / "page.ini"), QSettings.Format.IniFormat)
                    page = GachaPage(FakeStore(), settings=settings, art_bridge=GachaArtBridge(None))
                    theme.install(page)
                    page.resize(1556, 1000)
                    page.show()
                    pump()
                    cards = [card for card in page._pool_cards if card.chips]
                    assert cards, "expected collapsed cards with five-star chips"
                    for card in cards:
                        assert not card.expanded
                        assert card.recent_strip.isVisible()
                        for chip in card.chips:
                            label = chip.name_label
                            full = label.fullText()
                            shown = label.text()
                            advance = label.fontMetrics().horizontalAdvance(full)
                            assert chip.isVisible() and label.isVisible()
                            # Names within the 92px cap must get their full text width and show
                            # the complete name; longer names elide by design but never collapse
                            # below the cap (the round-2 bug squeezed every name to "…").
                            if advance <= 92:
                                assert label.width() >= advance, (
                                    language, card.card.name, full, label.width(), advance
                                )
                                assert shown == full and "…" not in shown, (
                                    language, card.card.name, full, shown
                                )
                            else:
                                assert label.width() >= 92, (
                                    language, card.card.name, full, label.width(), advance
                                )
                                assert shown.endswith("…") and len(shown) > 2, (
                                    language, card.card.name, full, shown
                                )
                            assert chip.width() >= label.width()
                            checked += 1
                    page.shutdown()
                    page.hide()
                    page.deleteLater()
                    pump()
            assert checked >= 7, checked
            print("CHIPS OK", checked)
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
