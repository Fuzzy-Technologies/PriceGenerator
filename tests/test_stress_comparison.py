"""Verify paired paths independently of clock, chunk boundaries and shock branching."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import chain

import numpy as np
import pytest

from pricegenerator.models import GenerateWavesBatches
from pricegenerator.rng import WavesRNG
from pricegenerator.scenarios import CompileScenario, EventSpec, PhaseSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.stress import CompareStress


def _Plan(*events, shift=0):
    """Place a session boundary and a drift change on the same ordinal."""

    opening = datetime(2026, 1, 16, 10, tzinfo=timezone.utc)
    restart = opening + timedelta(days=3, hours=shift)
    clock = SessionClockSpec((SessionWindow(opening, opening + timedelta(minutes=37)),
                              SessionWindow(restart, restart + timedelta(minutes=40))), timeframe_seconds=60)
    phases = tuple(PhaseSpec(count, drift_log_return_per_bar=drift) for count, drift in
                   ((37, .001), (21, -.001), (19, 0)))

    return CompileScenario(ScenarioSpec(phases, events=events, clock=clock, instrument_id="ABC", seed=0))


def test_NeutralInterventionsAndShiftedSessionKeepEveryInnovation():
    """Compare every OHLCV byte and the independent full draw matrix."""

    left = _Plan()
    right = _Plan(EventSpec("opening_gap", 37, 0), EventSpec("volume_multiplier", 0, 1, bars=77),
                  EventSpec("volatility_multiplier", 58, 1, bars=19), shift=2)
    result = CompareStress(left, right, baseline_chunk_size=1, stressed_chunk_size=37)
    assert result.clock_changed and result.first_changed_bar is None
    assert result.drawdown_difference == 0
    raw = WavesRNG(0, "ABC").DrawBatch(77)
    assert result.innovation_sha256 == sha256(raw.astype("<f8").tobytes()).hexdigest()
    a, b = (np.array(list(chain.from_iterable(GenerateWavesBatches(plan)))) for plan in (left, right))
    assert a.tobytes() == b.tobytes()


def test_ShockChangesOnlyItsBranchAndDrawdownMatchesIndependentOracle():
    """Force an opening loss then freeze body volatility over the second phase."""

    neutral = EventSpec("volume_multiplier", 2, 1)
    left = _Plan(neutral)
    right = _Plan(neutral, EventSpec("opening_gap", 37, -.35), EventSpec("volatility_multiplier", 37, 0, bars=21))
    result = CompareStress(left, right, baseline_chunk_size=21, stressed_chunk_size=19)
    assert CompareStress(left, right, baseline_chunk_size=77, stressed_chunk_size=1) == result
    assert result.first_changed_bar == 37
    assert [(event.start_bar, event.EndBar()) for event in result.events] == [(37, 38), (37, 58)]
    assert result.drawdown_difference > .2
    assert not result.clock_changed

    for plan, expected in ((left, result.baseline_drawdown), (right, result.stressed_drawdown)):
        close = np.array([plan.initial_price, *(row[3] for row in chain.from_iterable(GenerateWavesBatches(plan)))])
        assert expected == pytest.approx((1 - close / np.maximum.accumulate(close)).max())


def test_RejectUnpairedInputsAndLostEvents():
    """An independent sample cannot isolate a shock."""

    left = _Plan()

    for change in (dict(seed=1), dict(instrument_id="XYZ"), dict(initial_price=79)):
        with pytest.raises(ValueError, match="agree"):
            CompareStress(left, CompileScenario(replace(left.configuration, **change)))

    with pytest.raises(ValueError, match="preserve"):
        CompareStress(_Plan(EventSpec("opening_gap", 37, .02)), left)

    with pytest.raises(ValueError, match="waves_v1"):
        CompareStress(left, left.configuration)


@pytest.mark.parametrize("damage", ["trace", "prefix"])
def test_RevealDrawDriftEvenIfTheShockMasksIt(monkeypatch, damage):
    """Corrupt one trace after divergence or a price before the shock."""

    from pricegenerator.scenarios import stress

    def Damaged(plan, *, batch_size, innovation_trace):
        """Intercept the observed draws without changing the model."""

        for rows in GenerateWavesBatches(plan, batch_size=batch_size, innovation_trace=innovation_trace):
            if plan.events:
                if damage == "prefix":
                    rows[0] = (*rows[0][:4], 0.)

                else:
                    innovation_trace(b"extra")

            yield rows

    monkeypatch.setattr(stress, "GenerateWavesBatches", Damaged)

    with pytest.raises(RuntimeError, match="diverged"):
        CompareStress(_Plan(), _Plan(EventSpec("opening_gap", 37, -.2)))


def test_RejectEqualTruncationOfBothPaths(monkeypatch):
    """Equal digests and a matching prefix cannot certify two short runs."""

    from pricegenerator.scenarios import stress

    def Truncated(*args, **kwargs):
        """Stop after one complete batch on each side."""

        yield next(GenerateWavesBatches(*args, **kwargs))

    monkeypatch.setattr(stress, "GenerateWavesBatches", Truncated)

    with pytest.raises(RuntimeError, match="yielded 1 of 77"):
        CompareStress(_Plan(), _Plan(), baseline_chunk_size=1, stressed_chunk_size=1)
