"""Verify causal unusual-volume inputs, scalar traces and batch inference."""

import json

import numpy as np
import pandas as pd
import pytest

from pricegenerator.fuzzy_diagnostics import MarketStress
from pricegenerator.volume_diagnostics import DiagnoseUnusualVolume, UnusualVolume


def _Candles(volumes):
    """Build ordinary closed candles at known UTC timestamps."""

    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=len(volumes), freq="min", tz="UTC"),
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.0,
        "volume": volumes,
    })


@pytest.fixture(autouse=True)
def _Backend():
    """Run real scalar and batch checks when the optional engine is installed."""

    pytest.importorskip("fuzzyroutines")


@pytest.mark.parametrize(
    "volume, prior, score, status, strengths",
    (
        (0.0, 0.5, .25, "ordinary", (1, 0, 0, 0)),
        (1.0, 0.5, .375, "spike", (.5, 0, .5, 0)),
        (5000, 0.5, .5, "spike", (0, 0, 1, 0)),
        (5000, 1.5, .5, "spike", (0, 0, 1, 0)),
        (5000, 5000, .75, "sustained", (0, 0, 0, 1)),
        (0.5, 1.5, .25, "ordinary", (0, 1, 0, 0)),
    ),
)
def test_HandComputedVolumeCentroids(volume, prior, score, status, strengths):
    """Use whole-triangle and equal-height symmetry as independent score oracles."""

    result = DiagnoseUnusualVolume(volume, .5, prior)
    assert result.status == status
    assert result.volume_ratio == volume / .5
    assert result.relative_deviation == volume / .5 - 1
    assert result.score == pytest.approx(score, abs=1e-12, rel=0)
    assert tuple(rule.firing_strength for rule in result.rules) == strengths
    assert json.dumps(result.ToDict(), allow_nan=False)

    if volume == 5000:
        assert result.input_grades[0].coordinate == 3 and result.volume_ratio == 10_000


def test_QuietSpikeAndSustainedLevels():
    """Two preceding elevated observations support the sustained label."""

    data = _Candles(np.resize([2.5], 110))
    data.loc[70:73, "volume"] = 10
    result = UnusualVolume(data)
    assert result.iloc[:51].status.eq("warm-up").all()
    assert result.iloc[51:70].status.eq("ordinary").all()
    assert result.iloc[70:75].status.tolist() == ["spike", "spike", "sustained", "sustained", "ordinary"]
    assert result.iloc[70:75].reference_volume.tolist() == [2.5] * 5
    assert result.iloc[70:75].prior_median_volume.tolist() == [2.5, 2.5, 10, 10, 10]
    assert result.iloc[70:75].score.tolist() == [.5, .5, .75, .75, .25]

    data.loc[70:, "volume"] = 10
    level = UnusualVolume(data)
    assert level.iloc[95].status == "sustained" and level.iloc[95].reference_volume == 2.5
    assert level.iloc[96].status == "ordinary" and level.iloc[96].reference_volume == 10


def test_PriceShockAndTimestampGapDoNotAffectVolume():
    """Compare the range shock and cross-session handling to Market Stress."""

    quiet = _Candles(np.full(70, 2.5))
    shock = quiet.copy()
    shock.loc[64, "high"] = 300
    quiet_result = UnusualVolume(quiet)
    pd.testing.assert_frame_equal(UnusualVolume(shock), quiet_result)
    stress, stressed = MarketStress(quiet), MarketStress(shock)
    assert stress.iloc[64].activity_ratio == stressed.iloc[64].activity_ratio == 1
    assert stressed.iloc[64].volatility_ratio > stress.iloc[64].volatility_ratio
    assert stressed.iloc[64].score > stress.iloc[64].score == quiet_result.iloc[64].score

    shock.loc[62:, "datetime"] += pd.Timedelta(days=3)
    shifted = UnusualVolume(shock)
    assert shifted.index.tolist() == shock.datetime.tolist()
    pd.testing.assert_frame_equal(shifted.reset_index(drop=True), quiet_result.reset_index(drop=True))


def test_CausalMedianAndScalarBatchParity():
    """Check all ready samples against independent reference slices and scalar inference."""

    random = np.random.default_rng(42)
    data = _Candles(random.choice([0, .25, .75, 1.25, 3.125, 6, 40], 145))
    comparison = UnusualVolume(data)
    changed = data.copy()
    changed.loc[96, "volume"] = 4_000_000.0
    pd.testing.assert_frame_equal(UnusualVolume(changed).iloc[:96], comparison.iloc[:96])
    pd.testing.assert_frame_equal(UnusualVolume(data.iloc[:96]), comparison.iloc[:96])

    for row in range(51, len(data)):
        current = comparison.iloc[row]
        reference = sorted(data.iloc[row - 51:row].volume)[25]
        prior = sorted(data.iloc[row - 3:row].volume)[1]
        oracle = DiagnoseUnusualVolume(data.iloc[row].volume, reference, prior)
        assert current.reference_volume == reference and current.prior_median_volume == prior
        assert current.status == oracle.status
        assert current.volume_ratio == oracle.volume_ratio and current.prior_activity_ratio == oracle.prior_activity_ratio
        assert current.confirmation_ratio == oracle.confirmation_ratio
        assert current.score == pytest.approx(oracle.score, rel=0, abs=1e-9)


def test_ExplicitUnavailableStatesAndExtremeFiniteValues():
    """Keep zero reference, warm-up and overflow distinguishable with raw inputs."""

    zero = UnusualVolume(_Candles([0] * 51 + [9.5]))
    assert zero.iloc[0].status == "warm-up"
    assert zero.iloc[-1].status == "zero-reference" and zero.iloc[-1].volume == 9.5
    assert np.isnan(zero.iloc[-1].score) and np.isnan(zero.iloc[-1].volume_ratio)
    assert UnusualVolume(_Candles([])).empty
    assert UnusualVolume(_Candles([7])).iloc[0].status == "warm-up"

    maximum = np.finfo(float).max
    minimum = np.nextafter(0., 1.)
    extremes = UnusualVolume(_Candles([minimum] * 51 + [maximum]))
    scalar = DiagnoseUnusualVolume(maximum, minimum, minimum)
    assert extremes.iloc[-1].status == scalar.status == "ratio-overflow"
    assert extremes.iloc[-1].volume == scalar.volume == maximum
    assert extremes.iloc[-1].reference_volume == scalar.reference_volume == minimum
    assert extremes.iloc[-1].prior_activity_ratio == scalar.prior_activity_ratio == 1
    assert np.isnan(extremes.iloc[-1].score) and scalar.score is None and scalar.volume_ratio is None
    assert json.dumps(scalar.ToDict(), allow_nan=False)
    assert UnusualVolume(_Candles([maximum] * 52)).iloc[-1].volume_ratio == 1
