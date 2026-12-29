"""Verify stochastic phase controls, shared state and ordinal random streams."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import math

import numpy as np
import pytest

from pricegenerator.models import GenerateWavesBatches
from pricegenerator.registry import GetModel
from pricegenerator.rng import WAVES_DRAW_SCHEME, WAVES_RNG_ID, WAVE_INNOVATIONS, WavesRNG
from pricegenerator.scenarios import CompileScenario, EventSpec, PhaseSpec, RegularClockSpec, ScenarioSpec
from pricegenerator.scenarios.spec import WaveParameters


def _Rows(spec, batch_size=10_000):
    """Consume only the model's row iterator so clock and CSV logic stay separate."""

    return np.asarray([row for batch in GenerateWavesBatches(CompileScenario(spec), batch_size=batch_size) for row in batch])


def test_WaveConfigurationRoundTripsAndPinsTheInstrumentAndModel():
    """Bind controls and instrument identity to the compiled stochastic plan."""

    parameters = WaveParameters(volatility_log_return_per_bar=0.04, gap_probability=0.2, wick_probability=0.3)
    source = ScenarioSpec((PhaseSpec(37, drift_log_return_per_bar=0.004, waves=parameters),), seed=0, instrument_id="XEU-λ")
    plan = CompileScenario(source)
    normalized = ScenarioSpec.FromDict(json.loads(json.dumps(source.ToDict())))
    defaulted = ScenarioSpec.FromDict({"kind": "scenario", "version": 1,
                                       "phases": [{"bars": 1, "drift_log_return_per_bar": 0, "waves": {}}]})

    assert plan == CompileScenario(normalized), "JSON changed stochastic phase or instrument identity"
    assert plan.instrument_id == "XEU-λ" and plan.phases[0].waves == parameters, "The plan dropped supported controls"
    assert defaulted.instrument_id == "default" and defaulted.phases[0].waves == WaveParameters(), "Omitted wave controls were not resolved"
    assert (plan.model, plan.model_version, plan.rng, plan.draw_scheme) == ("waves_v1", 1, WAVES_RNG_ID, WAVES_DRAW_SCHEME), "Wrong stochastic replay contract"
    assert GetModel(plan.model).rng == plan.rng, "Registry and compiled model use different random engines"
    assert plan.fingerprint != CompileScenario(replace(source, instrument_id="other")).fingerprint, "Instrument identity is missing from the plan hash"
    changed = replace(source, phases=(replace(source.phases[0], waves=replace(parameters, gap_probability=0.4)),))
    assert plan.fingerprint != CompileScenario(changed).fingerprint, "Phase controls are missing from the plan hash"


@pytest.mark.parametrize("overrides", [
    {"volatility_log_return_per_bar": -0.01}, {"gap_probability": 1.01}, {"gap_log_return_std": True},
    {"wick_probability": float("nan")}, {"wick_log_return_scale": -1}, {"volume_base": 0},
    {"volume_log_sigma": float("inf")}, {"volume_persistence": -0.1}, {"volume_return_coupling": 11},
])
def test_WaveParametersRejectInvalidStatisticalControls(overrides):
    """Reject nonfinite parameters and controls outside their physical domains."""

    with pytest.raises(ValueError, match=next(iter(overrides))):
        WaveParameters(**overrides)


def test_ScenarioRejectsWaveControlsOutsideTheirModel():
    """Fail on unused stochastic controls and unknown serialized parameters."""

    with pytest.raises(ValueError, match="require a drift phase"):
        PhaseSpec(1, target_fraction=0, waves=WaveParameters())

    with pytest.raises(ValueError, match="WaveParameters instance"):
        PhaseSpec(1, drift_log_return_per_bar=0, waves={})

    with pytest.raises(ValueError, match="instrument_id requires drift"):
        ScenarioSpec((PhaseSpec(1, target_fraction=0),), instrument_id="XEU")

    with pytest.raises(ValueError, match="nonempty string"):
        ScenarioSpec((PhaseSpec(1, drift_log_return_per_bar=0),), instrument_id=" ")

    payload = {"kind": "scenario", "version": 1,
               "phases": [{"bars": 1, "drift_log_return_per_bar": 0, "waves": {"unknown": 1}}]}

    with pytest.raises(ValueError, match="phase 1 waves contains unsupported fields"):
        ScenarioSpec.FromDict(payload)


def test_PhiloxInnovationsStayAlignedAcrossChunksAndOrdinalSeeks():
    """Compare all named innovations for identical seed, instrument and ordinal."""

    full = WavesRNG(0, "XEU-λ").DrawBatch(300)
    stream = WavesRNG(0, "XEU-λ")
    chunked = np.vstack([stream.DrawBatch(size) for size in (1, 37, 48, 214)])

    assert full.shape == (300, len(WAVE_INNOVATIONS)), "Trace lost one or more innovations"
    assert chunked.tobytes() == full.tobytes(), "Raw consumption changed across batch sizes"

    for offset in (1, 37, 48, 297):
        sought = WavesRNG(0, "XEU-λ", start_bar=offset).DrawBatch(300 - offset)
        assert sought.tobytes() == full[offset:].tobytes(), "Ordinal seek used the wrong Philox word"

    assert WavesRNG(0, "XEU").DrawBatch(300).tobytes() != full.tobytes(), "Instrument ID failed to separate random streams"
    assert WavesRNG(-1, "XEU-λ").DrawBatch(300).tobytes() != WavesRNG(1, "XEU-λ").DrawBatch(300).tobytes(), "Seed signs collided"

    with pytest.raises(ValueError, match="start_bar"):
        WavesRNG(0, "XEU", start_bar=-1)

    with pytest.raises(ValueError, match="integer seed"):
        WavesRNG(True, "XEU")

    with pytest.raises(ValueError, match="positive integer"):
        stream.DrawBatch(0)


def test_WavePathsAreExactAcrossBatchSizesAndClockShifts():
    """Preserve numeric bytes through phase boundaries, events and batch endings."""

    spec = ScenarioSpec((PhaseSpec(37, drift_log_return_per_bar=0.004),
                         PhaseSpec(21, drift_log_return_per_bar=-0.006),
                         PhaseSpec(19, drift_log_return_per_bar=0.0)),
                        events=(EventSpec("opening_gap", 37, -0.07), EventSpec("volatility_multiplier", 37, 3, bars=20)))
    full = _Rows(spec)

    for batch_size in (1, 37, 48):
        assert _Rows(spec, batch_size).tobytes() == full.tobytes(), f"Wave rows changed at batch size {batch_size}"

    shifted = replace(spec, clock=RegularClockSpec(start=datetime(2026, 1, 1, tzinfo=timezone.utc)))

    assert _Rows(shifted, 1).tobytes() == full.tobytes(), "Clock timestamps shifted ordinal innovations"
    assert CompileScenario(shifted).fingerprint != CompileScenario(spec).fingerprint, "Plan identity lost its clock"
    assert full.shape == (77, 5) and np.isfinite(full).all() and (full > 0).all(), "OHLCV horizon or positivity failed"
    assert np.all(full[:, 1] >= np.maximum(full[:, 0], full[:, 3])), "Upper wick fell inside the body"
    assert np.all(full[:, 2] <= np.minimum(full[:, 0], full[:, 3])), "Lower wick rose inside the body"
    assert np.array_equal(full[38:, 0], full[37:-1, 3]), "An opening gap lasted beyond its bar"


def test_PriceAndActivityStayContinuousAcrossPhaseChanges():
    """Carry serial state and random streams through unchanged or edited regimes."""

    parameters = WaveParameters(volatility_log_return_per_bar=0.015, volume_return_coupling=0)
    phase = PhaseSpec(100, drift_log_return_per_bar=0.002, waves=parameters)
    joined = ScenarioSpec((phase,))
    split = ScenarioSpec((replace(phase, bars=37), replace(phase, bars=63)))

    assert _Rows(joined, 11).tobytes() == _Rows(split, 37).tobytes(), "An unchanged phase boundary reset model state"

    hold_activity = replace(parameters, volume_log_sigma=0, volume_persistence=1)
    edited = ScenarioSpec((replace(phase, bars=37), PhaseSpec(63, drift_log_return_per_bar=-0.002, waves=hold_activity)))
    rows = _Rows(edited, 8)

    assert rows[37, 0] == rows[36, 3], "Price reset at the phase transition"
    assert rows[36, 4] != pytest.approx(parameters.volume_base), "The chosen boundary had no activity to carry"
    assert np.all(rows[37:, 4] == rows[36, 4]), "Latent log activity reset at the phase transition"


def test_DriftChangesDirectionRatesWithoutForcingEndpoints():
    """Compare negative, zero and positive drifts on the same predefined seeds."""

    parameters = WaveParameters(volatility_log_return_per_bar=0.035)
    returns = np.asarray([
        [math.log(_Rows(ScenarioSpec((PhaseSpec(40, drift_log_return_per_bar=drift, waves=parameters),), seed=seed))[-1, 3] / 100)
         for seed in range(32)]
        for drift in (-0.004, 0, 0.004)
    ])
    down, flat, up = returns

    assert np.all(down < flat) and np.all(flat < up), "Paired drift controls did not move terminal returns in order"
    assert down.mean() < -0.08 and up.mean() > 0.08 and abs(flat.mean()) < 0.08, "Sampled paths do not reflect the declared mean drift"
    assert np.count_nonzero(down < 0) >= 20 and np.count_nonzero(up > 0) >= 20, "Expected phase directions were not frequent enough"
    assert np.any(down > 0) and np.any(up < 0) and np.any(flat < 0) and np.any(flat > 0), "The model forced endpoint directions"


def test_GapBodyAndWickControlsAreIdentifiableInFixedSeedSample():
    """Measure event frequencies and log-return scales on a fixed-seed path."""

    parameters = WaveParameters(volatility_log_return_per_bar=0.02, gap_probability=0.2, gap_log_return_std=0.03,
                                wick_probability=0.35, wick_log_return_scale=0.01)
    spec = ScenarioSpec((PhaseSpec(4096, drift_log_return_per_bar=0, waves=parameters),), seed=0)
    opening, high, low, close, _ = _Rows(spec, 37).T
    gaps = np.log(opening / np.concatenate(([spec.initial_price], close[:-1])))
    wick = np.concatenate((np.log(high / np.maximum(opening, close)), np.log(np.minimum(opening, close) / low)))

    assert np.count_nonzero(gaps) / len(gaps) == pytest.approx(0.2, abs=0.025), "Gap events differ from the controlled probability"
    assert gaps[gaps != 0].std() == pytest.approx(0.03, abs=0.004), "Gap magnitude ignored its log scale"
    assert np.log(close / opening).std() == pytest.approx(0.02, abs=0.001), "Body volatility ignored its log scale"
    assert np.count_nonzero(wick) / len(wick) == pytest.approx(0.35, abs=0.025), "Independent wick events differ from the controlled probability"
    assert np.sqrt(np.mean(wick[wick != 0] ** 2)) == pytest.approx(0.01, abs=0.001), "Wick magnitude ignored its half-normal scale"


def test_NeutralEventsPreserveBytesAndStressWindowsExpireExactly():
    """Verify same-bar effects, half-open expiry and aligned post-stress draws."""

    parameters = WaveParameters(wick_probability=0.0)
    phase = PhaseSpec(80, drift_log_return_per_bar=0.005, waves=parameters)
    baseline = ScenarioSpec((phase,), seed=0)
    neutral = replace(baseline, events=(EventSpec("opening_gap", 37, 0), EventSpec("volatility_multiplier", 37, 1, bars=20),
                                       EventSpec("volume_multiplier", 37, 1, bars=3)))
    stressed = replace(baseline, events=(EventSpec("opening_gap", 37, -0.07), EventSpec("volatility_multiplier", 37, 3, bars=20),
                                        EventSpec("volume_multiplier", 37, 2, bars=3)))
    expected = _Rows(baseline)
    actual = _Rows(stressed, 48)
    base_bodies = np.log(expected[:, 3] / expected[:, 0])
    stress_bodies = np.log(actual[:, 3] / actual[:, 0])

    assert _Rows(neutral, 1).tobytes() == expected.tobytes(), "Neutral stress changed the output bytes"
    assert actual[:37].tobytes() == expected[:37].tobytes(), "Stress changed a prefix before its effective bar"
    assert actual[37, 0] == pytest.approx(0.93 * expected[37, 0], rel=1e-13), "Opening shock did not apply once at the expected bar"
    assert actual[38, 0] == actual[37, 3], "Opening shock was applied on the next bar too"
    np.testing.assert_allclose(stress_bodies[37:57] - 0.005, 3 * (base_bodies[37:57] - 0.005), atol=1e-13, rtol=0)
    np.testing.assert_allclose(stress_bodies[57:], base_bodies[57:], atol=1e-13, rtol=0)
    assert actual[37, 4] > 0 and not math.isclose(actual[-1, 3], expected[-1, 3]), "Stress failed to change the live path"

    volume_only = replace(baseline, events=(EventSpec("volume_multiplier", 37, 2, bars=3),))
    volume_rows = _Rows(volume_only)
    np.testing.assert_array_equal(volume_rows[:, :4], expected[:, :4])
    np.testing.assert_allclose(volume_rows[37:40, 4], 2 * expected[37:40, 4], rtol=1e-13, atol=0)
    np.testing.assert_array_equal(volume_rows[40:, 4], expected[40:, 4])


@pytest.mark.parametrize("drift", [-1000, 1000])
def test_WaveEngineRejectsUnrepresentablePrices(drift):
    """Fail before emitting a nonpositive or nonfinite candle."""

    plan = CompileScenario(ScenarioSpec((PhaseSpec(1, drift_log_return_per_bar=drift),)))

    with pytest.raises(ValueError, match="close is outside the positive finite range at bar 0"):
        next(GenerateWavesBatches(plan))


def test_WaveIteratorChecksModelAndRemainsLazyForLongHorizons():
    """Consume only the first requested batch and reject the other model's plan."""

    long_plan = CompileScenario(ScenarioSpec((PhaseSpec(1_000_000, drift_log_return_per_bar=0),)))
    target_plan = CompileScenario(ScenarioSpec((PhaseSpec(1, target_fraction=0),)))
    batches = GenerateWavesBatches(long_plan, batch_size=3)

    assert len(next(batches)) == 3, "A bounded prefix did not respect the batch size"
    batches.close()

    with pytest.raises(ValueError, match="requires a waves_v1 scenario plan"):
        next(GenerateWavesBatches(target_plan))

    with pytest.raises(ValueError, match="batch_size must be a positive integer"):
        next(GenerateWavesBatches(long_plan, batch_size=True))
