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
    from src.gacha_visuals import GachaEventRow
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

                # Records live in a list model and are painted only when they
                # intersect the viewport; overview figures describe all 95 pulls.
                assert BATCH == 32
                assert len(view.all_draws) == 95
                assert view.row_model.rowCount() == 96  # one month banner + 95 rows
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
                assert view.status_text == "已显示全部 95 条", view.status_text
                assert len(page.findChildren(GachaEventRow)) == 0  # old event wall is gone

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
                page._set_history_mode("top")
                pump()
                assert page.history_five_button.isChecked() and not page.history_all_button.isChecked()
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
                # The model is never windowed: an upward scroll reaches row 0
                # without a load_more_up call or a start>0/value=0 dead-end.
                scroll_bar.setValue(0)
                pump()
                assert scroll_bar.value() == 0 and view._first_visible_index() == 0
                view.reset_paint_log()
                view.grab()
                pump()
                assert len(view.rendered_header_keys()) == 1
                assert 0 < len(view.rendered_row_keys()) < 32
                assert view.status_text == "已显示全部 95 条"
                page._set_history_mode("all")
                pump()
                assert page.history_all_button.isChecked()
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
                assert view.row_model.rowCount() == 2001
                assert view.findChildren(GachaRecordRow) == []
                view.reset_paint_log()
                view.grab()
                pump()
                assert 0 < len(view.rendered_row_keys()) <= BATCH
                assert len(view.rendered_row_keys()) < 2000
                assert view.status_text == "已显示全部 2,000 条"
                assert len(page._pool_cards) == 1
                assert len(page._pool_cards[0].findChildren(GachaRecordRow)) == 0
                page.shutdown()
            """
        )


if __name__ == "__main__":
    unittest.main()
