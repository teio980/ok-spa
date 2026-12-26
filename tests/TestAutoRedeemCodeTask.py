"""Offline tests for redeem-code parsing, result wording and the manual task."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from ok.core.translation import get_translations

from src.redeem_codes import (
    BUILTIN_CODES,
    classify_redemption_text,
    invalid_custom_tokens,
    merge_codes,
    normalize_code,
    parse_custom_codes,
    parse_online_codes,
)
from src.tasks.AutoRedeemCodeTask import AutoRedeemCodeTask


def box(name, x=0, y=0, width=100, height=30):
    return SimpleNamespace(name=name, x=x, y=y, width=width, height=height)


def frame():
    return np.zeros((1080, 1920, 3), dtype=np.uint8)


def make_task():
    task = AutoRedeemCodeTask(Mock(), None)
    task.config = dict(task.default_config)
    task.sleep = Mock()
    task.info_set = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task.capture_failure = Mock(return_value=None)
    task.send_key = Mock()
    task.send_key_down = Mock()
    task.send_key_up = Mock()
    task.move_relative = Mock()
    task.click_relative = Mock()
    task.exit_is_set = Mock(return_value=False)
    task._input_guard_check = Mock(
        return_value=SimpleNamespace(ok=True, code="", detail="")
    )
    task.next_frame = Mock(return_value=frame())
    return task


class TestRedeemCodes(unittest.TestCase):
    def test_normalize_code(self):
        self.assertEqual(normalize_code(" sp777 "), "SP777")
        self.assertEqual(normalize_code("silverpalace1214"), "SILVERPALACE1214")
        for raw in ("", "ABC", "A" * 33, "BAD-CODE", "兑换码", None, 1234):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_code(raw), "")

    def test_custom_codes_split_normalize_dedupe_and_report_invalid(self):
        raw = "sp777, NEWCODE；sp777， 1234、ab; BAD-CODE"
        self.assertEqual(parse_custom_codes(raw), ["SP777", "NEWCODE", "1234"])
        self.assertEqual(invalid_custom_tokens(raw), ["ab", "BAD-CODE"])
        self.assertEqual(parse_custom_codes(None), [])

    def test_merge_keeps_priority_and_removes_duplicates(self):
        merged = merge_codes(["newcode", "sp777"], BUILTIN_CODES, ["SP888", "mine1"])
        self.assertEqual(merged[:3], ["NEWCODE", "SP777", "SP888"])
        self.assertEqual(merged[-1], "MINE1")
        self.assertEqual(len(merged), len(set(merged)))
        self.assertEqual(merge_codes([], ["bad"]), [])

    def test_parser_reads_only_codes_in_the_article_list(self):
        page = """
        <nav><p>SP999</p></nav>
        <article>
          <p>作者：九游</p>
          <p>往期兑换码：</p>
          <p>OLDCODE</p>
          <p><strong>兑换码：</strong></p>
          <p><span>SILVERPALACE1214</span></p>
          <p> </p>
          <p>sp1214</p>
          <p>SP777、SP888</p>
          <p>兑换方法：设置 - 账户 - 兑换码</p>
          <p>STRAYCODE</p>
        </article>
        <article><p>SECONDARTICLE</p></article>
        <script>window.__DATA__ = "SCRIPTCODE";</script>
        """
        self.assertEqual(
            parse_online_codes(page),
            ["SILVERPALACE1214", "SP1214", "SP777", "SP888"],
        )
        self.assertEqual(parse_online_codes("<html><body>none</body></html>"), [])

    def test_result_wording_prefers_specific_reasons(self):
        cases = {
            "兑换成功！奖励已发送至邮箱": "success",
            "该兑换码已被使用": "already_used",
            "兑换失败：兑换码已过期": "expired",
            "兑换失败：兑换码不存在": "invalid",
            "请求过于频繁，请稍后重试": "busy",
            "兑换失败": "failed",
            "请稍后再试": "busy",
            "请输入兑换码": "unknown",
            "": "unknown",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify_redemption_text(text), expected)


class TestAutoRedeemCodeTask(unittest.TestCase):
    def test_defaults_validation_and_chinese_translation(self):
        task = make_task()
        self.assertEqual(task.default_config["Custom Codes"], "")
        self.assertTrue(task.default_config["Fetch Online Codes"])
        self.assertIsNone(task.validate_config("Custom Codes", "sp777, NEW888"))
        self.assertIsNone(task.validate_config("Custom Codes", ""))
        self.assertIsNotNone(task.validate_config("Custom Codes", "bad-code"))
        self.assertIsNotNone(task.validate_config("Custom Codes", 123))
        self.assertIsNone(task.validate_config("Fetch Online Codes", False))
        self.assertIsNotNone(task.validate_config("Fetch Online Codes", 1))
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "自动兑换兑换码")
        self.assertNotEqual(tr(task.description), task.description)
        for text in (*task.config_description.keys(), *task.config_description.values()):
            self.assertNotEqual(tr(text), text)

    def test_dialog_detection_accepts_placeholder_or_confirm_cancel(self):
        task = make_task()
        self.assertTrue(task._is_dialog([box("输入兑换码")]))
        self.assertTrue(task._is_dialog([box("确 认"), box("取 消")]))
        self.assertFalse(task._is_dialog([box("确认")]))
        self.assertFalse(task._is_dialog([box("账户设置")]))

    def test_field_text_keeps_only_letters_and_digits(self):
        task = make_task()
        task.ocr = Mock(return_value=[box(" s p 7"), box("77\n"), box("确认")])
        self.assertEqual(task._field_text(frame()), "SP777")
        self.assertEqual(task.ocr.call_args.kwargs["frame"].shape, (1080, 1920, 3))

    def test_type_code_releases_ctrl_when_typing_raises(self):
        task = make_task()

        def send_key(key, **kwargs):
            if key == "a":
                raise RuntimeError("injected input failure")

        task.send_key.side_effect = send_key
        self.assertFalse(task._type_code("SP777"))
        task.click_relative.assert_called_once_with(
            0.5, 0.486, down_time=0.08, after_sleep=0.06)
        task.move_relative.assert_called_once_with(0.5, 0.486)
        task.send_key_down.assert_called_once_with("ctrl")
        task.send_key_up.assert_called_once_with("ctrl")
        task.log_warning.assert_called_once()

    def test_enter_and_verify_retries_then_accepts_exact_text(self):
        task = make_task()
        task._type_code = Mock(return_value=True)
        task._field_text = Mock(side_effect=["SP77", "SP777"])
        self.assertTrue(task._enter_and_verify("SP777"))
        self.assertEqual(task._type_code.call_count, 2)
        task.log_warning.assert_called_once()

        task = make_task()
        task._type_code = Mock(return_value=True)
        task._field_text = Mock(return_value="SP77")
        self.assertFalse(task._enter_and_verify("SP777"))
        self.assertEqual(task._type_code.call_count, 2)

    def test_confirm_refuses_changed_field_or_missing_button(self):
        task = make_task()
        dialog = [box("输入兑换码"), box("取消"), box("确认", 1000, 700, 100, 50)]
        task._dialog_ocr = Mock(return_value=dialog)
        task._click_box = Mock(return_value=True)
        task._field_text = Mock(return_value="SP888")
        self.assertFalse(task._confirm("SP777"))
        task._click_box.assert_not_called()

        task._field_text = Mock(return_value="SP777")
        self.assertTrue(task._confirm("SP777"))
        task._click_box.assert_called_once_with(dialog[2], task.next_frame.return_value)

        task._dialog_ocr = Mock(return_value=[box("输入兑换码"), box("取消")])
        self.assertFalse(task._confirm("SP777"))

    def test_wait_result_handles_success_closed_and_timeout(self):
        task = make_task()
        task._scan_result = Mock(return_value="success")
        self.assertEqual(task._wait_result(), "success")

        task = make_task()
        task._scan_result = Mock(return_value="unknown")
        task._dialog_ocr = Mock(return_value=[])
        task._is_dialog = Mock(return_value=False)
        self.assertEqual(task._wait_result(), "dialog_closed")

        task = make_task()
        task._scan_result = Mock(return_value="unknown")
        task._dialog_ocr = Mock(return_value=[])
        task._is_dialog = Mock(return_value=True)
        with patch("src.tasks.AutoRedeemCodeTask.RESULT_TIMEOUT", 0.0):
            self.assertEqual(task._wait_result(), "unconfirmed")

    def test_collect_codes_orders_online_builtin_and_custom(self):
        task = make_task()
        task.config = {
            "Fetch Online Codes": True,
            "Custom Codes": "mycode1， sp888; abc",
        }
        report = {}
        with patch(
            "src.tasks.AutoRedeemCodeTask.fetch_online_codes",
            return_value=["spnew", "sp777"],
        ):
            codes = task._collect_codes(report)
        self.assertEqual(codes[:2], ["SPNEW", "SP777"])
        self.assertEqual(codes[-1], "MYCODE1")
        self.assertEqual(set(BUILTIN_CODES), set(codes) - {"SPNEW", "MYCODE1"})
        self.assertEqual(report["online_codes"], ["spnew", "sp777"])
        self.assertEqual(report["codes"], codes)
        task.log_warning.assert_called_once()
        self.assertIn("abc", task.log_warning.call_args.args[0])

    def test_collect_codes_falls_back_when_online_source_fails(self):
        task = make_task()
        task.config = {"Fetch Online Codes": True, "Custom Codes": "MINE1"}
        report = {}
        with patch(
            "src.tasks.AutoRedeemCodeTask.fetch_online_codes",
            side_effect=OSError("offline"),
        ):
            codes = task._collect_codes(report)
        self.assertEqual(codes, [*BUILTIN_CODES, "MINE1"])
        self.assertNotIn("online_source", report)
        task.log_warning.assert_called_once()

    def test_goto_dialog_clicks_right_redeem_action_and_waits_for_dialog(self):
        task = make_task()
        entry = box("兑换码入口", 50, 858, 1824, 85)
        task._observe_ui = Mock(return_value=("redeem", frame(), entry, []))
        task._wait_state = Mock(return_value=("dialog", frame(), None, []))
        self.assertTrue(task._goto_dialog())
        task.click_relative.assert_called_once_with(
            1629 / 1920, 898 / 1080, down_time=0.08, after_sleep=0.06)
        self.assertGreater(task.click_relative.call_args.args[0], 0.8)
        task.send_key.assert_not_called()

    def test_redeem_entry_point_follows_matched_row_on_scaled_frame(self):
        task = make_task()
        entry = box("兑换码入口", 60, 1029.6, 2188.8, 102)
        scaled_frame = np.zeros((1296, 2304, 3), dtype=np.uint8)
        x, y = task._redeem_entry_point(entry, scaled_frame)
        self.assertAlmostEqual(x, 1954.8 / 2304)
        self.assertAlmostEqual(y, 1077.6 / 1296)

    def test_redeem_entry_click_obeys_input_guard(self):
        task = make_task()
        entry = box("兑换码入口", 50, 858, 1824, 85)
        task._observe_ui = Mock(return_value=("redeem", frame(), entry, []))
        task._input_guard_check = Mock(
            return_value=SimpleNamespace(ok=False, code="blocked", detail="not now")
        )
        self.assertFalse(task._goto_dialog())
        task.click_relative.assert_not_called()

    def test_redeem_entry_rechecks_guard_after_hover_before_pressing(self):
        task = make_task()
        entry = box("兑换码入口", 50, 858, 1824, 85)
        task._input_guard_check = Mock(side_effect=[
            SimpleNamespace(ok=True, code="", detail=""),
            SimpleNamespace(ok=False, code="user_input", detail="user is typing"),
        ])
        self.assertFalse(task._click_redeem_entry(entry, frame()))
        task.move_relative.assert_called_once()
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_not_called()

    def test_run_processes_every_code_and_reports_results(self):
        task = make_task()
        task._collect_codes = Mock(return_value=["SP777", "SP888"])
        task._goto_dialog = Mock(return_value=True)
        task._observe_ui = Mock(return_value=("dialog", frame(), None, []))
        task._enter_and_verify = Mock(return_value=True)
        task._confirm = Mock(return_value=True)
        task._wait_result = Mock(side_effect=["success", "already_used"])
        task._settle_after_result = Mock(return_value=True)
        with patch("src.task_diagnostics.record_diagnostic"):
            self.assertTrue(task.run())
        report = task.last_report
        self.assertEqual(report["submitted"], ["SP777", "SP888"])
        self.assertEqual(report["success"], ["SP777"])
        self.assertEqual(report["already_used"], ["SP888"])
        self.assertEqual(task._enter_and_verify.call_count, 2)
        self.assertEqual(task._confirm.call_count, 2)
        self.assertEqual(task._settle_after_result.call_count, 1)
        task.info_set.assert_called_once()
        self.assertEqual(task.info_set.call_args.args[0], "Task Result")
        task.log_info.assert_called_with(task.info_set.call_args.args[1], notify=True)

    def test_run_reports_failure_and_unreachable_dialog_honestly(self):
        task = make_task()
        task._collect_codes = Mock(return_value=["SP777"])
        task._goto_dialog = Mock(return_value=True)
        task._observe_ui = Mock(return_value=("dialog", frame(), None, []))
        task._enter_and_verify = Mock(return_value=True)
        task._confirm = Mock(return_value=True)
        task._wait_result = Mock(return_value="failed")
        with patch("src.task_diagnostics.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertEqual(task.last_report["failed"], ["SP777"])
        self.assertIn("failed 1", task.info_set.call_args.args[1])

        task = make_task()
        task._collect_codes = Mock(return_value=["SP777", "SP888"])
        task._goto_dialog = Mock(return_value=False)
        task._enter_and_verify = Mock()
        with patch("src.task_diagnostics.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertEqual(task.last_report["skipped"], ["SP777", "SP888"])
        task._enter_and_verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
