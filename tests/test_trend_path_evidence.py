"""Verify the independently usable price-path inputs to trend research."""

import numpy as np
import pandas as pd
import pytest

from pricegenerator.fuzzy_diagnostics import DirectionalPressure
from pricegenerator.trend_diagnostics import TrendPathEvidence


def _Candles(closes):
    """Make valid candles with opens equal to the preceding close."""

    closes = np.asarray(closes, dtype=float)
    opens = np.r_[closes[:1], closes[:-1]]
    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=len(closes), freq="min", tz="UTC"),
        "open": opens,
        "high": np.maximum(opens, closes),
        "low": np.minimum(opens, closes),
        "close": closes,
        "volume": 2.5,
    })


@pytest.mark.parametrize(
    "increments, short, long",
    (
        ([1] * 30, 1, 1),
        ([-1] * 30, 1, 1),
        ([3, -1] * 15, .5, .5),
        ([1] * 15 + [-1] * 15, 1, 0),
        ([0] * 24 + [30] + [0] * 5, 1, 1),
        ([0] * 30, 0, 0),
    ),
)
def test_CompareHandComputedClosePaths(increments, short, long):
    """Compare equal endpoints, reversals, jump and flat against simple budgets."""

    closes = 100 + np.r_[0, np.cumsum(increments)]
    evidence = TrendPathEvidence(_Candles(closes))
    assert evidence.iloc[-1].tolist() == [short, long]
    pd.testing.assert_frame_equal(TrendPathEvidence(_Candles(200 - closes)), evidence)


def test_PricePathCannotDistinguishTheSingleJump():
    """Density of motion is absent from both close efficiency and signed pressure."""

    pytest.importorskip("fuzzyroutines")
    steady = _Candles(np.arange(100, 131))
    jump = _Candles([100] * 25 + [130] * 6)
    for data in (steady, jump):
        pressure = DirectionalPressure(data).iloc[-1]
        assert abs(pressure.score) == pytest.approx(.75, abs=1e-12, rel=0)
        assert pressure.path_efficiency == pressure.body_balance == 1
        assert TrendPathEvidence(data).iloc[-1].tolist() == [1, 1]


def test_CausalWindowAlignmentAndGaps():
    """Use one change per observed bar, including at a session boundary."""

    data = _Candles([100, 102, 105, 101, 103, 106, 109, 110, 108])
    data.loc[3:, "datetime"] += pd.Timedelta(days=3)
    result = TrendPathEvidence(data, short_window=2, long_window=4)
    assert result.index.tolist() == data.datetime.tolist()
    assert result.short_efficiency.iloc[:2].isna().all()
    assert result.long_efficiency.iloc[:4].isna().all()
    assert result.short_efficiency.iloc[3] == pytest.approx(1 / 7)
    assert result.long_efficiency.iloc[4] == pytest.approx(3 / 11)
    assert result.short_efficiency.iloc[4] == pytest.approx(1 / 3)

    shifted = data.copy()
    shifted.loc[:, "open"] = shifted.close
    pd.testing.assert_frame_equal(TrendPathEvidence(shifted, short_window=2, long_window=4), result)
    pd.testing.assert_frame_equal(TrendPathEvidence(data.iloc[:6], short_window=2, long_window=4), result.iloc[:6])


def test_ExtremeMoveAffectsOnlyWindowsThatContainIt():
    """Distinguish an unavailable binary64 move from a quiet window."""

    maximum = np.finfo(float).max
    data = _Candles([maximum, -maximum, 0, 1, 2, 3])
    result = TrendPathEvidence(data, short_window=2, long_window=3)
    assert result.short_efficiency.iloc[2:4].isna().tolist() == [True, False]
    assert result.long_efficiency.iloc[3:5].isna().tolist() == [True, False]
    assert result.iloc[-1].tolist() == [1, 1]
    assert TrendPathEvidence(_Candles([])).empty
    assert TrendPathEvidence(_Candles([100, 100])).isna().all().all()


@pytest.mark.parametrize("short, long", [(True, 4), (0, 4), (2, 2), (3, 2), (1, 3.5)])
def test_RejectInvalidWindowPairs(short, long):
    """Require two distinct positive integer window sizes."""

    with pytest.raises(ValueError, match="short_window < long_window"):
        TrendPathEvidence(_Candles([100, 101]), short_window=short, long_window=long)
