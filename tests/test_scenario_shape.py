"""Verify bounded shape fitting, independent target oracles and safe edits."""

from itertools import combinations, pairwise
import math

import numpy as np
import pandas as pd
import pytest

from pricegenerator.extended_models import Scripted, ScriptedConfig, ScriptStep
from pricegenerator.scenarios.shape import CompareTurns, DetectPhases, RefitPhases, ShapeOptions


def _Turns(lengths, growth, initial=100.0):
    """Compound each supplied target continuously over its declared phase."""

    opening = initial
    closes = []

    for length, target in zip(lengths, growth, strict=True):
        closes.extend(opening * math.exp(math.log1p(target) * step / length) for step in range(1, length + 1))
        opening = closes[-1]

    return pd.DataFrame({"open": [initial, *closes[:-1]], "close": closes})


def test_KnownTurnsRecoverExactRangesAndBeatEqualWindows():
    """Recover uneven rise, drop and sideways boundaries independent of chart rendering."""

    lengths, targets = (37, 91, 23), (.08, -.06, 0)
    frame = _Turns(lengths, targets, initial=130)
    original = frame.copy(deep=True)
    fit = DetectPhases(frame)

    assert fit.initial_price == 130 and fit.boundaries == (0, 37, 128, 151)
    assert fit.candidate_stride == 1
    assert [phase.direction for phase in fit.phases] == ["up", "down", "sideways"]
    assert [phase.target_fraction for phase in fit.phases] == pytest.approx(targets, abs=1e-14)
    assert fit.equal_window_boundaries == (0, 50, 100, 151)
    assert fit.log_price_rmse < 1e-14 and fit.equal_window_log_price_rmse > .005

    turns = CompareTurns(fit.boundaries[1:-1], (37, 128))
    assert turns.absolute_errors == (0, 0) and turns.missed_turns == turns.extra_splits == 0
    equal_turns = CompareTurns(fit.equal_window_boundaries[1:-1], (37, 128), tolerance_bars=5)
    assert equal_turns.missed_turns == equal_turns.extra_splits == 2

    specs = fit.ToPhaseSpecs()
    steps = tuple(ScriptStep(phase.start_bar, drift=math.log1p(spec.target_fraction) / spec.bars)
                  for phase, spec in zip(fit.phases, specs, strict=True))
    replay = Scripted(ScriptedConfig(count=len(frame), initial_price=fit.initial_price, steps=steps))
    np.testing.assert_allclose(replay["close"], frame["close"], rtol=1e-10)
    pd.testing.assert_frame_equal(frame, original)


def test_PenalizedGridMatchesAnIndependentExhaustiveObjective():
    """Verify the optimizer's selected cuts, penalty and smaller phase-count tie rule."""

    closes = [100, 103, 105, 107, 105, 100, 96, 93, 91, 93, 94, 92, 99, 102]
    frame = pd.DataFrame({"open": [100, *closes[:-1]], "close": closes})
    options = ShapeOptions(minimum_bars=3, granularity=.006)
    logs = [math.log(price / 100) for price in (100, *closes)]
    fits = []

    for count in range(len(closes) // options.minimum_bars):
        for turns in combinations(range(1, len(closes)), count):
            boundaries = (0, *turns, len(closes))

            if min(right - left for left, right in pairwise(boundaries)) < options.minimum_bars:
                continue

            residual = 0.0

            for left, right in pairwise(boundaries):
                for index in range(left + 1, right + 1):
                    interpolated = logs[left] + (logs[right] - logs[left]) * (index - left) / (right - left)
                    residual += (logs[index] - interpolated) ** 2

            fits.append((residual + len(turns) * options.minimum_bars * options.granularity ** 2, boundaries))

    best_score, boundaries = min(fits)
    actual = DetectPhases(frame, options=options)
    cost = len(closes) * actual.log_price_rmse ** 2 + (len(actual.phases) - 1) * options.minimum_bars * options.granularity ** 2

    assert actual.boundaries == boundaries and cost == pytest.approx(best_score, rel=1e-12)

    flat = _Turns((30,), (0,))
    tied = DetectPhases(flat, options=ShapeOptions(minimum_bars=3, granularity=0))

    assert tied.boundaries == (0, 30) and tied.log_price_rmse == 0 and tied.phases[0].direction == "sideways"


def test_CompatibleEditsRefitRelativeTargetsWithoutRewritingTheDraft():
    """Recompute user-selected endpoints without snapping or changing the original fit."""

    frame = _Turns((37, 91, 23), (.08, -.06, 0))
    detected = DetectPhases(frame)
    edited = RefitPhases(frame, (0, 45, 114, 151))

    assert edited.boundaries == (0, 45, 114, 151) and edited.candidate_stride is None
    assert detected.boundaries == (0, 37, 128, 151), "Refitting changed the original immutable shape."
    assert edited.log_price_rmse > detected.log_price_rmse
    prices = [frame["open"].iloc[0], frame["close"].iloc[44], frame["close"].iloc[113], frame["close"].iloc[-1]]
    assert [phase.target_fraction for phase in edited.phases] == pytest.approx([end / start - 1 for start, end in pairwise(prices)])

    with pytest.raises(ValueError, match="respect minimum_bars"):
        RefitPhases(frame, (0, 45, 46, 151))

    assert edited.boundaries == (0, 45, 114, 151)


def test_SpikeAndSidewaysLabelDoNotForceAnArtificialEndpoint():
    """Retain isolated residuals and preserve small nonzero sideways targets."""

    frame = _Turns((30,), (0,))
    frame.loc[14, "close"] = 130
    spike = DetectPhases(frame)

    assert spike.boundaries == (0, 30)
    assert spike.log_price_rmse == pytest.approx(math.log(1.3) / math.sqrt(30))

    sideways = DetectPhases(_Turns((12,), (.001,)))

    assert sideways.phases[0].direction == "sideways"
    assert sideways.phases[0].target_fraction == pytest.approx(.001)


def test_ShortInputAndBoundedCandidateGrid():
    """Fail clearly below the minimum and allow arbitrary sizes on the explicit grid."""

    frame = _Turns((1,), (.08,))

    with pytest.raises(ValueError, match="between 5 and"):
        DetectPhases(frame)

    single = DetectPhases(frame, options=ShapeOptions(minimum_bars=1))

    assert single.boundaries == (0, 1)
    assert single.phases[0].target_fraction == pytest.approx(.08)
    assert single.initial_price == 100

    long = _Turns((1003,), (.12,))
    capped = DetectPhases(long, options=ShapeOptions(candidate_intervals=32))

    assert capped.candidate_stride == 32
    assert capped.boundaries == (0, 1003)
    assert capped.log_price_rmse < 1e-14


@pytest.mark.parametrize("value", [0, -1, math.inf, math.nan, True, "100"])
def test_InvalidPricesCannotBecomeShapeTargets(value):
    """Reject invalid numerics and text instead of silently reshaping history."""

    frame = _Turns((10,), (.08,))
    frame["close"] = [value] * len(frame)

    with pytest.raises(ValueError, match="prices must"):
        DetectPhases(frame)


@pytest.mark.parametrize("options", [
    {"minimum_bars": 0}, {"candidate_intervals": 1}, {"candidate_intervals": 2049},
    {"sideways_log_per_bar": float("inf")}, {"granularity": True},
])
def test_InvalidShapeOptionsFailBeforeTheSearch(options):
    """Prevent zero lengths, nonfinite penalties and unbounded candidate grids."""

    with pytest.raises(ValueError):
        ShapeOptions(**options)


def test_TurnAgreementRetainsMissesExtrasAndBarErrors():
    """Apply the declared tolerance once per detected or expected turn."""

    turns = CompareTurns((20, 33, 63, 90), (20, 40, 60, 85, 110), tolerance_bars=4)

    assert turns.absolute_errors == (0, 3) and turns.missed_turns == 3 and turns.extra_splits == 2

    with pytest.raises(ValueError, match="strictly increasing"):
        CompareTurns((20, 20), (20, 40))
