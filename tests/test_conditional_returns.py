"""Verify fixed-reference correlation, exact interval alignment and replay."""

from dataclasses import replace
from datetime import datetime, timezone
import json

import numpy as np
import pandas as pd
import pytest

from pricegenerator.io import WriteCSV
from pricegenerator.scenarios import SessionClockSpec, SessionWindow
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.conditional import EvaluateConditional, ReplayConditional
from pricegenerator.scenarios.evaluation_protocol import FiveYearDailyProtocol
from pricegenerator.scenarios.history import ReadReference


def _Reference(path, closes):
    """Write observed positive prices on a complete synthetic UTC daily grid."""

    closing = np.asarray(closes, dtype=float)
    opening = np.concatenate((closing[:1], closing[:-1]))
    candles = pd.DataFrame({
        "datetime": pd.date_range("2020-01-01", periods=len(closing), freq="D", tz="UTC"),
        "open": opening, "high": np.maximum(opening, closing), "low": np.minimum(opening, closing),
        "close": closing, "volume": np.arange(len(closing), dtype=float) + 10,
    })
    WriteCSV(candles, path)

    return ReadReference(path)


def test_ConditionalTargetUsesEveryFrozenSeedAndRetainsMarginalDistortion(tmp_path):
    """Recover the declared positive target without selecting successful draws."""

    rng = np.random.Generator(np.random.PCG64(284))
    source = _Reference(tmp_path / "synthetic.csv", 100 * np.exp(np.r_[0.0, np.cumsum(rng.normal(.0001, .01, 2048))]))
    original = source.Frame()
    protocol = FiveYearDailyProtocol()
    result = EvaluateConditional(source, protocol)

    assert result.target_correlation == .7
    assert tuple(run.seed for run in result.runs) == protocol.seeds
    assert result.reference_sha256 == source.source_sha256 and result.aligned_reference_fingerprint
    assert len(result.interval_utc_ns) == result.reference_interval_count == result.target_interval_count == 2048
    assert not result.eligible_for_independent_holdout
    assert result.dependence_scope == "conditioned_on_observed_reference_returns"

    for run in result.runs:
        assert run.realized_correlation == pytest.approx(.7, abs=.05)
        assert run.target_error == pytest.approx(run.realized_correlation - .7)
        assert run.marginals.mean == pytest.approx(result.reference_marginals.mean, abs=.0008)
        assert run.marginals.population_stddev == pytest.approx(result.reference_marginals.population_stddev, rel=.10)

    assert len({run.fingerprint for run in result.runs}) == len(protocol.seeds)
    assert result.achieved_quantiles[0] < result.achieved_quantiles[-1]
    assert ReplayConditional(result, source, protocol) == result
    assert json.loads(json.dumps(result.ToDict(), allow_nan=False))["eligible_for_independent_holdout"] is False
    pd.testing.assert_frame_equal(source.Frame(), original)


def test_AlignmentDoesNotJoinReturnsAcrossAMissingTargetSession(tmp_path):
    """Match both interval endpoints and exclude the bridge over an unmatched day."""

    reference = _Reference(tmp_path / "daily.csv", [100, 103, 99, 105, 107, 101, 109, 112])
    utc = timezone.utc
    clock = ScenarioClock(SessionClockSpec((
        SessionWindow(datetime(2020, 1, 1, tzinfo=utc), datetime(2020, 1, 4, tzinfo=utc)),
        SessionWindow(datetime(2020, 1, 5, tzinfo=utc), datetime(2020, 1, 9, tzinfo=utc)),
    ), timeframe_seconds=86400), 7)
    protocol = FiveYearDailyProtocol()
    result = EvaluateConditional(reference, protocol, target_clock=clock, minimum_pairs=3)

    starts = [pd.Timestamp(start, unit="ns", tz="UTC").day for start, _ in result.interval_utc_ns]
    ends = [pd.Timestamp(stop, unit="ns", tz="UTC").day for _, stop in result.interval_utc_ns]
    assert list(zip(starts, ends, strict=True)) == [(1, 2), (2, 3), (5, 6), (6, 7), (7, 8)]
    assert result.reference_interval_count == 7 and result.target_interval_count == 6
    assert ReplayConditional(result, reference, protocol, target_clock=clock) == result

    with pytest.raises(ValueError, match="calendar, streams or returns"):
        ReplayConditional(result, reference, protocol)


def test_DegenerateAndNonoverlappingReturnsFailExplicitly(tmp_path):
    """Reject zero variance and too few matched consecutive returns."""

    protocol = FiveYearDailyProtocol()
    constant = _Reference(tmp_path / "constant.csv", [100] * 40)

    with pytest.raises(ValueError, match="zero variance"):
        EvaluateConditional(constant, protocol)

    changing = _Reference(tmp_path / "six.csv", [100, 102, 99, 108, 111, 110])
    other = ScenarioClock(SessionClockSpec((
        SessionWindow(datetime(2020, 2, 1, tzinfo=timezone.utc), datetime(2020, 2, 7, tzinfo=timezone.utc)),
    ), timeframe_seconds=86400), 6)

    with pytest.raises(ValueError, match="aligned consecutive return intervals"):
        EvaluateConditional(changing, protocol, target_clock=other, minimum_pairs=2)


def test_ChangedReferenceAndRecordedPathCannotBeReplayed(tmp_path):
    """Fail closed on changed source bytes, frozen seeds or output identity."""

    source = _Reference(tmp_path / "train.csv", [100, 103, 97, 105, 102, 110])
    protocol = FiveYearDailyProtocol()
    evidence = EvaluateConditional(source, protocol, minimum_pairs=3)
    changed = _Reference(tmp_path / "different.csv", [100, 103, 98, 105, 102, 110])
    revised = replace(protocol, seeds=(*protocol.seeds, 46))

    with pytest.raises(ValueError, match="exact recorded reference"):
        ReplayConditional(evidence, changed, protocol)

    with pytest.raises(ValueError, match="frozen protocol"):
        ReplayConditional(evidence, source, revised)

    tampered = replace(evidence, runs=(replace(evidence.runs[0], fingerprint="0" * 64), *evidence.runs[1:]))

    with pytest.raises(ValueError, match="calendar, streams or returns"):
        ReplayConditional(tampered, source, protocol)


@pytest.mark.parametrize("factor", [2.0, 3.0, .5, .25])
def test_GeometricPricesCannotSupplyCorrelation(tmp_path, factor):
    """A fixed nonzero log return still has zero variance for every aligned pair."""

    reference = _Reference(tmp_path / "geometric.csv", [factor ** index for index in range(32)])

    with pytest.raises(ValueError, match="zero variance"):
        EvaluateConditional(reference, FiveYearDailyProtocol())


@pytest.mark.parametrize("factor", (1.0, 1.5))
@pytest.mark.parametrize("direction", (1, -1))
def test_ExtremeConstantRatioCannotSupplyCorrelation(tmp_path, direction, factor):
    """Reject identical log returns even if their price ratios overflow or underflow."""

    closes = np.ldexp([1.0, factor, factor ** 2], [-1070, -45, 980])[::direction]
    reference = _Reference(tmp_path / "extreme.csv", closes)

    with pytest.raises(ValueError, match="zero variance"):
        EvaluateConditional(reference, FiveYearDailyProtocol(), minimum_pairs=2)


def test_SubnormalThirdsCannotSupplyCorrelation(tmp_path):
    """Reject identical returns even when halving the previous close would round upward."""

    closes = np.ldexp([9.0, 3.0, 1.0], -1074)
    reference = _Reference(tmp_path / "thirds.csv", closes)

    with pytest.raises(ValueError, match="zero variance"):
        EvaluateConditional(reference, FiveYearDailyProtocol(), minimum_pairs=2)
