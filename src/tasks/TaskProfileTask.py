"""Run snapshots of the selected task settings on the existing executor thread."""
from copy import deepcopy
from datetime import date

from src.compat.ok_script.task_runner import app_of, prepare_foreground
from src.daily_rewards import TaskRewardsSession
from src.daily_rewards_reader import RewardsReader, gray, normalize_frame
from src.pending_charges import default_ledger
from src.profile_ledger import ProfileLedger
from src.task_icons import task_icon
from src.task_profiles import (TASKS, ProfileError, cycle_settings, execute,
                               export_profiles_text, import_profiles_text, parse_plan,
                               parse_weekdays)
from src.tasks.MyBaseTask import MyBaseTask
from src.tasks.foreground import ForegroundGuard


def _store_config_values(config, values):
    """Write imported values through Config.__setitem__ so they reach disk.

    ``Config.__setitem__`` silently drops a value its validator refuses, so the
    write is read back and any key that did not stick is returned to the caller
    instead of disappearing without a word.
    """
    stuck = []
    for key, value in values.items():
        config[key] = value
        if config.get(key) != value:
            stuck.append(key)
    return stuck


class TaskProfileTask(ForegroundGuard, MyBaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "Task Profiles"
        self.description = "Experimental. Enter task names separated by commas. Check interrupted steps before skipping."
        self.icon = task_icon("profile")
        self.default_config.update({
            "Selected Profile": "A", "Plan A": "estate,daily",
            "Plan B": "training,redvine", "Profile Action": "Off",
            "Profile Repeat": 1, "Profile Interval (s)": 0,
            "Profile Cooldown (s)": 0, "Profile Weekdays": "",
        })
        self.config_type.update({
            "Selected Profile": {"options": ["A", "B"]},
            "Profile Action": {"options": ["Off", "Start", "Resume", "Confirm and Skip"]},
        })
        for key in ("Plan A", "Plan B"):
            self.config_description[key] = "Use estate, daily, training, redvine or coffee. Put redvine or coffee last."
        self.config_description.update({
            "Profile Repeat": "How many times to run the whole plan (1–99).",
            "Profile Interval (s)": "Seconds to wait between completed plan cycles (0–86400).",
            "Profile Cooldown (s)": "Seconds to wait between steps inside a cycle (0–86400).",
            "Profile Weekdays": "Optional comma-separated weekdays 1–7 (Monday–Sunday); empty runs every day.",
        })

    def validate_config(self, key, value):
        if key in ("Plan A", "Plan B"):
            try:
                parse_plan(value)
            except ProfileError as exc:
                return str(exc)
        if key in ("Profile Repeat", "Profile Interval (s)", "Profile Cooldown (s)"):
            try:
                cycle_settings({key: value})
            except ProfileError as exc:
                return str(exc)
            return None
        if key == "Profile Weekdays":
            try:
                parse_weekdays(value)
            except ProfileError as exc:
                return str(exc)
            return None
        if key in self.config_type and value not in self.config_type[key]["options"]:
            return "Invalid profile option."

    def run(self):
        try:
            message = self._run_plan()
        except (ProfileError, OSError, ValueError) as exc:
            self.info_set("Task Result", str(exc))
            return False
        self.info_set("Task Result", message)
        return True

    def _run_plan(self):
        profile = self.config.get("Selected Profile")
        action = self.config.get("Profile Action")
        if profile not in ("A", "B") or action not in ("Start", "Resume", "Confirm and Skip"):
            raise ProfileError("Choose a profile and an action first.")
        steps = parse_plan(self.config.get("Plan " + profile))
        registered = {type(task).__name__: task for task in self.executor.onetime_tasks}
        selected = {}
        for step in steps:
            task = registered.get(TASKS[step])
            if not task or task.enabled or task.running:
                raise ProfileError(f"{step} is unavailable or already running.")
            selected[step] = task
        settings = {name: deepcopy(dict(task.config)) for name, task in selected.items()}
        ledger = default_ledger()
        reader = RewardsReader()
        session = TaskRewardsSession(self)
        method = self.executor.method

        def ready():
            if ledger.snapshot().blocked:
                return False
            for _ in range(2):
                if session.stopped() or not session.foreground() or not session.input_ready()[0]:
                    return False
                image = normalize_frame(session.capture())
                if image is None or self.executor.method is not method or not reader.world(gray(image)):
                    return False
                session.sleep(.2)
            return not session.stopped() and self.executor.method is method

        def run_step(step):
            parent = self
            original = selected[step]
            if original.enabled or original.running:
                return False

            # Do not enable/enqueue or change the live task. The executor keeps
            # this profile as its current task, including pause and stop checks.
            class Step(type(original)):
                @property
                def enabled(self):
                    return parent.enabled and parent.executor.method is method

            child = Step(self.executor, app_of(self))
            child.config = deepcopy(settings[step])
            child.info = self.info
            self.info_set("Task Result", f"{profile} · {step}")
            if not child.enabled:
                return False
            # A one-time run brings the window forward before its first frame
            # (TaskExecutor._prepare_task_for_run); the step must do the same or
            # a window lost between two steps makes ready() fail the plan.
            prepare_foreground(self.executor)
            return child.run()

        cycles = cycle_settings(self.config)

        def resources_for(step):
            cfg = settings.get(step, {})
            if step == "training":
                return ("energy",)
            if step == "daily":
                if cfg.get("Run Auto Training") and not cfg.get("Read Only (No Claim)"):
                    return ("energy",)
                return ()
            if step == "coffee":
                return ("leisure",) if cfg.get("Reward Claim Limit", 0) else ()
            if step == "redvine":
                if cfg.get("Claim Rewards") and cfg.get("Reward Claim Limit", 0):
                    return ("leisure",)
            return ()

        path = ledger.path.parent / f"profile-{profile}.json"
        resource_ledger = ProfileLedger(path.with_name(f"profile-{profile}-resources.json"))
        return execute(path, profile, steps, settings, action, ready, run_step,
                       cycles=cycles, sleep=session.sleep, weekday=date.today().weekday(),
                       ledger=resource_ledger, resource_for_step=resources_for)

    def _task_map(self):
        return {type(task).__name__: task
                for task in (getattr(self.executor, "onetime_tasks", None) or [])
                if type(task).__name__ in TASKS.values()}

    def export_profiles_text(self):
        return export_profiles_text(self.config, self._task_map())

    def apply_import(self, text):
        tasks = self._task_map()
        defaults = {name: dict(task.default_config) for name, task in tasks.items()}

        def validate(name, key, value):
            check = getattr(tasks.get(name), "validate_config", None)
            if not callable(check):
                return None
            try:
                return check(key, value)
            except Exception as exc:
                return str(exc)

        updates = import_profiles_text(text, defaults, validate)
        # ok.util.config.Config only persists through its own __setitem__ (and a
        # few list/save helpers); dict.update() would change memory and drop the
        # values on restart. Assign every key, then confirm the write landed.
        stuck = []
        for name, values in updates["tasks"].items():
            stuck.extend(f"{name} {key}" for key in _store_config_values(tasks[name].config, values))
        stuck.extend(key for key in _store_config_values(self.config, updates["profile"]))
        if stuck:
            raise ProfileError(
                "These imported settings were refused by the task: " + ", ".join(stuck) + ".")
        return updates
