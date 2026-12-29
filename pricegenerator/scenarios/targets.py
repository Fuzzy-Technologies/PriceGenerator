"""Translate deterministic phase returns into the unchanged scripted_v1 model."""

from collections.abc import Iterator
import math

from pricegenerator.extended_models import ScriptedConfig, ScriptStep, _ScriptedRows
from pricegenerator.scenarios.plan import ScenarioPlan
from pricegenerator.scenarios.spec import RegularClockSpec


TARGET_REL_TOL = 1e-10


def CompileTargets(plan: ScenarioPlan) -> tuple[ScriptStep, ...]:
    """Set one persistent log drift at each phase start, with no price jumps."""

    if not isinstance(plan, ScenarioPlan) or plan.model != "scripted_v1":
        raise ValueError("deterministic targets require a scripted_v1 scenario plan")

    steps = []
    expected = plan.initial_price

    for number, phase in enumerate(plan.phases, start=1):
        bars = phase.end_bar - phase.start_bar
        growth = math.log1p(phase.target_fraction)
        drift = growth / bars
        expected *= 1 + phase.target_fraction

        if not math.isfinite(expected) or expected <= 0:
            raise ValueError(f"phase {number} requires an unrepresentable price")

        # A tiny drift rounded to a unit multiplier cannot move a long path.
        if abs(bars * math.log(math.exp(drift)) - growth) > TARGET_REL_TOL:
            raise ValueError(f"phase {number} target exceeds scripted_v1 precision at this length")

        steps.append(ScriptStep(index=phase.start_bar, drift=drift))

    return tuple(steps)


def TargetRows(plan: ScenarioPlan) -> Iterator[tuple[float, ...]]:
    """Yield price and volume rows and check each cumulative endpoint in place.

    The caller attaches the actual regular or trading calendar. ScriptedConfig
    uses its regular timeline only to check bounds, never to insert closed bars.
    The price oracle checks a relative tolerance of 1e-10 with no absolute
    floor, including when a phase contains only one bar.
    """

    steps = CompileTargets(plan)
    start = plan.clock.start if isinstance(plan.clock, RegularClockSpec) else plan.clock.windows[0].start
    settings = ScriptedConfig(count=plan.horizon, initial_price=plan.initial_price, start=start,
                              timeframe_seconds=plan.clock.timeframe_seconds, steps=steps)
    rows = _ScriptedRows(settings)
    expected = plan.initial_price

    for number, phase in enumerate(plan.phases, start=1):
        expected *= 1 + phase.target_fraction

        for bar in range(phase.start_bar, phase.end_bar):
            row = next(rows)

            if row[2] <= 0 or not math.isfinite(row[1]):
                raise ValueError(f"phase {number} requires an unrepresentable price or wick")

            if bar + 1 == phase.end_bar and not math.isclose(row[3], expected, rel_tol=TARGET_REL_TOL):
                raise ValueError(f"phase {number} missed its target at scripted_v1 precision")

            yield row
