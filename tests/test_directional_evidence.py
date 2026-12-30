"""Verify an explanation of quiet, balanced and opposing directional inputs."""

import numpy as np
import pandas as pd
import pytest

from pricegenerator.directional_evidence import DirectionalEvidence
from pricegenerator.fuzzy_diagnostics import DirectionalPressure


def _Candles(closes, opens=None):
    """Create coherent OHLCV bars, optionally with deliberate opening gaps."""

    closes = np.asarray(closes, dtype=float)
    opens = np.asarray(opens, dtype=float) if opens is not None else np.r_[closes[:1], closes[:-1]]
    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=len(closes), freq="min", tz="UTC"),
        "open": opens,
        "high": np.maximum(opens, closes),
        "low": np.minimum(opens, closes),
        "close": closes,
        "volume": 2.5,
    })


def test_QuietBalancedAndOpposingWindows():
    """Separate three zero-centroid cases without treating repeated moves as two votes."""

    quiet = _Candles([100, 100, 100, 100, 100])
    balanced = _Candles([100, 101, 100, 101, 100])
    opposed = _Candles([100, 100, 100, 100, 105], [100, 100, 100, 100, 110])
    opposed.loc[4, "datetime"] += pd.Timedelta(days=3)
    steady = _Candles([100, 101, 102, 103, 104])
    partial = _Candles([100, 103, 102, 102, 102], [100, 105, 101, 102, 102])
    rows = pd.DataFrame(DirectionalEvidence(data, observation_window=4).iloc[-1].to_dict()
                        for data in (quiet, balanced, opposed, steady, partial))
    assert rows.path_efficiency.tolist() == [0, 0, 1, 1, .5]
    assert rows.body_balance.tolist() == [0, 0, -1, 1, -1 / 3]
    assert rows.opposition.tolist() == [0, 0, 1, 0, 1 / 3]
    assert rows.same_move_origins.tolist() == [True, True, False, True, False]
    assert rows.path_has_movement.tolist() == rows.body_has_movement.tolist() == [False, True, True, True, True]


def test_PreserveExistingBullsBearsAndWindowAlignment():
    """Check the same inputs and explain equal scalar pressure on three distinct paths."""

    pytest.importorskip("fuzzyroutines")
    cases = (
        _Candles([100, 100, 100, 100, 100]),
        _Candles([100, 101, 100, 101, 100]),
        _Candles([100, 100, 100, 100, 105], [100, 100, 100, 100, 110]),
    )
    for data in cases:
        raw = DirectionalEvidence(data, observation_window=4)
        published = DirectionalPressure(data, observation_window=4)
        pd.testing.assert_frame_equal(raw[["path_efficiency", "body_balance"]], published[["path_efficiency", "body_balance"]])
        assert published.iloc[-1].score == 0

    extended = _Candles([100, 101, 102, 103, 104, 100, 95, 110, 108])
    result = DirectionalEvidence(extended, observation_window=4)
    pd.testing.assert_frame_equal(DirectionalEvidence(extended.iloc[:6], observation_window=4), result.iloc[:6])
    changed = extended.copy()
    changed.loc[6:, ["open", "high", "low", "close"]] *= 3
    pd.testing.assert_frame_equal(DirectionalEvidence(changed, observation_window=4).iloc[:6], result.iloc[:6])


def test_WarmupAndUnrepresentableMovesRemainUnavailable():
    """Disclose partially known evidence where one binary64 subtraction overflows."""

    maximum = np.finfo(float).max
    data = _Candles([maximum, -maximum, 0, 0], [maximum, -maximum, 0, 0])
    result = DirectionalEvidence(data, observation_window=2)
    assert result.iloc[:2].isna().all().all()
    assert pd.isna(result.iloc[2].opposition)
    assert pd.isna(result.iloc[2].path_has_movement)
    assert not result.iloc[2].body_has_movement
    assert not result.iloc[2].same_move_origins
    assert result.iloc[3].path_efficiency == 1 and result.iloc[3].opposition == 0
    assert DirectionalEvidence(_Candles([])).empty
    with pytest.raises(ValueError, match="positive integer"):
        DirectionalEvidence(data, observation_window=True)
