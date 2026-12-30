"""Check the optional phase scorer against genuine scalar and batch profiles."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pandas as pd
import pytest

from pricegenerator.fuzzy_diagnostics import DiagnoseRegime, DirectionalPressure, MarketStress, _PressureModel
from pricegenerator.market_data import OHLCV_COLUMNS, OHLCVError
from pricegenerator.scenarios import PhaseSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets, ScoreScenario


@pytest.fixture
def fuzzy_backend():
    """Use the declared real optional dependency for scoring assertions."""

    return pytest.importorskip("fuzzyroutines")


def _Fixture(*, sessions=False):
    """Set independently readable range, volume and direction changes over five phases."""

    lengths = (1, 3, 2, 2, 2)
    phases = tuple(PhaseSpec(length, drift_log_return_per_bar=0) for length in lengths)
    scenario = ScenarioSpec(phases, seed=0)

    if sessions:
        opening = datetime(2026, 1, 15, 10, tzinfo=timezone.utc)
        restart = opening + timedelta(days=4, minutes=30)
        schedule = SessionClockSpec((SessionWindow(opening, opening + timedelta(hours=4)),
                                     SessionWindow(restart, restart + timedelta(hours=6))))
        scenario = replace(scenario, clock=schedule)

    clock = ScenarioClock(scenario.clock, scenario.horizon)
    closes = [100, 101, 102, 103, 102, 101, 101, 101, 102, 103]
    ranges = [2, 2, 2, 4, 8, 16, 16, 16, 16, 16]
    volumes = [10, 10, 20, 40, 80, 160, 160, 160, 160, 160]
    previous = closes[0]
    candles = []

    for timestamp, close, width, volume in zip(clock.Range(0, scenario.horizon), closes, ranges, volumes, strict=True):
        low = min(previous, close) - (width - abs(close - previous)) / 2
        candles.append((timestamp, previous, low + width, low, close, volume))
        previous = close

    return scenario, pd.DataFrame(candles, columns=OHLCV_COLUMNS), clock


def _FivePhaseTargets():
    """Declare explicit level bands instead of general temporal quantifiers."""

    return PhaseTargets((
        PhaseTarget(0, 0, 1, "stress", .25, .25, role="calm"),
        PhaseTarget(1, 0, 1, "stress", .25, .25, role="rising_stress"),
        PhaseTarget(1, 1, 2, "stress", .5, .5, role="rising_stress"),
        PhaseTarget(1, 2, 3, "stress", .75, .75, role="rising_stress"),
        PhaseTarget(1, 2, 3, "pressure", .75, .75, role="rising_stress"),
        PhaseTarget(2, 0, 2, "stress", .75, .75, role="sell_off"),
        PhaseTarget(2, 0, 2, "pressure", -.75, -.75, role="sell_off"),
        PhaseTarget(3, 0, 2, "stress", .25, .25, role="consolidation"),
        PhaseTarget(3, 0, 2, "pressure", 0, 0, role="consolidation"),
        PhaseTarget(4, 0, 2, "stress", .25, .25, role="recovery"),
        PhaseTarget(4, 0, 2, "pressure", .75, .75, role="recovery"),
    ), observation_window=1, reference_window=1)


def test_FiveExplicitPhasesMatchHandCheckedScoresAndNativeScalarTraces(fuzzy_backend):
    """Confirm calm, rising stress, sell-off, flat consolidation and recovery numerically."""

    spec, data, _ = _Fixture()
    before = data.copy(deep=True)
    targets = _FivePhaseTargets()
    result = ScoreScenario(spec, data, targets)

    assert result.fuzzyroutines_version == "2.1.0" and result.reachable_bands == (
        ("stress", .25, .75), ("pressure", -.75, .75),
    ), "The score omitted the qualified backend or reachable profile bands"
    assert result.assessed_windows == 10 and result.total_windows == 11, "Warm-up was incorrectly assessed"
    first = result.phases[0].windows[0]
    assert (first.status, first.reason, first.coverage, first.warmup_bars) == (
        "unassessable", "target window has insufficient eligible readings", 0, 1,
    ), "The first phase must be unassessable"
    assert result.objective is None, "Missing evidence became an aggregate success"

    for phase, expected in zip(result.phases[1:], ((.25, .5, .75, .75), (.75, -.75), (.25, 0), (.25, .75)), strict=True):
        assert tuple(window.observed for window in phase.windows) == pytest.approx(expected, abs=1e-12)
        assert all(window.status == "met" and window.coverage == 1 for window in phase.windows), "A hand-checked range was missed"
        assert phase.objective == 0, "A matched phase incurred a residual"

    observed_stress = MarketStress(data, observation_window=1, reference_window=1)

    for (_, stress), expected in zip(observed_stress.iloc[1:].iterrows(), (.25, .5, .75, .75, .75, .25, .25, .25, .25), strict=True):
        scalar = DiagnoseRegime(stress.volatility_ratio, stress.activity_ratio)
        assert scalar.score == pytest.approx(expected, abs=1e-11) and scalar.rules, "Native stress rule trace differs from the profile batch"

    observed_pressure = DirectionalPressure(data, observation_window=1)
    model, domain = _PressureModel()

    for (_, pressure), expected in zip(observed_pressure.iloc[1:].iterrows(), (.75, .75, .75, -.75, -.75, 0, 0, .75, .75), strict=True):
        scalar = model.Evaluate({"path_efficiency": pressure.path_efficiency, "body_balance": pressure.body_balance}, domain)
        assert scalar.value == pytest.approx(expected, abs=1e-11) and scalar.rules, "Native Bulls/Bears trace differs from the profile batch"

    pd.testing.assert_frame_equal(data, before, check_exact=True)
    assert json.loads(json.dumps(result.ToDict(), allow_nan=False))["version"] == 1, "The report is not standard JSON"


def test_ClockScoringExcludesOpenBarsAndPreservesEarlierClosedReadings(fuzzy_backend):
    """Use earlier candles for profile context without joining beyond the cutoff."""

    spec, data, clock = _Fixture(sessions=True)
    targets = _FivePhaseTargets()
    as_of = clock.Instant(4)
    prefix = ScoreScenario(spec, data.iloc[:4], targets, as_of=as_of)
    future = ScoreScenario(spec, data, targets, as_of=as_of)
    complete = ScoreScenario(spec, data, targets)

    assert prefix == future and (prefix.completed_bars, prefix.observed_bars) == (4, 4), "Future candles changed a closed-bar report"
    assert prefix.phases[1] == complete.phases[1], "Later session data changed earlier profile readings"
    assert prefix.phases[2].windows[0].unclosed_bars == 2, "The reopening candle was counted before it closed"
    missing = ScoreScenario(spec, data.iloc[:4], targets, as_of=clock.Instant(7)).phases[2].windows[0]
    assert missing.missing_bars == 2 and missing.reason == "target window has missing scheduled candles", "Missing closed candles became eligible"

    with pytest.raises(OHLCVError, match="row 3 expected"):
        ScoreScenario(spec, data.drop(index=2), targets)

    with pytest.raises(ValueError, match="timezone-aware"):
        ScoreScenario(spec, data, targets, as_of=datetime(2026, 1, 15))


def test_ZeroBaselinesAndUpstreamOperationsRemainUnassessable(fuzzy_backend):
    """Distinguish a missing stress baseline from a neutral directional score."""

    spec, data, _ = _Fixture()
    data.loc[0, ["high", "low", "volume"]] = [100, 100, 0]
    targets = PhaseTargets((PhaseTarget(1, 0, 1, "stress", 0, 1),
                            PhaseTarget(1, 0, 1, "pressure", 0, 1),
                            PhaseTarget(1, 1, 2, "stress", 0, 1, operation="prevalence"),
                            PhaseTarget(1, 1, 3, "stress", 0, 1, operation="duration"),
                            PhaseTarget(1, 1, 3, "stress", 0, 1, operation="ordered_transition")),
                           observation_window=1, reference_window=1)
    zero, pressure, prevalence, duration, ordered = ScoreScenario(spec, data, targets).phases[1].windows

    assert zero.zero_baseline_bars == 1 and zero.eligible_bars == 0 and zero.observed is None, "Zero reference made stress look calm"
    assert pressure.observed == pytest.approx(.75), "Stress unavailability incorrectly suppressed the independent direction profile"

    for entry, upstream in ((prevalence, "#550"), (duration, "#551"), (ordered, "#551")):
        assert entry.status == "unassessable" and entry.observed is None and upstream in entry.reason, "A temporal substitute was scored"


def test_ExplicitEligibilityFloorsWeightsAndTolerancesControlResiduals(fuzzy_backend):
    """Measure signed distance from the declared band and use relative weights."""

    spec, data, _ = _Fixture()
    targets = PhaseTargets((PhaseTarget(0, 0, 1, "stress", .25, .25),
                            PhaseTarget(1, 1, 3, "stress", .75, .75, weight=3),
                            PhaseTarget(2, 0, 2, "pressure", -.625, -.625, tolerance=.125, weight=1)),
                           observation_window=1, reference_window=1)
    assessed = replace(targets, windows=targets.windows[1:])
    result = ScoreScenario(spec, data, assessed)

    assert result.phases[1].windows[0].residual == pytest.approx(-.125)
    assert result.phases[2].windows[0].status == "met", "Tolerance was not applied in profile units"
    assert result.objective == pytest.approx(.09375), "Weighted objective differs from the explicit residuals"
    assert ScoreScenario(spec, data, targets).objective is None, "An unassessable target received aggregate credit"


def test_EligibleFloorDoesNotCreditWarmupOrMissingBars(fuzzy_backend):
    """Use a declared lower support floor without counting unavailable observations."""

    spec, data, clock = _Fixture()
    spec = replace(spec, phases=(PhaseSpec(10, drift_log_return_per_bar=0),))
    target = PhaseTarget(0, 0, 2, "stress", .25, .25, minimum_eligible=1)
    targets = PhaseTargets((target,), observation_window=1, reference_window=1)
    complete = ScoreScenario(spec, data.iloc[:2], targets).phases[0].windows[0]
    missing = ScoreScenario(spec, data.iloc[:1], targets, as_of=clock.Instant(2)).phases[0].windows[0]

    assert complete.status == "met" and complete.eligible_bars == 1 and complete.coverage == .5, "Warm-up was credited as evidence"
    assert missing.status == "unassessable" and missing.missing_bars == 1, "A missing observation counted toward success"


def test_TargetWireSchemaAndPlanRangeDoNotAcceptAmbiguousConstraints(fuzzy_backend):
    """Reject wrong versions, implicit units, overlap and invalid phase spans."""

    spec, data, _ = _Fixture()
    targets = _FivePhaseTargets()
    assert PhaseTargets.FromDict(json.loads(json.dumps(targets.ToDict()))) == targets, "Target JSON changed the declaration"

    with pytest.raises(ValueError, match="kind or version"):
        PhaseTargets.FromDict(targets.ToDict() | {"version": True})

    with pytest.raises(ValueError, match="score units"):
        PhaseTarget(1, 0, 1, "stress", -1, 1)

    with pytest.raises(ValueError, match="minimum_eligible"):
        PhaseTarget(1, 0, 1, "stress", 0, 1, minimum_eligible=2)

    with pytest.raises(ValueError, match="overlap"):
        PhaseTargets((PhaseTarget(1, 0, 2, "stress", 0, .2), PhaseTarget(1, 1, 3, "stress", .8, 1)))

    with pytest.raises(ValueError, match="conflicting roles"):
        PhaseTargets((PhaseTarget(1, 0, 1, "stress", 0, 1, role="calm"),
                      PhaseTarget(1, 1, 2, "stress", 0, 1, role="sell_off")))

    with pytest.raises(ValueError, match="outside its declared scenario phase"):
        ScoreScenario(spec, data, PhaseTargets((PhaseTarget(0, 0, 2, "stress", 0, 1),)))
