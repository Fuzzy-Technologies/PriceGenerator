"""Verify the causal directional profile and its real FuzzyRoutines oracle."""

from importlib.metadata import PackageNotFoundError

import numpy as np
import pandas as pd
import pytest

from pricegenerator import fuzzy_diagnostics as diagnostics
from pricegenerator.fuzzy_diagnostics import DirectionalPressure
from pricegenerator.market_data import OHLCVError


@pytest.fixture
def FuzzyBackend():
    """Require the actual scalar inference engine for expected scores."""

    pytest.importorskip("fuzzyroutines")


def Candles(closes, opens=None, *, unit="ns"):
    """Create valid candle geometry with a chosen close path and body direction."""

    closes = np.array(closes, dtype=np.float64)
    opens = np.concatenate((closes[:1], closes[:-1])) if opens is None else np.array(opens, dtype=np.float64)

    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01T05:30:00+05:30", periods=len(closes), freq="h").as_unit(unit),
        "open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
        "close": closes, "volume": 20.0,
    })


@pytest.mark.usefixtures("FuzzyBackend")
@pytest.mark.parametrize("closes, opens, expected", [
    ([100, 101, 102, 103, 104], None, (.75, 1, 1)),
    ([100, 99, 98, 97, 96], None, (-.75, -1, -1)),
    ([100, 101, 100, 99, 100], None, (0, 0, 0)),
    ([100, 100, 100, 100, 100], None, (0, 0, 0)),
    ([100, 101, 102, 103, 104], [100, 102, 103, 104, 105], (0, 1, -1)),
    ([100, 101, 102, 103, 104], [100, 101, 102, 103, 104], (.35, 1, 0)),
    ([100, 100, 100, 100, 100], [100, 101, 101, 101, 101], (-.35, 0, -1)),
])
def test_DirectionalExamplesKeepNeutralAndMixedEvidenceDistinct(closes, opens, expected):
    """Compare the approved rising, falling, sideways, flat and conflicting cases."""

    frame = Candles(closes, opens)
    report = DirectionalPressure(frame, observation_window=4)
    assert list(report) == ["score", "path_efficiency", "body_balance"]
    assert report.iloc[:4].isna().all().all(), "A close path needs a preceding close"
    assert tuple(report.iloc[4]) == pytest.approx(expected, abs=1e-12, rel=0)
    values = diagnostics._PressureValues(frame.open.tolist(), frame.close.tolist(), 4)
    np.testing.assert_array_equal(np.column_stack(values), report.to_numpy())


@pytest.mark.usefixtures("FuzzyBackend")
def test_ApprovedRulesAndBatchCentroidAgreeWithScalarMamdani():
    """Check all crisp rules and compare overlapping sets to real scalar centroids."""

    model, domain = diagnostics._PressureModel()
    path, body = np.meshgrid([-1., 0., 1.], [-1., 0., 1.], indexing="ij")
    expected_rules = [[-.75, -.35, 0], [-.35, 0, .35], [0, .35, .75]]
    np.testing.assert_allclose(diagnostics._PressureCentroid(path.ravel(), body.ravel()).reshape((3, 3)), expected_rules, atol=1e-12, rtol=0)

    grid = np.array([-1, -.98, -.85, -.7, -.51, -.5, -.48, -.35, -.05, 0, .12, .35, .53, .8, 1])
    path, body = (coordinates.ravel() for coordinates in np.meshgrid(grid, grid))
    expected = np.array([model.Evaluate({"path_efficiency": float(first), "body_balance": float(second)}, domain).value
                         for first, second in zip(path, body, strict=True)])
    actual = diagnostics._PressureCentroid(path, body)
    np.testing.assert_allclose(actual, expected, atol=1e-9, rtol=0)
    assert np.all(np.abs(actual) <= 1), "Directional results escaped the native axis"
    symmetric = np.linspace(-1, 1, 101)
    np.testing.assert_array_equal(diagnostics._PressureCentroid(symmetric, -symmetric), np.zeros_like(symmetric))


@pytest.mark.usefixtures("FuzzyBackend")
@pytest.mark.parametrize("unit", ["ns", "us", "s"])
def test_PressureIsCausalAndNormalizesTheUTCIndex(unit):
    """Future edits leave earlier rows exact, including the original UTC times."""

    rng = np.random.default_rng(31)
    closes = 100 + np.cumsum(rng.integers(-4, 5, size=72))
    frame = Candles(closes, closes + rng.integers(-3, 4, size=72), unit=unit)
    before = frame.copy(deep=True)
    complete = DirectionalPressure(frame)
    expected_index = pd.DatetimeIndex(frame.datetime).tz_convert("UTC").as_unit("ns")
    pd.testing.assert_index_equal(complete.index, expected_index)
    pd.testing.assert_frame_equal(frame, before, check_exact=True)
    assert complete.iloc[:10].isna().all().all() and complete.iloc[10:].notna().all().all()
    pd.testing.assert_frame_equal(DirectionalPressure(frame.iloc[:50]), complete.iloc[:50], check_exact=True)
    frame.loc[50:, ["open", "high", "low", "close"]] = 999
    pd.testing.assert_frame_equal(DirectionalPressure(frame).iloc[:50], complete.iloc[:50], check_exact=True)


@pytest.mark.usefixtures("FuzzyBackend")
def test_GapContributesObservedCloseChangeAndKeepsTimestamp():
    """Count observed closes across gaps and measure bodies only within candles."""

    frame = Candles([100, 101, 110, 109], [100, 100, 110, 109])
    regular = DirectionalPressure(frame, observation_window=2)
    frame.loc[2:, "datetime"] += pd.Timedelta(days=3)
    gapped = DirectionalPressure(frame, observation_window=2)
    pd.testing.assert_frame_equal(gapped.reset_index(drop=True), regular.reset_index(drop=True), check_exact=True)
    pd.testing.assert_index_equal(gapped.index, pd.DatetimeIndex(frame.datetime).tz_convert("UTC").as_unit("ns"))
    assert gapped.path_efficiency.iloc[-1] == pytest.approx(8 / 10)
    assert gapped.body_balance.iloc[-1] == 0 and 0 < gapped.score.iloc[-1] < .35


@pytest.mark.usefixtures("FuzzyBackend")
def test_PressureRetainsNanosecondsAndReturnsEmptyOrWarmupResults():
    """Return the original index even when a directional observation is unavailable."""

    frame = Candles([100, 101])
    frame["datetime"] += pd.Timedelta(nanoseconds=789)
    short = DirectionalPressure(frame, observation_window=10 ** 20)
    assert short.index[0].nanosecond == 789 and short.isna().all().all()
    assert DirectionalPressure(frame.iloc[:0]).empty


@pytest.mark.usefixtures("FuzzyBackend")
def test_PressureUsesScaledSumsForExtremeFiniteMoves():
    """Keep ratios finite for overflowing sums of finite moves and subnormal prices."""

    frame = Candles([-1e308, 0, 1e308, 0, -1e308])
    result = DirectionalPressure(frame, observation_window=2)
    np.testing.assert_array_equal(result.iloc[2:].to_numpy(), [[.75, 1, 1], [0, 0, 0], [-.75, -1, -1]])
    tiny = np.finfo(np.float64).smallest_subnormal
    result = DirectionalPressure(Candles([0, tiny, 2 * tiny]), observation_window=2)
    np.testing.assert_array_equal(result.iloc[2].to_numpy(), [.75, 1, 1])


@pytest.mark.usefixtures("FuzzyBackend")
@pytest.mark.parametrize("unavailable", ["path_efficiency", "body_balance"])
def test_UnrepresentableMovesLeaveGapsOnlyInAffectedWindows(unavailable):
    """Isolate overflowing moves and still surface the other valid input."""

    if unavailable == "path_efficiency":
        frame = Candles([0, 1e308, -1e308, -1e308, -1e308, -1e308], [0, 1e308, -1e308, -1e308, -1e308, -1e308])
        available = "body_balance"

    else:
        frame = Candles([0, 0, 1e308, 1e308, 1e308, 1e308], [0, 0, -1e308, 1e308, 1e308, 1e308])
        available = "path_efficiency"

    report = DirectionalPressure(frame, observation_window=2)
    assert report[["score", unavailable]].iloc[2:4].isna().all().all()
    assert report[available].iloc[2:4].notna().all()
    np.testing.assert_array_equal(report.iloc[4:].to_numpy(), np.zeros((2, 3)))


@pytest.mark.parametrize("window", [False, 0, -1, 1.5, "10"])
def test_PressureRejectsInvalidWindowLengths(window):
    """Reject lengths without attempting to resolve the optional backend."""

    with pytest.raises(ValueError, match="observation_window"):
        DirectionalPressure(Candles([0, 1]), observation_window=window)


def test_PressureRejectsInvalidOHLCVBeforeInference():
    """Do not bypass the canonical finite-value contract for public input."""

    frame = Candles([0, 1])
    frame.loc[0, "close"] = np.nan

    with pytest.raises(OHLCVError, match="finite"):
        DirectionalPressure(frame)


def test_PressureRequiresTheOptionalBackend(monkeypatch):
    """Keep the install hint when an otherwise valid runtime lacks the extra."""

    def MissingVersion(_):
        """Simulate absence of the optional distribution in any test environment."""

        raise PackageNotFoundError("fuzzyroutines")

    monkeypatch.setattr(diagnostics, "version", MissingVersion)

    with pytest.raises(ImportError, match=r"pricegenerator\[fuzzy\]|Python 3\.13"):
        DirectionalPressure(Candles([0, 1]))
