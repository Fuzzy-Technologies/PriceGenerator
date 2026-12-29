"""Check observable wave fitting, fixed fallbacks and conditional resampling."""

from datetime import datetime, timezone
from itertools import chain
import json
import math

import pandas as pd
import pytest

from pricegenerator.io import WriteCSV
from pricegenerator.models import GenerateWavesBatches
from pricegenerator.scenarios import CompileScenario, PhaseSpec, RegularClockSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.history import ReadPriceHistory, ReadReference
from pricegenerator.scenarios.phase_estimates import FitPhaseStatistics, PhaseFitOptions
from pricegenerator.scenarios.spec import WaveParameters


def _WaveFixture(path):
    """Make two known regimes through the actual supported stochastic model."""

    first = WaveParameters(
        volatility_log_return_per_bar=.025, gap_probability=.14, gap_log_return_std=.007,
        wick_probability=.56, wick_log_return_scale=.0045, volume_base=800, volume_log_sigma=.24,
        volume_persistence=.62, volume_return_coupling=.8,
    )
    second = WaveParameters(
        volatility_log_return_per_bar=.012, gap_probability=.26, gap_log_return_std=.011,
        wick_probability=.70, wick_log_return_scale=.009, volume_base=1200, volume_log_sigma=.18,
        volume_persistence=.49, volume_return_coupling=1.1,
    )
    phases = (
        PhaseSpec(2048, drift_log_return_per_bar=.006, waves=first),
        PhaseSpec(3072, drift_log_return_per_bar=-.005, waves=second),
    )
    plan = CompileScenario(ScenarioSpec(phases, seed=279, clock=RegularClockSpec(timeframe_seconds=60)))
    rows = chain.from_iterable(GenerateWavesBatches(plan))
    candles = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
    candles.insert(0, "datetime", ScenarioClock(plan.clock, plan.horizon).Range(0, plan.horizon))
    WriteCSV(candles, path)

    return ReadReference(path), phases


def _Write(path, prices, *, with_volume=True, clock=None):
    """Load exact local rows under the requested format and trading calendar."""

    columns = "datetime,open,high,low,close" + (",volume" if with_volume else "")
    path.write_text("\n".join((columns, *prices, "")), encoding="utf-8")
    reader = ReadReference if with_volume else ReadPriceHistory

    return reader(path, clock=clock)


def test_SeededRegimesRecoverSupportedControlsWithTrainingOnlyEvidence(tmp_path):
    """Check the major model controls against predeclared recovery tolerances."""

    history, expected = _WaveFixture(tmp_path / "training.csv")
    options = PhaseFitOptions(bootstrap_seed=123, bootstrap_replicates=48)
    fit = FitPhaseStatistics(history, (0, 2048, 5120), options=options)
    repeated = FitPhaseStatistics(history, (0, 2048, 5120), options=options)
    tolerances = {
        "volatility_log_return_per_bar": .002, "gap_probability": .04, "gap_log_return_std": .002,
        "wick_probability": .04, "wick_log_return_scale": .001, "volume_base": 75, "volume_log_sigma": .06,
        "volume_persistence": .10, "volume_return_coupling": .08,
    }

    assert repeated == fit and fit.training_fingerprint and fit.volume_unit == "source-volume"
    recovered = fit.ToPhaseSpecs()

    for actual, reference, phase in zip(recovered, expected, fit.phases, strict=True):
        assert actual.bars == reference.bars
        assert actual.drift_log_return_per_bar == pytest.approx(reference.drift_log_return_per_bar, abs=.0015)
        assert all(control.source == "fitted" for control in phase.controls), "The recovered regime used a fixed fallback."

        for name, tolerance in tolerances.items():
            assert getattr(actual.waves, name) == pytest.approx(getattr(reference.waves, name), abs=tolerance), name

        observed = {estimate.name: estimate for estimate in phase.estimates}
        assert observed["wick_probability"].count == 2 * reference.bars
        assert observed["volume_persistence"].count == reference.bars - 1
        assert observed["body_drift"].interval_replicates == 48
        assert observed["body_drift"].interval_95[0] < observed["body_drift"].interval_95[1]

    fitted_plan = CompileScenario(ScenarioSpec(recovered, seed=5, initial_price=fit.initial_price, clock=history.clock))
    assert fitted_plan.model == "waves_v1" and fitted_plan.horizon == 5120
    assert json.loads(json.dumps(fit.ToDict(), allow_nan=False))["schema_version"] == 1


def test_ScheduledGapStaysDescriptiveAndOutOfTheWavesProbability(tmp_path):
    """Exclude a large observed closure move from ordinary stochastic gap controls."""

    windows = tuple(
        SessionWindow(datetime(2026, 1, day, 9, tzinfo=timezone.utc), datetime(2026, 1, day, 11, tzinfo=timezone.utc))
        for day in (5, 6)
    )
    history = _Write(tmp_path / "sessions.csv", (
        "2026-01-05T09:00:00Z,10,10,10,10,1",
        "2026-01-05T10:00:00Z,10,10,10,10,1",
        "2026-01-06T09:00:00Z,20,20,20,20,1",
        "2026-01-06T10:00:00Z,20,20,20,20,1",
    ), clock=SessionClockSpec(windows))
    fit = FitPhaseStatistics(history, (0, 4), options=PhaseFitOptions(minimum_observations=2, bootstrap_replicates=0))
    observed = {estimate.name: estimate for estimate in fit.phases[0].estimates}

    assert observed["gap_probability"].count == 2 and observed["gap_probability"].value == 0
    assert observed["scheduled_gap_probability"].count == 1 and observed["scheduled_gap_probability"].value == 1
    assert observed["scheduled_gap_rms"].value == pytest.approx(math.log(2))
    assert observed["body_drift"].value == 0 and fit.ToPhaseSpecs()[0].waves.gap_probability == 0
    assert observed["volume_persistence"].count == 2 and observed["volume_persistence"].value is None
    assert "constant residual activity" in observed["volume_persistence"].reason
    assert fit.ToPhaseSpecs()[0].waves.volume_log_sigma == 0


def test_AnUnstableActivityEstimateDoesNotMapToStationaryNoise(tmp_path):
    """Record an out-of-domain persistence and preserve the positive-volume model."""

    rows = tuple(f"2026-01-05T0{index}:00:00Z,10,10,10,10,{math.exp(2 ** (index - 1))}"
                 for index in range(8))
    history = _Write(tmp_path / "unstable.csv", rows)
    options = PhaseFitOptions(minimum_observations=2, bootstrap_replicates=0)
    phase = FitPhaseStatistics(history, (0, len(rows)), options=options).phases[0]
    observed = {estimate.name: estimate for estimate in phase.estimates}
    controls = {control.name: control for control in phase.controls}

    assert observed["volume_persistence"].value > 1 and observed["volume_persistence"].count == 7
    assert observed["volume_log_sigma"].value is None and "[0, 1)" in observed["volume_log_sigma"].reason
    assert controls["volume_persistence"].source == controls["volume_log_sigma"].source == "fixed"
    assert 0 <= phase.specification.waves.volume_persistence < 1


@pytest.mark.parametrize("with_volume", [False, True])
def test_ShortPriceOnlyAndZeroActivityAreExplicitlyUnavailable(tmp_path, with_volume):
    """Keep empirical short-window information distinct from generator defaults."""

    suffix = ",0" if with_volume else ""
    rows = tuple(f"2026-01-05T0{index}:00:00Z,10,13,9,12{suffix}" for index in range(4))
    history = _Write(tmp_path / "sparse.csv", rows, with_volume=with_volume)
    phase = FitPhaseStatistics(history, (0, 4)).phases[0]
    observed = {estimate.name: estimate for estimate in phase.estimates}
    controls = {control.name: control for control in phase.controls}

    assert observed["body_drift"].count == 4 and observed["body_drift"].value == pytest.approx(math.log(1.2))
    assert "floor" in observed["body_drift"].interval_reason
    assert controls["drift_log_return_per_bar"].source == "fixed" and "floor" in controls["drift_log_return_per_bar"].reason
    assert observed["volume_log_base"].value is None and observed["volume_log_base"].count == 0
    assert ("zero volume" if with_volume else "not observed") in observed["volume_log_base"].reason
    assert controls["volume_base"].source == "fixed"

    with pytest.raises(ValueError, match="cover the selected training"):
        FitPhaseStatistics(history, (0, 2))
