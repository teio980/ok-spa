"""Offline tests for the pure training stamina budget and energy-item policy."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src.training_budget import TrainingBudget, TrainingBudgetError, TrainingCharge
from src.training_energy import (
    BATTLE, PENDING, STOP, USE_STABILIZER, StabilizerReceipt, TrainingEnergy,
    TrainingEnergyError,
)
from src import training_options
from src.tasks.AutoTrainingTask import AutoTrainingTask
from src.tasks.AutoDailyTask import AutoDailyTask


def receipt(points, runs, doubled):
    return SimpleNamespace(points=points, runs=runs, doubled=doubled)


class TestTrainingTotalBudget(unittest.TestCase):
    def test_budget_bounds_and_invalid_values(self):
        for value in (-1, 481, True, 1.5, "480"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    TrainingBudget(total_budget=value)
        self.assertEqual(TrainingBudget().total_budget, 480)
        self.assertEqual(TrainingBudget(total_budget=0).total_budget, 0)
        self.assertEqual(TrainingBudget(total_budget=480).total_budget, 480)

    def test_zero_budget_means_exactly_one_battle(self):
        budget = TrainingBudget(total_budget=0, multiplier="1x")
        self.assertEqual(budget.next_charge(240), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        self.assertTrue(budget.finished(210))
        self.assertIsNone(budget.next_charge(240))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (1, 30))

    def test_zero_budget_with_auto_uses_one_doubled_battle_when_affordable(self):
        budget = TrainingBudget(total_budget=0, multiplier="auto")
        self.assertEqual(budget.next_charge(240), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        self.assertIsNone(budget.next_charge(240))
        self.assertTrue(budget.finished(240))

    def test_budget_is_a_spend_cap_and_stops_without_overspending(self):
        budget = TrainingBudget(mode="until_empty", multiplier="auto", total_budget=100)
        self.assertEqual(budget.next_charge(240), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        # 40 budget left: the doubled bill no longer fits, the single one does.
        self.assertEqual(budget.preview(180), TrainingCharge(30, 1, False))
        self.assertEqual(budget.next_charge(180), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        # 10 budget left, even with a high balance: no more battle.
        self.assertIsNone(budget.preview(240))
        self.assertIsNone(budget.next_charge(240))
        self.assertTrue(budget.finished(240))
        self.assertEqual(budget.confirmed_points, 90)
        self.assertLessEqual(budget.confirmed_points, 100)

    def test_budget_can_be_spent_exactly_up_to_480(self):
        budget = TrainingBudget(mode="until_empty", multiplier="auto", total_budget=480)
        for index in range(8):
            self.assertEqual(budget.next_charge(240), TrainingCharge(60, 1, True), index)
            budget.settle(receipt(60, 1, True))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (8, 480))
        self.assertTrue(budget.finished(240))
        self.assertIsNone(budget.next_charge(240))

    def test_total_budget_31_to_59_allows_only_single_bills(self):
        budget = TrainingBudget(total_budget=45, multiplier="auto")
        self.assertEqual(budget.next_charge(240), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        self.assertIsNone(budget.next_charge(240))
        self.assertTrue(budget.finished(240))

    def test_explicit_double_never_falls_back_under_the_budget(self):
        budget = TrainingBudget(total_budget=90, multiplier="2x")
        self.assertEqual(budget.next_charge(240), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        self.assertEqual(budget.total_budget - budget.confirmed_points, 30)
        self.assertIsNone(budget.next_charge(240))
        self.assertTrue(budget.finished(240))

    def test_natural_recovery_does_not_refill_the_spend_cap(self):
        budget = TrainingBudget(multiplier="auto", total_budget=60)
        self.assertEqual(budget.next_charge(60), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        # Recovery raised the balance, but the run already spent its cap.
        self.assertIsNone(budget.next_charge(240))
        self.assertTrue(budget.finished(240))

    def test_natural_recovery_still_lets_the_remaining_budget_be_spent(self):
        budget = TrainingBudget(multiplier="auto", total_budget=90)
        self.assertEqual(budget.next_charge(60), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        # Actual stamina 1 + one natural point = 2 is still too low ...
        self.assertIsNone(budget.preview(2))
        self.assertTrue(budget.finished(2))       # until_empty stops normally for now
        # ... but the remaining 30 budget is still usable once stamina allows.
        self.assertEqual(budget.next_charge(240), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        self.assertTrue(budget.finished(239))

    def test_reserve_and_fixed_mode_are_kept(self):
        budget = TrainingBudget(mode="fixed", limit_runs=2, multiplier="auto",
                                reserve=60, total_budget=100)
        self.assertEqual(budget.next_charge(90), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        # 70 left after the reserve, but only 70 budget remains: doubled 60 fits.
        self.assertEqual(budget.next_charge(130), TrainingCharge(60, 1, True))
        budget.settle(receipt(60, 1, True))
        self.assertTrue(budget.finished(70))
        self.assertIsNone(budget.next_charge(240))
        self.assertEqual(budget.confirmed_runs, 2)

    def test_fixed_reserve_shortfall_is_still_not_reported_as_finished(self):
        budget = TrainingBudget(mode="fixed", limit_runs=2, multiplier="1x",
                                reserve=60, total_budget=480)
        self.assertEqual(budget.next_charge(90), TrainingCharge(30, 1, False))
        budget.settle(receipt(30, 1, False))
        self.assertIsNone(budget.next_charge(60))
        self.assertFalse(budget.finished(60))

    def test_pending_battle_charge_blocks_replanning(self):
        budget = TrainingBudget(multiplier="1x")
        self.assertEqual(budget.next_charge(240), TrainingCharge(30, 1, False))
        with self.assertRaises(TrainingBudgetError):
            budget.preview(240)
        with self.assertRaises(TrainingBudgetError):
            budget.next_charge(240)


class TestTrainingEnergyPolicy(unittest.TestCase):
    def test_invalid_stabilizer_limit(self):
        for value in (-1, 11, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    TrainingEnergy(stabilizer_max=value)
        for value in ("yes", 1, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    TrainingEnergy(allow_energy_use=value)

    def test_defaults_are_off_and_never_use_a_bottle(self):
        energy = TrainingEnergy()
        self.assertFalse(energy.allow_energy_use)
        self.assertEqual(energy.stabilizer_max, 0)
        self.assertEqual(energy.total_budget, 480)
        step = energy.next_step(20, 3, entered=True)
        self.assertEqual(step.action, STOP)
        self.assertEqual(step.reason, "authorization_required")
        self.assertIsNone(energy.pending_use)
        self.assertEqual(energy.stabilizers_used, 0)

    def test_limit_without_authorization_does_nothing(self):
        energy = TrainingEnergy(allow_energy_use=False, stabilizer_max=10)
        step = energy.next_step(20, 3, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "authorization_required"))
        self.assertIsNone(energy.pending_use)
        self.assertEqual(energy.budget.confirmed_points, 0)

    def test_authorized_but_zero_limit_is_disabled(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=0)
        step = energy.next_step(20, 3, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "stabilizers_disabled"))

    def test_never_uses_before_entry(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        step = energy.next_step(20, 3, entered=False)
        self.assertEqual((step.action, step.reason), (STOP, "not_entered"))
        self.assertIsNone(energy.pending_use)
        step = energy.next_step(20, 3)
        self.assertEqual((step.action, step.reason), (STOP, "not_entered"))

    def test_queue_never_uses_stabilizers(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5, queue=True)
        step = energy.next_step(20, 3, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "queue_never_uses_stabilizers"))
        self.assertIsNone(energy.pending_use)
        self.assertEqual(energy.stabilizers_used, 0)

    def test_affordable_battle_never_consumes_a_bottle(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        step = energy.next_step(60, 3, entered=True)
        self.assertEqual(step.action, BATTLE)
        self.assertEqual(step.charge, TrainingCharge(60, 1, True))
        self.assertIsNone(energy.pending_use)

    def test_insufficient_stamina_uses_one_bottle_of_exactly_plus_60(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        step = energy.next_step(20, 3, entered=True)
        self.assertEqual(step.action, USE_STABILIZER)
        use = step.use
        self.assertEqual((use.bottles_before, use.expected_bottles_after), (3, 2))
        self.assertEqual((use.energy_before, use.expected_energy), (20, 80))
        self.assertEqual((use.min_energy_after, use.max_energy_after), (80, 81))
        self.assertEqual(energy.pending_use, use)
        self.assertEqual(energy.stabilizers_used, 0)
        self.assertEqual(energy.budget.confirmed_points, 0)

    def test_only_one_bottle_is_planned_for_one_battle(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        self.assertEqual(energy.next_step(25, 4, entered=True).action, USE_STABILIZER)
        self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(3, 85)))
        step = energy.next_step(85, 3, entered=True)
        self.assertEqual(step.action, BATTLE)
        self.assertEqual(step.charge, TrainingCharge(60, 1, True))
        self.assertEqual(energy.stabilizers_used, 1)
        self.assertIsNone(energy.pending_use)

    def test_receipt_accepts_plus_60_and_natural_plus_one(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        energy.next_step(20, 3, entered=True)
        self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(2, 80)))
        self.assertEqual(energy.stabilizers_used, 1)
        self.assertIsNone(energy.pending_use)
        energy.next_step(15, 2, entered=True)
        self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(1, 76)))
        self.assertEqual(energy.stabilizers_used, 2)

    def test_ambiguous_receipt_stays_pending_and_is_never_retried(self):
        for wrong in (StabilizerReceipt(3, 80),   # bottle count unchanged
                      StabilizerReceipt(1, 80),   # two bottles consumed
                      StabilizerReceipt(2, 79),   # less than +60
                      StabilizerReceipt(2, 82)):  # more than +60 with +1 recovery
            with self.subTest(wrong=wrong):
                energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
                plan = energy.next_step(20, 3, entered=True).use
                with self.assertRaises(TrainingEnergyError):
                    energy.confirm_stabilizer(wrong)
                self.assertEqual(energy.pending_use, plan)
                self.assertEqual(energy.stabilizers_used, 0)
                # Even a later high balance never turns the pending use into
                # another bottle or a battle.
                again = energy.next_step(240, 99, entered=True)
                self.assertEqual(again.action, PENDING)
                self.assertEqual(again.use, plan)
                # A later exact receipt may still settle the same pending use;
                # it books once and never schedules a retry or a second bottle.
                with self.assertRaises(TrainingEnergyError):
                    energy.confirm_stabilizer(StabilizerReceipt(3, 240))
                self.assertEqual(energy.pending_use, plan)
                self.assertEqual(energy.stabilizers_used, 0)
                self.assertEqual(energy.budget.confirmed_points, 0)
                self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(2, 80)))
                self.assertEqual(energy.stabilizers_used, 1)
                self.assertIsNone(energy.pending_use)

    def test_confirmation_without_pending_use_is_rejected(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        with self.assertRaises(TrainingEnergyError):
            energy.confirm_stabilizer(StabilizerReceipt(2, 80))

    def test_pending_battle_charge_is_not_replanned(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        charge = energy.next_step(60, 3, entered=True).charge
        step = energy.next_step(240, 3, entered=True)
        self.assertEqual(step.action, PENDING)
        self.assertEqual(step.charge, charge)
        self.assertIsNone(step.use)

    def test_stabilizer_limit_is_respected(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=1)
        first = energy.next_step(20, 3, entered=True)
        self.assertEqual(first.action, USE_STABILIZER)
        self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(2, 80)))
        battle = energy.next_step(80, 2, entered=True)
        self.assertEqual(battle.action, BATTLE)
        energy.budget.settle(receipt(60, 1, True))
        # Actual balance after battle (plus recovery) is too low again, but the
        # limit of one bottle was already used.
        step = energy.next_step(21, 2, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "stabilizer_limit_reached"))
        self.assertIsNone(energy.pending_use)

    def test_no_bottle_available(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5)
        step = energy.next_step(20, 0, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "no_stabilizer_available"))

    def test_does_not_waste_a_bottle_when_the_budget_cannot_pay(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5, total_budget=20)
        step = energy.next_step(10, 5, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "budget_exhausted"))
        self.assertEqual(energy.stabilizers_used, 0)

    def test_bottle_that_does_not_unlock_a_battle_is_not_used(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5,
                                multiplier="2x", reserve=100)
        # 15 + 60 = 75, spendable after reserve is 75 < 120 for explicit 2x.
        step = energy.next_step(50, 5, entered=True)
        self.assertEqual((step.action, step.reason),
                         (STOP, "bottle_does_not_unlock_a_battle"))
        self.assertIsNone(energy.pending_use)

    def test_energy_is_capped_at_240_without_assuming_recovery_past_it(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=5,
                                multiplier="auto", reserve=175)
        # At 200 with reserve 175 only 25 is spendable; one bottle reaches the
        # 240 cap, where 65 spendable pays the doubled 60 bill.
        step = energy.next_step(200, 3, entered=True)
        self.assertEqual(step.action, USE_STABILIZER)
        self.assertEqual(step.use.expected_energy, 240)
        self.assertEqual(step.use.max_energy_after, 240)
        self.assertEqual(energy.next_step(200, 3, entered=True).action, PENDING)
        self.assertTrue(energy.confirm_stabilizer(StabilizerReceipt(2, 240)))
        battle = energy.next_step(240, 2, entered=True)
        self.assertEqual(battle.action, BATTLE)
        self.assertEqual(battle.charge.points, 60)

    def test_budget_120_runs_two_battles_with_exactly_two_bottles(self):
        energy = TrainingEnergy(allow_energy_use=True, stabilizer_max=10,
                                multiplier="1x", unit=60, total_budget=120)
        for expected_bottles, available in ((1, 0), (2, 2)):
            step = energy.next_step(available, 5 - expected_bottles + 1, entered=True)
            self.assertEqual(step.action, USE_STABILIZER)
            self.assertTrue(energy.confirm_stabilizer(
                StabilizerReceipt(5 - expected_bottles, available + 60)))
            battle = energy.next_step(available + 60, 5 - expected_bottles, entered=True)
            self.assertEqual(battle.action, BATTLE)
            self.assertEqual(battle.charge, TrainingCharge(60, 1, False))
            energy.budget.settle(receipt(60, 1, False))
        self.assertEqual((energy.budget.confirmed_runs, energy.budget.confirmed_points),
                         (2, 120))
        self.assertEqual(energy.stabilizers_used, 2)
        step = energy.next_step(3, 3, entered=True)
        self.assertEqual((step.action, step.reason), (STOP, "budget_exhausted"))
        self.assertEqual(energy.stabilizers_used, 2)


class TestTrainingEnergyConfig(unittest.TestCase):
    def test_standalone_task_defaults_are_safe(self):
        task = AutoTrainingTask(Mock(), None)
        config = task.default_config
        self.assertEqual(config[training_options.TRAINING_TOTAL_STAMINA_BUDGET], 480)
        self.assertIs(config[training_options.TRAINING_ALLOW_ENERGY_USE], False)
        self.assertEqual(config[training_options.TRAINING_STABILIZER_MAX], 0)
        for key in training_options.TRAINING_ENERGY_DEFAULTS:
            self.assertIn(key, task.config_description)
            self.assertTrue(task.config_description[key])

    def test_daily_runner_does_not_expose_read_only_budget_controls(self):
        task = AutoDailyTask(Mock(), None)
        for key in training_options.TRAINING_ENERGY_DEFAULTS:
            self.assertNotIn(key, task.default_config)

    def test_budget_validation_boundaries(self):
        task = AutoTrainingTask(Mock(), None)
        key = training_options.TRAINING_TOTAL_STAMINA_BUDGET
        for value in (0, 1, 240, 480):
            self.assertIsNone(task.validate_config(key, value), value)
        for value in (-1, 481, True, False, 480.0, "480", None):
            self.assertIsNotNone(task.validate_config(key, value), value)

    def test_authorization_and_stabilizer_limit_validation(self):
        task = AutoTrainingTask(Mock(), None)
        allow = training_options.TRAINING_ALLOW_ENERGY_USE
        self.assertIsNone(task.validate_config(allow, False))
        self.assertIsNone(task.validate_config(allow, True))
        for value in (0, 1, "false", "true", None):
            self.assertIsNotNone(task.validate_config(allow, value), value)
        limit = training_options.TRAINING_STABILIZER_MAX
        for value in (0, 1, 5, 10):
            self.assertIsNone(task.validate_config(limit, value), value)
        for value in (-1, 11, True, False, 1.0, "5", None):
            self.assertIsNotNone(task.validate_config(limit, value), value)

    def test_energy_kwargs_defaults_and_missing_keys(self):
        self.assertEqual(training_options.energy_kwargs({}), {
            "total_budget": 480, "allow_energy_use": False, "stabilizer_max": 0,
        })
        self.assertEqual(training_options.energy_kwargs({
            training_options.TRAINING_TOTAL_STAMINA_BUDGET: 0,
            training_options.TRAINING_ALLOW_ENERGY_USE: True,
            training_options.TRAINING_STABILIZER_MAX: 10,
        }), {"total_budget": 0, "allow_energy_use": True, "stabilizer_max": 10})
        with self.assertRaises(ValueError):
            training_options.energy_kwargs({
                training_options.TRAINING_TOTAL_STAMINA_BUDGET: 481})
        with self.assertRaises(ValueError):
            training_options.energy_kwargs({
                training_options.TRAINING_STABILIZER_MAX: 11})


if __name__ == "__main__":
    unittest.main()
