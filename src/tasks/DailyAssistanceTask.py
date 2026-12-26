"""Opt-in, current-page assistance. Never navigate to a shop or a dispatch slot."""
import re

from src.daily_rewards import DailyRewardsRunner, RewardsError, TaskRewardsSession
from src.daily_rewards_reader import gray
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

MONTHLY = "Monthly Card"
DISPATCH = "Estate Dispatch"
ROAM = "Activity Rewards"
BLOCKED = ("续订", "续费", "购买", "充值", "支付", "消耗", "加速", "确认", "已领取",
           "已满", "召回", "撤回", "替换", "钻石", "￥", "¥")


def target(mode, rows):
    """Accept a single explicit free action on a positively identified page."""
    labels = {word for word, _, _ in rows}
    if any(term in word for word in labels for term in BLOCKED):
        return None
    if mode == MONTHLY:
        if not labels.intersection({"小月卡", "月卡"}) or "每日奖励" not in labels:
            return None
        actions = {"免费领取", "领取今日奖励"}
    elif mode == DISPATCH:
        if "地产派遣" not in labels or "空闲" not in labels:
            return None
        slots = [re.fullmatch(r"(?:派遣中|派遣数量)([0-9])/([1-9])", word) for word, _, _ in rows]
        counts = [m.groups() for m in slots if m]
        if len(counts) != 1 or int(counts[0][0]) >= int(counts[0][1]):
            return None
        actions = {"一键派遣", "免费派遣"}
    else:
        return None
    hits = [row for row in rows if row[0] in actions]
    if len(hits) == 1 and 0 < hits[0][1] < 1280 and 0 < hits[0][2] < 720:
        return hits[0]
    return None


class AssistanceRunner(DailyRewardsRunner):
    def assist(self, mode):
        self._check()
        image = self._capture()
        if mode == ROAM:
            if not self.reader.world(gray(image)):
                raise RewardsError("Start the activity claim from the world.")
            report = self.run()
            if report.outcome != "completed" or not report.returned_home:
                raise RewardsError(report.reason or "Activity claim result was not confirmed.")
            return "Activity check completed."

        def read(frame):
            return self.reader.words(frame, 0, 0, 1280, 720, threshold=.90)

        first = target(mode, read(image))
        if first is None:
            raise RewardsError("No free action was confirmed; skipped.")
        self._wait(.35)
        second = target(mode, read(self._capture()))
        if not second or first[0] != second[0] or max(abs(first[i] - second[i]) for i in (1, 2)) > 6:
            raise RewardsError("The page changed; skipped.")
        self._click(*second[1:])
        for _ in range(6):
            self._wait(.5)
            self._check()
            result = self._capture()
            if mode == MONTHLY and self.reader.scene(result) == "got":
                return "Monthly card receipt confirmed."
            if mode == DISPATCH and any(word == "派遣成功" for word, _, _ in read(result)):
                return "Dispatch success confirmed."
        raise RewardsError("Action result was not confirmed; verify it manually and do not click again.")


class DailyAssistanceTask(ForegroundGuard, MyBaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("assist")
        self.name = "Daily Assistance"
        self.description = "Experimental. Open the monthly card or dispatch page first, or check activity from the world."
        self.default_config.update({"Assistance Mode": "Off"})
        self.config_type.update({"Assistance Mode": {"options": ["Off", MONTHLY, DISPATCH, ROAM]}})

    def validate_config(self, key, value):
        if key == "Assistance Mode" and value not in ("Off", MONTHLY, DISPATCH, ROAM):
            return "Unknown assistance mode."

    def run(self):
        mode = self.config.get("Assistance Mode", "Off")
        if mode == "Off" or self.validate_config("Assistance Mode", mode):
            self.info_set("Task Result", "Select a daily assistance mode.")
            return False
        try:
            message = AssistanceRunner(TaskRewardsSession(self), sections=("roam",)).assist(mode)
        except RewardsError as exc:
            self.info_set("Task Result", str(exc))
            return False
        self.info_set("Task Result", message)
        return True
