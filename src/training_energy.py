"""Pure stamina-budget and optional energy-item policy for one training run.

The policy decides one step at a time from the real current stamina.  It is
intentionally free of UI, OCR, timing and input code: a caller feeds it the
observed stamina and bottle count, performs the returned action, and confirms
stamina-item use with the observed receipt.  Nothing here buys stamina,
retries an ambiguous use or spends more than the configured budget.
"""
from copy import copy
from dataclasses import dataclass

from src.training_budget import TrainingBudget, TrainingBudgetError, TrainingCharge


STABILIZER_ENERGY = 60
STABILIZER_ENERGY_MAX = 240

# Step actions returned by ``TrainingEnergy.next_step``.
BATTLE = "battle"
USE_STABILIZER = "use_stabilizer"
PENDING = "pending"
STOP = "stop"


class TrainingEnergyError(RuntimeError):
    pass


@dataclass(frozen=True)
class StabilizerUse:
    """One planned bottle use.  It stays pending until a matching receipt."""

    bottles_before: int
    energy_before: int
    expected_bottles_after: int
    expected_energy: int
    min_energy_after: int
    max_energy_after: int


@dataclass(frozen=True)
class StabilizerReceipt:
    bottles_after: int
    energy_after: int


@dataclass(frozen=True)
class EnergyStep:
    action: str
    charge: TrainingCharge | None = None
    use: StabilizerUse | None = None
    reason: str = ""


class TrainingEnergy:
    """Plan battles and, when explicitly allowed, minimum stabilizer use.

    ``queue=True`` disables stabilizers entirely: queue entries share the
    budget but never consume energy items.  A use is planned only after the
    caller reports that the training entry has been reached (``entered``).
    """

    def __init__(self, mode="until_empty", limit_runs=3, multiplier="auto", unit=30,
                 reserve=0, total_budget=480, allow_energy_use=False, stabilizer_max=0,
                 queue=False):
        if not isinstance(allow_energy_use, bool):
            raise ValueError("Energy use authorization must be true or false")
        if not isinstance(queue, bool):
            raise ValueError("Queue flag must be true or false")
        if (isinstance(stabilizer_max, bool) or not isinstance(stabilizer_max, int)
                or not 0 <= stabilizer_max <= 10):
            raise ValueError("Training stabilizer limit must be an integer from 0 to 10")
        self.total_budget = total_budget
        self.allow_energy_use = allow_energy_use
        self.stabilizer_max = stabilizer_max
        self.queue = queue
        self.budget = TrainingBudget(
            mode=mode, limit_runs=limit_runs, multiplier=multiplier, unit=unit,
            reserve=reserve, total_budget=total_budget,
        )
        self.stabilizers_used = 0
        self.pending_use = None

    def next_step(self, available, bottle_count, entered=False):
        """Return the one next action from the actual current state."""
        if isinstance(available, bool) or not isinstance(available, int) or not 0 <= available <= 240:
            raise TrainingEnergyError("Invalid stamina reading")
        if (isinstance(bottle_count, bool) or not isinstance(bottle_count, int)
                or bottle_count < 0):
            raise TrainingEnergyError("Invalid stamina-item count")
        if self.pending_use is not None:
            # The outcome of the planned bottle is still unverified.  Never
            # replan it into another use or a battle.
            return EnergyStep(PENDING, use=self.pending_use, reason="awaiting_receipt")
        if self.budget.pending is not None:
            # The battle bill is unverified.  It must be settled or kept as a
            # failed pending charge; never plan another purchase on top of it.
            return EnergyStep(PENDING, charge=self.budget.pending, reason="awaiting_receipt")
        try:
            charge = self.budget.next_charge(available)
        except TrainingBudgetError as error:
            return EnergyStep(STOP, reason=str(error))
        if charge is not None:
            return EnergyStep(BATTLE, charge=charge, reason="battle_affordable")

        reason = None
        if self._budget_exhausted():
            reason = "budget_exhausted"
        elif self.budget.mode == "fixed" and self.budget.confirmed_runs >= self.budget.limit_runs:
            reason = "target_reached"
        elif not self.allow_energy_use:
            reason = "authorization_required"
        elif self.queue:
            reason = "queue_never_uses_stabilizers"
        elif self.stabilizer_max <= 0:
            reason = "stabilizers_disabled"
        elif not entered:
            reason = "not_entered"
        elif self.stabilizers_used >= self.stabilizer_max:
            reason = "stabilizer_limit_reached"
        elif bottle_count <= 0:
            reason = "no_stabilizer_available"
        elif available >= STABILIZER_ENERGY_MAX:
            reason = "stamina_full"

        projected = None
        if reason is None:
            energy_after = min(STABILIZER_ENERGY_MAX, available + STABILIZER_ENERGY)
            # A bottle is worth using only when it turns the current state into
            # an affordable planned battle under the same budget and reserve.
            shadow = copy(self.budget)
            projected = shadow.preview(energy_after)
            if projected is None:
                reason = "bottle_does_not_unlock_a_battle"

        if reason is not None:
            return EnergyStep(STOP, reason=reason)
        plan = StabilizerUse(
            bottles_before=bottle_count,
            energy_before=available,
            expected_bottles_after=bottle_count - 1,
            expected_energy=energy_after,
            # Natural recovery may add one more point while the receipt is
            # being read; nothing larger is accepted.
            min_energy_after=energy_after,
            max_energy_after=min(STABILIZER_ENERGY_MAX, energy_after + 1),
        )
        self.pending_use = plan
        return EnergyStep(USE_STABILIZER, use=plan, reason="one_bottle_unlocks_battle")

    def _budget_exhausted(self):
        """Whether the remaining run budget cannot pay the cheapest next bill."""
        if self.budget.total_budget == 0:
            return self.budget.confirmed_runs >= 1
        minimum = self.budget.unit * (2 if self.budget.multiplier == "2x" else 1)
        return self.budget.total_budget - self.budget.confirmed_points < minimum

    def confirm_stabilizer(self, receipt):
        """Verify a use.  A mismatch keeps the plan pending forever (no retry)."""
        plan = self.pending_use
        if plan is None:
            raise TrainingEnergyError("No stamina-item use is awaiting verification")
        if not isinstance(receipt, StabilizerReceipt):
            raise TrainingEnergyError("Invalid stamina-item receipt")
        if (receipt.bottles_after != plan.expected_bottles_after
                or not plan.min_energy_after <= receipt.energy_after <= plan.max_energy_after):
            raise TrainingEnergyError(
                "Stamina-item receipt does not match the planned use; outcome pending")
        self.stabilizers_used += 1
        self.pending_use = None
        return True
