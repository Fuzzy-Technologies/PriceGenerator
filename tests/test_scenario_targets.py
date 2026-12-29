"""Validate cumulative targets against exact prices and the existing scripted model."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import math
import sys

import pytest

from pricegenerator.extended_models import Scripted, ScriptedConfig
from pricegenerator.scenarios import CompileScenario, PhaseSpec, RegularClockSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.targets import CompileTargets, TargetRows


def _Plan(lengths, targets=(.08, -.06, 0), **settings):
    """Build an explicit target chain independent of shorthand or the CLI."""

    phases = tuple(PhaseSpec(n, target_fraction=r) for n, r in zip(lengths, targets, strict=True))

    return CompileScenario(ScenarioSpec(phases, **settings))


@pytest.mark.parametrize("lengths", [(50, 100, 150), (1, 1, 1), (37, 21, 19)])
def test_CumulativeTargetsWithoutEndpointRepair(lengths):
    """Compare every bar against scripted_v1 and a separate geometric oracle."""

    plan = _Plan(lengths, seed=0)
    steps = CompileTargets(plan)
    assert [s.index for s in steps] == [0, lengths[0], sum(lengths[:2])], "Drifts changed after a phase started"
    assert all(s.log_jump == 0 and s.volume is None for s in steps), "A target introduced a gap or volume override"
    expected = Scripted(ScriptedConfig(count=sum(lengths), steps=steps))
    rows = list(TargetRows(plan))
    assert rows == list(expected.iloc[:, 1:].itertuples(index=False, name=None)), "A scripted candle was repaired"
    assert len(rows) == plan.horizon, "The target engine emitted the wrong number of candles"
    price = Decimal(100)
    previous = 100.0

    for phase, ratio, close in zip(plan.phases, ("1.08", "0.94", "1"), (108, 101.52, 101.52), strict=True):
        length = phase.end_bar - phase.start_bar

        for position, row in enumerate(rows[phase.start_bar:phase.end_bar], start=1):
            opening, high, low, closing, volume = row
            oracle = price * Decimal(ratio) ** (Decimal(position) / length)
            assert opening == previous, "A phase boundary broke the previous close"
            assert 0 < low <= min(opening, closing) <= max(opening, closing) <= high, "Invalid OHLC geometry"
            assert volume == 1000, "Unexpected volume state change"
            assert math.isclose(closing, float(oracle), rel_tol=1e-10), "Drift differs from geometric growth"
            previous = closing

        assert math.isclose(previous, close, rel_tol=1e-10), "Unexpected cumulative target close"
        price *= Decimal(ratio)


def test_ScheduledCloseAndTargetSeedDoNotChangeRows():
    """Skip a calendar gap without dropping a bar or introducing random variation."""

    first = SessionWindow(datetime(2025, 3, 5, 9, tzinfo=timezone.utc), datetime(2025, 3, 5, 10, tzinfo=timezone.utc))
    next_day = SessionWindow(first.start.replace(day=6), first.end.replace(day=6, hour=11))
    plan = _Plan((1, 1, 1))
    scheduled = CompileScenario(replace(plan.configuration, seed=42, clock=SessionClockSpec((first, next_day))))
    assert list(TargetRows(scheduled)) == list(TargetRows(plan)), "Closure or seed introduced a price shock"


@pytest.mark.parametrize(("initial", "target", "length"), [
    (100, -1, 1), (100, -2, 1), (sys.float_info.max, 1, 1),
    (sys.float_info.max, 0, 1), (math.ulp(0.0), -.8, 1), (100, .001, 2_000_000_000),
])
def test_ImpossibleTargetsFailLoudly(initial, target, length):
    """Reject invalid returns, nonpositive prices, extreme wicks and lost drift."""

    with pytest.raises(ValueError, match="target|unrepresentable"):
        next(TargetRows(_Plan((length,), (target,), initial_price=initial, clock=RegularClockSpec(timeframe_seconds=1))))


def test_DriftIsNotATarget():
    """Never force a stochastic phase through the deterministic model."""

    plan = CompileScenario(ScenarioSpec((PhaseSpec(1, drift_log_return_per_bar=.08),)))

    with pytest.raises(ValueError, match="scripted_v1"):
        CompileTargets(plan)
