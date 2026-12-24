"""Pure stamina-budget policy for focused Auto Training claims."""
from dataclasses import dataclass


class TrainingBudgetError(RuntimeError):
    pass


@dataclass(frozen=True)
class TrainingCharge:
    points: int
    runs: int
    doubled: bool = False


class TrainingBudget:
    """Plan one bill at a time; counters advance only after a matching receipt."""

    MODES = ("until_empty", "fixed")
    MULTIPLIERS = ("auto", "1x", "2x")

    def __init__(self, mode="until_empty", limit_runs=3, multiplier="auto", unit=30,
                 reserve=0, total_budget=480):
        if mode not in self.MODES or multiplier not in self.MULTIPLIERS:
            raise ValueError("Unknown training mode or multiplier")
        if isinstance(limit_runs, bool) or not isinstance(limit_runs, int) or not 1 <= limit_runs <= 99:
            raise ValueError("Training runs must be an integer from 1 to 99")
        if unit not in (30, 60):
            raise ValueError("Unsupported training unit stamina")
        if (isinstance(reserve, bool) or not isinstance(reserve, int)
                or not 0 <= reserve <= 240):
            raise ValueError("Training stamina reserve must be an integer from 0 to 240")
        if (isinstance(total_budget, bool) or not isinstance(total_budget, int)
                or not 0 <= total_budget <= 480):
            raise ValueError("Training stamina budget must be an integer from 0 to 480")
        self.mode = mode
        self.limit_runs = limit_runs
        self.multiplier = multiplier
        self.unit = unit
        self.reserve = reserve
        # Stamina this run may spend in total.  A confirmed receipt is the only
        # thing that reduces the remaining budget; natural recovery neither
        # refills it nor ends the run.  Zero is the one-battle policy.
        self.total_budget = total_budget
        self.confirmed_runs = 0
        self.confirmed_points = 0
        self.pending = None

    def next_charge(self, available):
        """Return the next intended charge, or None when the stop condition is met."""
        if self.pending is not None:
            raise TrainingBudgetError("A previous training charge is awaiting receipt verification")
        charge = self._plan(available)
        if charge is not None:
            self.pending = charge                 # in-memory until a matching receipt arrives
        return charge

    def observe_unit(self, unit):
        """Adopt the first verified bill's price for the legacy/current-selection mode."""
        if unit not in (30, 60):
            raise TrainingBudgetError("Unsupported training unit stamina")
        if unit == self.unit:
            return
        if self.confirmed_runs or self.confirmed_points or self.pending is not None:
            raise TrainingBudgetError("The training bill unit changed after a charge was planned")
        self.unit = unit

    def _plan(self, available):
        if isinstance(available, bool) or not isinstance(available, int) or not 0 <= available <= 240:
            raise TrainingBudgetError("Invalid stamina reading")
        if available <= self.reserve:
            # The reserve is never spendable, and a balance equal to it is
            # already too low to enter another battle.
            return None
        spendable = available - self.reserve
        if self.total_budget == 0:
            if self.confirmed_runs >= 1:
                return None
            budget_left = None                    # one battle, then stop
        else:
            budget_left = self.total_budget - self.confirmed_points
        remaining = None if self.mode == "until_empty" else self.limit_runs - self.confirmed_runs
        if remaining is not None and remaining <= 0:
            return None
        double_cost = self.unit * 2
        if self.multiplier == "auto":
            # A doubled claim is still one battle and one completed run.  Use
            # it whenever the current balance can pay the doubled bill; an
            # unaffordable doubled bill falls back to a single one.
            doubled = (spendable >= double_cost
                       and (budget_left is None or budget_left >= double_cost))
            points = double_cost if doubled else self.unit
        elif self.multiplier == "2x":
            # Explicit 2x never falls back to a single bill.
            doubled = True
            points = double_cost
        else:
            doubled = False
            points = self.unit
        if spendable < points:
            return None
        if budget_left is not None and budget_left < points:
            return None
        return TrainingCharge(points, 1, doubled)

    def preview(self, available):
        """Return the charge the next battle would use, without reserving it."""
        if self.pending is not None:
            raise TrainingBudgetError("A previous training charge is awaiting receipt verification")
        return self._plan(available)

    def can_afford_next(self, available):
        """Whether another bill is allowed and payable at this balance."""
        if self.pending is not None:
            raise TrainingBudgetError("A previous training charge is awaiting receipt verification")
        return self._plan(available) is not None

    def settle(self, receipt):
        """Accept only the exact planned stamina cost and number of runs."""
        if self.pending is None:
            raise TrainingBudgetError("No training charge is awaiting verification")
        if ((receipt.points, receipt.runs, receipt.doubled)
                != (self.pending.points, self.pending.runs, self.pending.doubled)):
            raise TrainingBudgetError("Training receipt does not match the planned charge")
        self.confirmed_runs += receipt.runs
        self.confirmed_points += receipt.points
        self.pending = None

    def abandon_unconfirmed(self):
        """Keep the pending plan failed; a caller must not book or retry it."""
        self.pending = None

    def finished(self, available_after):
        if self.mode == "fixed":
            # A fixed target that the budget cannot finish is a shortfall
            # (partial), never a completed target.
            return self.confirmed_runs >= self.limit_runs
        if self.total_budget == 0:
            if self.confirmed_runs >= 1:
                return True
        else:
            # No remaining bill (single, or doubled for explicit 2x) fits the
            # spend cap any more.  A smaller leftover is not a failed run.
            if self.total_budget - self.confirmed_points < self.unit * (
                    2 if self.multiplier == "2x" else 1):
                return True
        # Explicit 2x never falls back to a single bill.  In Auto mode the
        # minimum bill is one run, so a leftover 30 still gets claimed.
        minimum = self.unit * (2 if self.multiplier == "2x" else 1)
        return available_after - self.reserve < minimum
