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
    from pathlib import Path
    from types import SimpleNamespace

    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from ok.ui.qt.common.config import Language, cfg
    cfg.language = Language.CHINESE_SIMPLIFIED
    import src.gacha_analysis_ui as au
    import src.gacha_insights as gi
    import src.gacha_odds as go
    from src.gacha_odds_ui import GachaOddsPanel

    def pump(rounds=20):
        for _ in range(rounds):
            app.processEvents()
            time.sleep(0.003)
    """
)


class GachaDisplayWidgetTest(unittest.TestCase):
    """Offscreen rendering contracts for the upstream-shaped analysis widgets."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        script = COMMON + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        numbered = "\n".join(f"{index:3}: {line}" for index, line in enumerate(script.splitlines(), 1))
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\nscript:\n{numbered}")

    def test_overview_shows_six_formatted_metrics_and_compact_accessibility(self):
        self._run_script(
            """
            overview = au.GachaOverview()
            overview.resize(650, 90)
            overview.show()
            pump()
            overview.set_overview(SimpleNamespace(
                total=123456, five=789, four=1234567, avg5=62.5, avg_up=78.125, crystals=19752960))
            pump()
            assert list(overview.cells) == ["total", "five", "four", "avg5", "avg_up", "crystals"]
            expected = {
                "total": "123,456", "five": "789", "four": "1,234,567",
                "avg5": "62.50", "avg_up": "78.13", "crystals": "19,752,960",
            }
            for key, value in expected.items():
                assert overview.cells[key].text() == value, (key, overview.cells[key].text())
                assert overview.captions[key].isVisible(), key
            assert "160" in overview.cells["crystals"].toolTip()
            assert not overview.grab().isNull()

            overview.set_overview(SimpleNamespace(
                total=None, five=None, four=None, avg5=None, avg_up=None, crystals=None))
            pump()
            assert {key: label.text() for key, label in overview.cells.items()} == {
                key: "—" for key in overview.cells}

            overview.set_compact(True)
            pump()
            assert not any(caption.isVisible() for caption in overview.captions.values())
            for key, value in overview.cells.items():
                assert value.accessibleName() == overview.captions[key].text()
                assert value.toolTip() == overview.captions[key].text()
            overview.set_compact(False)
            pump()
            assert all(caption.isVisible() for caption in overview.captions.values())
            assert "160" in overview.cells["crystals"].toolTip()
            """
        )

    def test_range_bar_keeps_last_valid_state_on_inverted_dates(self):
        self._run_script(
            """
            bar = au.GachaFilterBar(today="2026-12-25")
            bar.resize(900, 100)
            bar.show()
            pump()
            emitted = []
            bar.rangeChanged.connect(emitted.append)
            state = bar.set_preset("30")
            assert state.active.valid and (state.active.start, state.active.end) == ("2026-11-26", "2026-12-25")
            previous = state.active
            assert bar.total_label.text() == "0 抽"
            bar.set_result(1234, True)
            assert bar.total_label.text() == "1,234 抽"
            assert bar.overview_button.isVisible()

            invalid = bar.apply_change("custom", start="2026-12-10", end="2026-12-01")
            assert invalid.error and invalid.active == previous
            assert bar.error_label.isVisible() and bar.error_label.text()
            assert emitted and emitted[-1].error and emitted[-1].active == previous
            assert bar.custom_box.isVisible()

            restored = bar.apply_change("custom", start="2026-12-01", end="2026-12-10")
            assert restored.error is None
            assert (restored.active.start, restored.active.end) == ("2026-12-01", "2026-12-10")
            assert not bar.error_label.isVisible()
            pump()
            assert not bar.grab().isNull()

            bar.set_result(0, False)
            assert not bar.overview_button.isVisible()
            assert bar.overview_button.text() == "统计详情"
            bar.set_result(1, True)
            bar.overview_button.click()
            pump()
            assert bar.overview_button.isChecked()
            bar.toggle_text(True)
            assert bar.overview_button.text() == "收起统计"
            """
        )

    def test_trend_zoom_and_populated_charts_paint(self):
        self._run_script(
            """
            labels = [f"d{i}" for i in range(40)]
            values = [float((i * 7) % 13) for i in range(40)]
            trend = au.TrendPanel()
            trend.resize(860, 430)
            trend.show()
            pump()
            buckets = SimpleNamespace(captions=["0–20", "21–40"], counts=[2, 0])
            trend.set_data(SimpleNamespace(daily=True, labels=labels, values=values), buckets)
            pump()
            assert trend.line_title.text() == "每日抽卡"
            assert trend.zoom_prev.isVisible() and trend.zoom_next.isVisible()
            assert trend.zoom_info.text() == "1–20 / 40", trend.zoom_info.text()
            assert not trend.zoom_prev.isEnabled() and trend.zoom_next.isEnabled()
            assert trend.bucket_caption.text() == f"0–20 {gi.bucket_count_text(2)}", trend.bucket_caption.text()
            assert "21–40" not in trend.bucket_caption.text()  # zero-count buckets stay out of the summary
            trend.zoom_next.click()
            pump()
            assert trend.zoom_info.text() == "11–30 / 40", trend.zoom_info.text()
            assert trend.zoom_prev.isEnabled() and trend.zoom_next.isEnabled()
            trend.zoom_next.click()
            pump()
            assert trend.zoom_info.text() == "21–40 / 40", trend.zoom_info.text()
            assert not trend.zoom_next.isEnabled()
            trend.zoom_prev.click()
            pump()
            assert trend.zoom_info.text() == "11–30 / 40", trend.zoom_info.text()
            assert not trend.grab().isNull()
            trend.set_data(None, None)
            pump()
            assert not trend.zoom_prev.isVisible() and not trend.zoom_next.isVisible()
            assert trend.zoom_info.text() == ""
            assert trend.bucket_caption.text() == gi.DROP_BUCKET_EMPTY_TEXT
            """
        )


class GachaOddsWidgetTest(unittest.TestCase):
    """Forecast panel states: automatic, manual, unsafe history and rebinding."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        script = COMMON + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        numbered = "\n".join(f"{index:3}: {line}" for index, line in enumerate(script.splitlines(), 1))
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\nscript:\n{numbered}")

    def test_manual_input_semantics_do_not_mutate_stored_records(self):
        self._run_script(
            """
            def card(name="限时剧目", has_up=True, status="ok", total=10, auto=10, draws=None):
                return SimpleNamespace(
                    name=name, has_up=has_up, full_draws=list(draws or []),
                    full_view=SimpleNamespace(status=status, total=total, current_pity=auto))

            bound = card()
            panel = GachaOddsPanel(bound)
            panel.resize(880, 640)
            panel.show()
            pump()
            assert not panel.grab().isNull()
            assert panel.result is not None
            assert panel.manual_edit.text() == "10", panel.manual_edit.text()
            assert panel.state.input_value == 10 and panel.state.used_manual is False
            assert "UP" in panel.remaining_label.text()
            assert not panel.personal_toggle.isVisible()
            assert not panel.up_toggle.isVisible()

            # The widget clamps for prediction without rewriting the record or
            # silently replacing the user's raw edit with the clamped value.
            panel.set_manual_pity("180")
            pump()
            assert panel.state.used_manual is True and panel.state.input_value == 99
            assert panel.manual_edit.text() == "180"
            assert panel.result is not None and panel.result.remaining == 1
            assert "最迟 1 抽" in panel.remaining_label.text(), panel.remaining_label.text()
            assert bound.full_view.current_pity == 10

            panel.manual_edit.setText("15")
            panel.manual_edit.textEdited.emit("15")
            pump()
            assert panel.state.used_manual is True and panel.state.input_value == 15
            assert panel.remaining_label.text() == "最迟 85 抽出 UP", panel.remaining_label.text()

            panel.set_manual_pity("oops")
            pump()
            assert panel.result is None and panel._manual_set is True and panel.state.error
            assert "有效的已垫抽数" in panel.notice_label.text(), panel.notice_label.text()
            assert all(label.text() == "—" for label in
                       (panel.next_value, panel.ten_value, panel.expected_value, panel.remaining_label))
            assert not panel.chart_hint.isVisible()
            assert panel.chart.primary is None and panel.chart.base is None
            assert panel.ring.entries == [] and panel.range_bar.entries == []

            for raw, clamped in (("-5", 0), ("1.5", 1)):
                # Qt's numeric editor semantics: floor decimals and clamp
                # negatives to zero rather than rejecting or storing them.
                panel.set_manual_pity(raw)
                pump()
                assert panel.result is not None and panel.state.used_manual is True
                assert panel.state.input_value == clamped, (raw, panel.state.input_value)
                assert panel.remaining_label.text().startswith("最迟")
                assert panel.chart_hint.isVisible()

            panel.set_manual_pity("")
            pump()
            assert panel.state.error is None and panel.result is None
            assert "请输入已垫抽数" in panel.notice_label.text(), panel.notice_label.text()
            assert not panel.chart_hint.isVisible()

            auto = panel.auto_button
            auto.click()
            pump()
            assert panel.state.used_manual is False and panel.state.input_value == 10
            assert panel.manual_edit.text() == "10" and panel.result is not None
            assert bound.full_view.current_pity == 10
            """
        )

    def test_lower_bound_safety_and_blocked_pool_states(self):
        self._run_script(
            """
            def card(name="限时剧目", has_up=True, status="ok", total=10, auto=10, draws=None):
                return SimpleNamespace(
                    name=name, has_up=has_up, full_draws=list(draws or []),
                    full_view=SimpleNamespace(status=status, total=total, current_pity=auto))

            lower = GachaOddsPanel(card(status="lower_bound", total=21, auto=10))
            lower.resize(880, 640)
            lower.show()
            pump()
            assert lower.result is not None
            assert "仅按已知下限" in lower.remaining_label.text(), lower.remaining_label.text()
            assert "真实已垫可能更高" in lower.remaining_label.text()
            assert lower.remaining_label.text().startswith("最迟 90 抽出 UP")
            assert not lower.grab().isNull()

            invalid = GachaOddsPanel(card(status="invalid", total=7, auto=10))
            invalid.resize(880, 640)
            invalid.show()
            pump()
            assert invalid.result is None and invalid.notice_label.isVisible()
            assert invalid.notice_label.text() == go.odds_notice("限时剧目", status="invalid", total=7)
            assert invalid.notice_label.text()
            assert all(label.text() == "—" for label in
                       (invalid.next_value, invalid.ten_value, invalid.expected_value, invalid.remaining_label))
            assert not invalid.chart_hint.isVisible()
            assert invalid.chart.primary is None
            assert not invalid.grab().isNull()

            debut = GachaOddsPanel(card(name="首演剧目", status="debut_limit", total=50, auto=50))
            debut.resize(880, 640)
            debut.show()
            pump()
            assert debut.result is None and debut.notice_label.isVisible()
            assert "首演已记录 50 抽" in debut.notice_label.text(), debut.notice_label.text()
            assert not debut.chart_hint.isVisible()
            assert not debut.grab().isNull()

            unknown = GachaOddsPanel(card(name="不存在", has_up=False, status="ok", total=0, auto=0))
            unknown.resize(880, 640)
            unknown.show()
            pump()
            assert unknown.result is None and unknown.notice_label.isVisible()
            assert unknown.notice_label.text() == go.odds_notice("不存在")
            assert unknown.manual_label.text() == "已垫抽数（距上次五星）"
            assert not unknown.grab().isNull()
            """
        )

    def test_rebinding_and_personal_fit_follow_the_selected_card(self):
        self._run_script(
            """
            def card(name="限时剧目", has_up=True, status="ok", total=10, auto=10, draws=None):
                return SimpleNamespace(
                    name=name, has_up=has_up, full_draws=list(draws or []),
                    full_view=SimpleNamespace(status=status, total=total, current_pity=auto))

            panel = GachaOddsPanel(card())
            panel.resize(880, 640)
            panel.show()
            pump()
            assert panel.manual_label.text() == "已垫抽数（距上次 UP）"
            panel.set_card(card(name="固定剧目", has_up=False, auto=5, total=10))
            pump()
            assert panel._target_is_up is False
            assert panel.manual_label.text() == "已垫抽数（距上次五星）"
            assert panel.manual_edit.text() == "5"
            assert panel.result is not None
            assert panel.remaining_label.text() == "距硬保底 75 抽", panel.remaining_label.text()
            assert "UP" not in panel.remaining_label.text()
            assert "UP" not in panel.next_caption.text()
            assert panel.chart.target_is_up is False
            panel.set_card(card(name="限时剧目", has_up=True, auto=10, total=10))
            pump()
            assert panel._target_is_up is True
            assert panel.manual_label.text() == "已垫抽数（距上次 UP）"
            assert "UP" in panel.remaining_label.text()

            # Real Draw instances clear the >600 sample gate. The same widget
            # must switch personal fitting off when rebound to a short pool.
            draws = [gi.Draw({}, i, "2026-01-01", 5, 1, False, False, 1) for i in range(601)]
            long_card = card(total=601, auto=12, draws=draws)
            panel.set_card(long_card)
            pump()
            assert panel.personal_toggle.isVisible()
            assert panel._maybe_personal is not None
            assert panel.result is panel.base_result
            assert panel.chart.base is None
            panel.personal_toggle.click()
            pump()
            assert panel._personal is True and panel.personal_toggle.isChecked()
            assert panel.result is not panel.base_result
            assert panel.chart.primary is not None and panel.chart.base is not None
            assert "实线" in panel.chart_hint.text() and panel.chart_hint.isVisible()
            assert "个人化微调 + 原模型" in panel.chart.accessibleName()
            assert not panel.grab().isNull()

            # Manual pity still overrides the auto baseline while personal fit
            # remains checked; switching back to records restores the fit.
            panel.manual_edit.setText("40")
            panel.manual_edit.textEdited.emit("40")
            pump()
            assert panel.state.used_manual is True and panel.state.input_value == 40
            assert panel.chart.base is not None
            panel.auto_button.click()
            pump()
            assert panel.state.used_manual is False and panel.state.input_value == 12
            assert panel.chart.base is not None

            panel.set_card(card(total=10, auto=3))
            pump()
            assert panel._personal is False
            assert not panel.personal_toggle.isChecked()
            assert not panel.personal_toggle.isVisible()
            assert panel._maybe_personal is None
            assert panel.result is panel.base_result
            assert panel.chart.base is None
            assert "实线" not in panel.chart_hint.text() and "虚线" not in panel.chart_hint.text()
            assert ("社区估算" in panel.chart_hint.text() or "综合概率" in panel.chart_hint.text()), panel.chart_hint.text()
            assert panel.manual_edit.text() == "3"
            """
        )


if __name__ == "__main__":
    unittest.main()
