"""Verify joint factor signs, stable instrument streams and exact alignment."""

from dataclasses import replace
from datetime import datetime, timezone
import json

import numpy as np
import pandas as pd
import pytest

from pricegenerator.scenarios import RegularClockSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.evaluation_protocol import FiveYearDailyProtocol
from pricegenerator.scenarios.joint import EvaluateJointPair, JointInstrument, ReplayJointPair


def _Pair(horizon=2049):
    """Use distinct marginal controls on a shared UTC schedule."""

    clock = ScenarioClock(RegularClockSpec(datetime(2020, 1, 1, tzinfo=timezone.utc), 86400), horizon)

    return (
        JointInstrument(instrument_id="SYNTH-A", clock=clock, drift=.0003, volatility=.012),
        JointInstrument(instrument_id="SYNTH-B", clock=clock, drift=-.0002, volatility=.018),
    )


@pytest.mark.parametrize("target", [-.65, 0, .7])
def test_JointFactorTargetsPreserveMarginalsAcrossFrozenSeeds(target):
    """Recover negative, zero and positive dependence without selecting paths."""

    protocol = FiveYearDailyProtocol()
    instruments = _Pair()
    result = EvaluateJointPair(instruments, protocol, target_correlation=target)
    permuted = EvaluateJointPair(instruments[::-1], protocol, target_correlation=target)

    assert result == permuted == ReplayJointPair(result, instruments[::-1], protocol)
    assert result.scope == "experimental_joint_simulation"
    assert tuple(run.seed for run in result.runs) == protocol.seeds
    assert len(result.paired_intervals_utc_ns) == 2048
    assert tuple(instrument.instrument_id for instrument in result.instruments) == ("SYNTH-A", "SYNTH-B")
    assert result.realized_correlation_quantiles[0] < result.realized_correlation_quantiles[-1]

    for run in result.runs:
        assert run.realized_correlation == pytest.approx(target, abs=.065)
        assert run.target_error == pytest.approx(run.realized_correlation - target)
        assert run.paths[0].fingerprint != run.paths[1].fingerprint

        for path, design in zip(run.paths, result.instruments, strict=True):
            assert path.mean == pytest.approx(design.drift, abs=.0011)
            assert path.population_stddev == pytest.approx(design.volatility, rel=.075)
            assert path.quantiles == pytest.approx(design.expected_quantiles, abs=.0028)

    assert json.loads(json.dumps(result.ToDict(), allow_nan=False))["scope"] == "experimental_joint_simulation"


def test_MissingSessionsPairOnlyExactlyMatchingReturnIntervals():
    """Exclude the spurious bridge over an unmatched day on one instrument."""

    first, second = _Pair(8)
    utc = timezone.utc
    shorter = ScenarioClock(SessionClockSpec((
        SessionWindow(datetime(2020, 1, 1, tzinfo=utc), datetime(2020, 1, 4, tzinfo=utc)),
        SessionWindow(datetime(2020, 1, 5, tzinfo=utc), datetime(2020, 1, 9, tzinfo=utc)),
    ), timeframe_seconds=86400), 7)
    pair = first, replace(second, clock=shorter)
    protocol = FiveYearDailyProtocol()
    result = EvaluateJointPair(pair, protocol, target_correlation=.7, minimum_pairs=3)

    starts = [pd.Timestamp(start, unit="ns", tz="UTC").day for start, _ in result.paired_intervals_utc_ns]
    ends = [pd.Timestamp(stop, unit="ns", tz="UTC").day for _, stop in result.paired_intervals_utc_ns]
    assert list(zip(starts, ends, strict=True)) == [(1, 2), (2, 3), (5, 6), (6, 7), (7, 8)]
    assert [len(design.intervals_utc_ns) for design in result.instruments] == [7, 6]

    for run in result.runs:
        by_interval = [dict(zip(design.intervals_utc_ns, path.log_returns, strict=True))
                       for design, path in zip(result.instruments, run.paths, strict=True)]
        matched = [[lookup[interval] for interval in result.paired_intervals_utc_ns] for lookup in by_interval]
        assert run.realized_correlation == pytest.approx(np.corrcoef(*matched)[0, 1])

    assert ReplayJointPair(result, pair, protocol) == result

    with pytest.raises(ValueError, match="calendars, streams or returns"):
        ReplayJointPair(result, (first, second), protocol)


def test_DegenerateOrInsufficientlyMatchedPairsAreRejected():
    """Reject missing temporal alignment and degenerate marginal variance."""

    first, second = _Pair(40)
    protocol = FiveYearDailyProtocol()
    different = ScenarioClock(RegularClockSpec(datetime(2021, 1, 1, tzinfo=timezone.utc), 86400), 40)

    with pytest.raises(ValueError, match="synchronized consecutive return intervals"):
        EvaluateJointPair((first, replace(second, clock=different)), protocol, target_correlation=0)

    with pytest.raises(ValueError, match="strictly positive"):
        replace(first, volatility=0)

    with pytest.raises(ValueError, match="distinct stable identifiers"):
        EvaluateJointPair((first, replace(second, instrument_id=first.instrument_id)), protocol, target_correlation=.7)

    precision_loss = replace(first, drift=1.0, volatility=1e-300)

    with pytest.raises(ValueError, match="undefined synchronized correlation"):
        EvaluateJointPair((precision_loss, second), protocol, target_correlation=.7)


def test_RecordedTargetAndStreamsCannotBeSilentlyChanged():
    """Check that replay rejects edited parameters or recorded return fingerprints."""

    instruments = _Pair(40)
    protocol = FiveYearDailyProtocol()
    original = EvaluateJointPair(instruments, protocol, target_correlation=.7)
    changed_path = replace(original.runs[0].paths[0], fingerprint="0" * 64)
    changed_run = replace(original.runs[0], paths=(changed_path, original.runs[0].paths[1]))

    with pytest.raises(ValueError, match="calendars, streams or returns"):
        ReplayJointPair(replace(original, runs=(changed_run, *original.runs[1:])), instruments, protocol)

    with pytest.raises(ValueError, match="calendars, streams or returns"):
        ReplayJointPair(replace(original, target_correlation=-.7), instruments, protocol)
