import logging
from types import SimpleNamespace
import unittest

from src.config_options import (
    LOG_OVERLAY_ENABLED_KEY,
    LOG_OVERLAY_OPTION_NAME,
    log_overlay_option,
)
from src.log_overlay import LogFeed, redact_text, translate_log
from src.pending_entry import pending_summary


class TestLogOverlayHelpers(unittest.TestCase):
    def test_config_default_off_and_named(self):
        self.assertEqual(log_overlay_option.name, LOG_OVERLAY_OPTION_NAME)
        self.assertIs(log_overlay_option.default_config[LOG_OVERLAY_ENABLED_KEY], False)

    def test_redact_path_and_keep_one_short_line(self):
        self.assertEqual(
            redact_text("已保存到 D:\\1\\ok-spa\\logs\\a.log\n下一行"),
            "已保存到 <path>",
        )
        self.assertTrue(redact_text("x" * 300).endswith("…"))
        self.assertEqual(len(redact_text("x" * 300)), 120)

    def test_overlay_stays_visible_when_ok_spa_covers_game(self):
        from src.log_overlay import overlay_placement

        game_rect = (258, 170, 1920, 1080)
        self.assertEqual(
            overlay_placement(True, game_rect, 7), (276, 793, 660, 247)
        )
        # A disabled option or a minimized/unavailable game hides the panel.
        self.assertIsNone(overlay_placement(False, game_rect, 7))
        self.assertIsNone(overlay_placement(True, None, 7))
        # Waiting for the first log line still reserves one row.
        self.assertEqual(
            overlay_placement(True, (0, 0, 1000, 300), 0), (18, 18, 360, 97)
        )

    def test_task_log_translation(self):
        self.assertEqual(
            translate_log("AutoBountyTask", "完成第 1 个悬赏"),
            ("good", "完成第 1 个悬赏"),
        )
        self.assertEqual(
            translate_log("AutoBountyTask", "停止：找不到悬赏板"),
            ("bad", "停止：找不到悬赏板"),
        )
        self.assertEqual(translate_log("ok", "普通框架日志"), None)
        self.assertEqual(
            translate_log("ok", "热键注册失败", logging.ERROR),
            ("bad", "热键注册失败"),
        )
        self.assertEqual(translate_log("other", "普通日志"), None)

    def test_technical_logs_and_private_window_details_omitted(self):
        for raw in (
            "click 100 200",
            "move_to 10 20",
            "send_key f",
            "after_sleep 0.08",
            "ocr_time 12ms",
            "{\"x\": 1}",
            "window hwnd=1234",
        ):
            self.assertIsNone(translate_log("AutoBattleTask", raw), raw)
        self.assertIsNone(translate_log("AutoBattleTask", ""))
        self.assertEqual(
            translate_log("AutoBountyTask", "发现线索", logging.WARNING),
            ("warn", "发现线索"),
        )

    def test_feed_record_suffix_ok_and_dedupe(self):
        feed = LogFeed(max_lines=2)

        def record(text, name="ok", level=logging.INFO):
            return logging.LogRecord(name, level, __file__, 1, text, (), None)

        self.assertTrue(feed.handle_record(record("AutoBountyTask: 开始悬赏")))
        self.assertFalse(feed.handle_record(record("AutoBountyTask: 开始悬赏")))
        self.assertTrue(feed.handle_record(record("AutoBountyTask: 完成悬赏", level=logging.ERROR)))
        self.assertTrue(feed.handle_record(record("ok: 热键被占用", level=logging.WARNING)))
        visible = feed.visible()
        self.assertEqual(len(visible), 2)
        self.assertEqual([item[1] for item in visible], ["bad", "warn"])
        self.assertEqual(visible[0][2], "完成悬赏")
        feed.reset()
        self.assertEqual(feed.visible(), [])

    def test_feed_malformed_record_does_not_raise(self):
        class BrokenRecord:
            name = "ok"
            created = 1.0
            levelno = logging.INFO

            def getMessage(self):
                raise ValueError("bad format")

        self.assertFalse(LogFeed().handle_record(BrokenRecord()))


class TestPendingEntry(unittest.TestCase):
    def test_three_states(self):
        corrupt = pending_summary(SimpleNamespace(corrupt=True, pending=[]))
        self.assertEqual(corrupt.state, "corrupt")
        self.assertEqual(corrupt.count, 0)
        pending = pending_summary(
            SimpleNamespace(corrupt=False, pending=[object(), object()])
        )
        self.assertEqual((pending.state, pending.count), ("pending", 2))
        self.assertIn("2", pending.zh)
        self.assertIn("2", pending.en)
        clear = pending_summary(SimpleNamespace(corrupt=False, pending=[]))
        self.assertEqual((clear.state, clear.count), ("clear", 0))

    def test_hotkeys_use_distinct_registration_ids(self):
        from src.compat.ok_script.run_controls_adapter import (
            OverlayHotkey,
            PauseHotkey,
            StopHotkey,
        )

        ids = {StopHotkey.HOTKEY_ID, PauseHotkey.HOTKEY_ID, OverlayHotkey.HOTKEY_ID}
        self.assertEqual(len(ids), 3)
        self.assertEqual(OverlayHotkey.VK_F8, 0x77)
        self.assertEqual(OverlayHotkey.MODIFIERS, 0x4000)


if __name__ == "__main__":
    unittest.main()
