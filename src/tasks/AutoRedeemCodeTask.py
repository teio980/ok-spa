"""Manual, foreground-only redemption of Silver Palace gift codes."""
from __future__ import annotations

import time

from ok import Logger

from src import keybindings
from src.click_timing import click_task_relative
from src.redeem_codes import (
    BUILTIN_CODES,
    ONLINE_CODES_URL,
    classify_redemption_text,
    fetch_online_codes,
    invalid_custom_tokens,
    merge_codes,
    parse_custom_codes,
)
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask


logger = Logger.get_logger(__name__)

# Exported from the annotated 1920x1080 samples (设置 / 账户 / 兑换码).
SETTINGS_TEMPLATE = "设置入口"
ACCOUNT_TEMPLATE = "账户设置"
REDEEM_ENTRY_TEMPLATE = "兑换码入口"
MATCH_THRESHOLD = 0.8
OCR_THRESHOLD = 0.5

# Inside the matched 1920x1080 兑换码入口 row template (1824x85 at 50,858), the
# right-side 前往 action label spans x=1557..1601, y=29..50. The blank middle
# of the row is not clickable, so aim at the center of that action instead.
REDEEM_ACTION_POINT = (1579 / 1824, 40 / 85)

# Calibrated on the annotated 1920x1080 redemption dialog.
INPUT_POINT = (0.5, 0.486)
DIALOG_REGION = (0.24, 0.32, 0.76, 0.70)
FIELD_REGION = (0.33, 0.455, 0.67, 0.515)

NAVIGATION_TIMEOUT = 20.0
RESULT_TIMEOUT = 8.0

_STATUS_BUCKETS = (
    "success",
    "already_used",
    "expired",
    "invalid",
    "busy",
    "failed",
    "unconfirmed",
    "dialog_closed",
)


class AutoRedeemCodeTask(ForegroundGuard, MyBaseTask):
    """Open the redemption dialog and submit each configured code once."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("redeem")
        self.name = "Auto Redeem Codes"
        self.description = (
            "From the game, open Settings > Account > Redemption Code, enter each "
            "code, verify the field text and confirm it once. Active China-server codes "
            "come from a continuously updated 9game guide post, with four built-in "
            "codes and an optional custom list as fallback and supplement. Rewards are "
            "delivered by in-game mail. Requires the Simplified Chinese UI, a 16:9 "
            "foreground game window and manual start. A result is marked successful "
            "only when the game shows a recognized success message; other submissions "
            "are reported as unconfirmed, already used, invalid/expired or failed."
        )
        self.default_config.update({
            "Custom Codes": "",
            "Fetch Online Codes": True,
        })
        self.config_description.update({
            "Custom Codes": (
                "Extra codes to redeem after the online/built-in list. Separate several "
                "codes with commas, semicolons or spaces; letters and digits only, "
                "4–32 characters each. Codes are converted to uppercase and duplicates "
                "are skipped. Leave empty when no extra codes are needed."
            ),
            "Fetch Online Codes": (
                "Fetch currently listed China-server codes from the continuously updated "
                "9game post at https://www.9game.cn/baiyinzhicheng/12278924.html before "
                "starting. If the page is unavailable or has no recognized codes, the "
                "four built-in codes (SP777, SP888, SP1214, "
                "SILVERPALACE1214) and Custom Codes are still used."
            ),
        })
        self.last_report = None

    def validate_config(self, key, value):
        if key == "Fetch Online Codes":
            if not isinstance(value, bool):
                return "Fetch Online Codes must be true or false."
            return None
        if key == "Custom Codes":
            if value is None:
                return None
            if not isinstance(value, str):
                return "Custom Codes must be a line of text."
            invalid = invalid_custom_tokens(value)
            if invalid:
                sample = ", ".join(invalid[:3])
                return (
                    f"Custom Codes contains an unsupported entry ({sample}). "
                    "Use 4–32 uppercase letters or digits per code."
                )
            return None
        return None

    # ------------------------------------------------------------------ input
    def _input_allowed(self):
        decision = self._input_guard_check()
        if not decision.ok:
            self.log_warning(decision.detail or f"Input blocked ({decision.code}).")
            return False
        return True

    @staticmethod
    def _box_center(box, frame):
        height, width = frame.shape[:2]
        return (
            (float(box.x) + float(box.width) / 2.0) / float(width),
            (float(box.y) + float(box.height) / 2.0) / float(height),
        )

    def _click_box(self, box, frame):
        return self._click_ui(*self._box_center(box, frame))

    def _click_ui(self, rx, ry):
        """Hover, re-check the input guard, then press through ok-script."""
        if not self._input_allowed():
            return False
        return click_task_relative(
            self, rx, ry, recheck=self._input_allowed)

    @staticmethod
    def _redeem_entry_point(box, frame):
        """Relative point on the right-side 前往 action within a matched row."""
        height, width = frame.shape[:2]
        return (
            (float(box.x) + float(box.width) * REDEEM_ACTION_POINT[0]) / float(width),
            (float(box.y) + float(box.height) * REDEEM_ACTION_POINT[1]) / float(height),
        )

    def _click_redeem_entry(self, box, frame):
        return self._click_ui(*self._redeem_entry_point(box, frame))

    def _press_escape(self):
        if not self._input_allowed():
            return False
        self.send_key(keybindings.key_for("back"), after_sleep=0.35)
        return True

    def _type_code(self, code):
        """Focus, clear and type one code, always releasing a held Ctrl."""
        if not self._input_allowed():
            return False
        if not self._click_ui(*INPUT_POINT):
            return False
        ctrl_down = False
        try:
            if not self._input_allowed():
                return False
            ctrl_down = True
            self.send_key_down("ctrl")
            decision = self._input_guard_check(owned_controls=("ctrl",))
            if not decision.ok:
                self.log_warning(decision.detail or f"Input blocked ({decision.code}).")
                return False
            self.send_key("a", down_time=0.03, after_sleep=0.04)
            self.send_key_up("ctrl")
            ctrl_down = False
            if not self._input_allowed():
                return False
            self.send_key("backspace", down_time=0.03, after_sleep=0.05)
            for character in code:
                if not self._input_allowed():
                    return False
                self.send_key(character, down_time=0.03, after_sleep=0.035)
        except Exception as error:
            self.log_warning(
                f"Typing stopped after {type(error).__name__}; the code was not confirmed."
            )
            return False
        finally:
            if ctrl_down:
                try:
                    self.send_key_up("ctrl")
                except Exception:
                    logger.exception("Could not release Ctrl after typing a redeem code.")
        self.sleep(0.15)
        return True

    # ------------------------------------------------------------------- OCR
    def _dialog_ocr(self, frame):
        return self.ocr(
            x=DIALOG_REGION[0],
            y=DIALOG_REGION[1],
            to_x=DIALOG_REGION[2],
            to_y=DIALOG_REGION[3],
            frame=frame,
            threshold=OCR_THRESHOLD,
        ) or []

    @staticmethod
    def _compact(box):
        return "".join(str(getattr(box, "name", "") or "").split())

    def _is_dialog(self, boxes):
        texts = [self._compact(box) for box in boxes]
        if any("输入兑换码" in text for text in texts):
            return True
        return any("确认" in text for text in texts) and any("取消" in text for text in texts)

    def _field_text(self, frame):
        boxes = self.ocr(
            x=FIELD_REGION[0],
            y=FIELD_REGION[1],
            to_x=FIELD_REGION[2],
            to_y=FIELD_REGION[3],
            frame=frame,
            threshold=OCR_THRESHOLD,
        ) or []
        text = "".join(self._compact(box).upper() for box in boxes)
        return "".join(
            character for character in text
            if "A" <= character <= "Z" or "0" <= character <= "9"
        )

    def _scan_result(self, frame):
        boxes = self.ocr(frame=frame, threshold=OCR_THRESHOLD) or []
        for box in boxes:
            status = classify_redemption_text(getattr(box, "name", ""))
            if status != "unknown":
                return status
        return "unknown"

    # -------------------------------------------------------------- navigation
    def _observe_ui(self, frame=None):
        """Classify one frame as dialog / redeem row / account tab / settings."""
        if frame is None:
            frame = self.next_frame()
        central = self._dialog_ocr(frame)
        if self._is_dialog(central):
            return "dialog", frame, None, central
        for state, template in (
            ("redeem", REDEEM_ENTRY_TEMPLATE),
            ("account", ACCOUNT_TEMPLATE),
            ("settings", SETTINGS_TEMPLATE),
        ):
            box = self.find_one(template, threshold=MATCH_THRESHOLD, frame=frame)
            if box:
                return state, frame, box, central
        return "unknown", frame, None, central

    def _wait_state(self, wanted, timeout):
        deadline = time.monotonic() + timeout
        while True:
            state, frame, box, central = self._observe_ui()
            if state in wanted:
                return state, frame, box, central
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return state, frame, box, central
            self.sleep(min(0.2, remaining))

    def _goto_dialog(self):
        """Resume from a known page, or press Esc until the main menu appears."""
        deadline = time.monotonic() + NAVIGATION_TIMEOUT
        escape_count = 0
        settings_clicks = 0
        account_clicks = 0
        redeem_clicks = 0
        state, frame, box, _ = self._observe_ui()
        while time.monotonic() < deadline:
            if state == "dialog":
                return True
            if state == "redeem":
                if redeem_clicks >= 2:
                    break
                if not self._click_redeem_entry(box, frame):
                    return False
                redeem_clicks += 1
                state, frame, box, _ = self._wait_state({"dialog"}, 3.0)
                continue
            if state == "account":
                if account_clicks >= 2:
                    break
                if not self._click_box(box, frame):
                    return False
                account_clicks += 1
                state, frame, box, _ = self._wait_state({"account", "redeem"}, 3.0)
                continue
            if state == "settings":
                if settings_clicks >= 2:
                    break
                if not self._click_box(box, frame):
                    return False
                settings_clicks += 1
                state, frame, box, _ = self._wait_state({"account", "redeem"}, 3.5)
                continue
            remaining = deadline - time.monotonic()
            if escape_count >= 8 or remaining < 0.35:
                break
            if not self._press_escape():
                return False
            escape_count += 1
            state, frame, box, _ = self._wait_state(
                {"dialog", "redeem", "account", "settings"},
                min(1.2, max(0.1, deadline - time.monotonic())),
            )
        return False

    # --------------------------------------------------------------- one code
    def _enter_and_verify(self, code):
        """Never confirm unless OCR reads exactly the intended code in the field."""
        for attempt in range(2):
            if not self._type_code(code):
                return False
            frame = self.next_frame()
            observed = self._field_text(frame)
            if observed == code:
                return True
            self.log_warning(
                f"Code field check did not match on attempt {attempt + 1} "
                f"(read {observed or 'nothing'}); no confirmation was sent."
            )
        return False

    def _confirm(self, code):
        """Recheck the field and locate the 确认 button on a brand-new frame."""
        frame = self.next_frame()
        boxes = self._dialog_ocr(frame)
        if not self._is_dialog(boxes):
            return False
        if self._field_text(frame) != code:
            self.log_warning("The code field changed before confirmation; no click was sent.")
            return False
        confirm_box = next(
            (box for box in boxes if "确认" in self._compact(box)), None
        )
        if confirm_box is None:
            return False
        return self._click_box(confirm_box, frame)

    def _wait_result(self):
        deadline = time.monotonic() + RESULT_TIMEOUT
        while True:
            frame = self.next_frame()
            status = self._scan_result(frame)
            if status != "unknown":
                return status
            if not self._is_dialog(self._dialog_ocr(frame)):
                return "dialog_closed"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "unconfirmed"
            self.sleep(min(0.2, remaining))

    def _settle_after_result(self):
        """Wait for a toast to clear; inline messages may clear on the next input."""
        deadline = time.monotonic() + 3.0
        while True:
            frame = self.next_frame()
            if self._scan_result(frame) == "unknown":
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Do not abandon remaining codes: typing the next code usually
                # clears inline feedback. Navigation is re-observed per code.
                return True
            self.sleep(min(0.2, remaining))

    # ---------------------------------------------------------------- report
    def _collect_codes(self, report):
        online = []
        if bool(self.config.get("Fetch Online Codes", True)):
            try:
                online = fetch_online_codes()
            except Exception as error:
                self.log_warning(
                    "Online redeem-code list unavailable "
                    f"({type(error).__name__}); using built-in and custom codes."
                )
            else:
                if not online:
                    self.log_warning(
                        "Online redeem-code page had no recognized active codes; "
                        "using built-in and custom codes."
                    )
                else:
                    report["online_source"] = ONLINE_CODES_URL
                    report["online_codes"] = list(online)
        raw_custom = self.config.get("Custom Codes", "")
        invalid = invalid_custom_tokens(raw_custom)
        if invalid:
            self.log_warning(
                "Ignored invalid custom redeem-code entries: " + ", ".join(invalid[:5])
            )
        custom = parse_custom_codes(raw_custom)
        codes = merge_codes(online, BUILTIN_CODES, custom)
        report["codes"] = list(codes)
        return codes

    @staticmethod
    def _summary(report):
        parts = [
            f"success {len(report['success'])}",
            f"already used {len(report['already_used'])}",
            f"invalid/expired {len(report['invalid']) + len(report['expired'])}",
            f"unconfirmed {len(report['unconfirmed']) + len(report['dialog_closed'])}",
            f"skipped {len(report['skipped'])}",
        ]
        if report["busy"]:
            parts.append(f"busy {len(report['busy'])}")
        if report["failed"]:
            parts.append(f"failed {len(report['failed'])}")
        summary = "Redeem codes finished: " + ", ".join(parts) + "."
        if report.get("error"):
            summary += f" Error: {report['error']}"
        return summary

    @staticmethod
    def _report_ok(report):
        if report.get("error"):
            return False
        if not report["submitted"] and not report["already_used"]:
            return False
        return not any(
            report[key]
            for key in (
                "invalid", "expired", "busy", "failed", "unconfirmed",
                "dialog_closed", "skipped",
            )
        )

    # ------------------------------------------------------------------- run
    def run(self):
        report = {key: [] for key in (*_STATUS_BUCKETS, "submitted", "skipped")}
        self.last_report = report
        try:
            codes = self._collect_codes(report)
            if not codes:
                self.log_warning("No redeem codes are configured.")
            elif not self._goto_dialog():
                report["skipped"].extend(codes)
                self.log_warning(
                    "Could not reach the redemption dialog; no code was entered."
                )
            else:
                for index, code in enumerate(codes):
                    if self.exit_is_set():
                        report["skipped"].extend(codes[index:])
                        break
                    state, _, _, _ = self._observe_ui()
                    if state != "dialog" and not self._goto_dialog():
                        report["skipped"].extend(codes[index:])
                        break
                    if not self._enter_and_verify(code):
                        report["skipped"].append(code)
                        continue
                    if not self._confirm(code):
                        report["skipped"].append(code)
                        continue
                    report["submitted"].append(code)
                    status = self._wait_result()
                    report[status].append(code)
                    self.log_info(f"Redeem code {code}: {status}.")
                    if index < len(codes) - 1:
                        if not self._settle_after_result():
                            report["skipped"].extend(codes[index + 1:])
                            self.log_warning(
                                "A result message stayed on screen; remaining codes were not entered."
                            )
                            break
                        self.sleep(0.3)
        except Exception as error:
            logger.exception(error)
            report["error"] = f"{type(error).__name__}: {error}"
        summary = self._summary(report)
        self.last_report = report
        self.info_set("Task Result", summary)
        self.log_info(summary, notify=True)
        ok = self._report_ok(report)
        if not ok:
            counts = {
                key: len(report[key])
                for key in (*_STATUS_BUCKETS, "submitted", "skipped")
            }
            code = "redeem_error" if report.get("error") else "redeem_unconfirmed"
            self.capture_failure(
                summary,
                code=code,
                error=report.get("error") or summary,
                details={"counts": counts},
            )
        return ok
