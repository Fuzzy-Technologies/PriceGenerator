"""Verify causal chart diagnostics through scalar inference and closed-candle oracles."""

from importlib.metadata import PackageNotFoundError
import json
import re
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from pricegenerator import Chart, CreateManifest, Fingerprint, Generate, GenerationConfig, ReadCSV, Replay, WriteCSV
from pricegenerator import fuzzy_diagnostics
from pricegenerator.fuzzy_diagnostics import DiagnoseRegime, DirectionalPressure, MarketStress


@pytest.fixture
def FuzzyBackend():
    """Use real FuzzyRoutines for scalar and chart integration tests."""

    pytest.importorskip("fuzzyroutines")


def Candles(ranges, volumes):
    """Make deterministic flat-bodied candles with chosen intrabar ranges."""

    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01T00:00:00Z", periods=len(ranges), freq="h"),
        "open": 100.0, "high": 100.0 + np.array(ranges, dtype=float), "low": 100.0,
        "close": 100.0, "volume": volumes,
    })


def StressJSON(path, mode="stress"):
    """Read serialized diagnostics independently of the rendering code."""

    html = path.read_text(encoding="utf-8")
    match = re.search(rf'<script id="chart-{mode}" type="application/json">(.*?)</script>', html)
    assert match is not None, "The HTML omitted the default Stress pane data"

    return json.loads(match.group(1))


@pytest.mark.usefixtures("FuzzyBackend")
def test_RollingWindowsMatchScalarOracleAndKeepUnclippedRatios():
    """Compare selected bars with independent means and scalar trace scores."""

    ranges = np.array([1, 2, 3, 4, 5, 12, 6, 3, 4, 1, 10, 8, 3, 2, 4, 7, 1, 0, 4, 9])
    volumes = np.array([1, 2, 3, 4, 10, 3, 8, 2, 4, 8, 1, 9, 2, 3, 2, 13, 10, 1, 3, 6])
    frame = Candles(ranges, volumes)
    stress = MarketStress(frame, observation_window=2, reference_window=3)
    pd.testing.assert_index_equal(stress.index, pd.DatetimeIndex(frame.datetime).as_unit("ns"))
    assert stress.iloc[:4].isna().all().all(), "Both windows need four preceding closes"

    for index in range(4, len(stress)):
        vol, act = (values[index - 1:index + 1].mean() / values[index - 4:index - 1].mean()
                    for values in (ranges, volumes))
        assert tuple(stress.iloc[index]) == pytest.approx((DiagnoseRegime(vol, act).score, vol, act), abs=1e-9, rel=0)

    assert stress.volatility_ratio.iloc[5] == 8.5 / 3, "The observed ratio was clipped to the inference domain"


@pytest.mark.usefixtures("FuzzyBackend")
def test_BatchCentroidConformsAcrossOverlappingMemberships():
    """Compare envelope integration and real scalar inference across its domain."""

    coordinates = [0, 1, 1.05, 1.2, 1.499, 1.5, 1.51, 1.8, 1.99, 2, 10]
    volatility, activity = np.meshgrid(coordinates, coordinates)
    actual = fuzzy_diagnostics._BatchCentroid(volatility.ravel(), activity.ravel())
    expected = [DiagnoseRegime(vol, act).score for vol, act in zip(volatility.ravel(), activity.ravel())]
    np.testing.assert_allclose(actual, expected, atol=1e-9, rtol=0)
    assert np.all((0 <= actual) & (actual <= 1)), "The aggregate escaped the native scale"


@pytest.mark.usefixtures("FuzzyBackend")
@pytest.mark.parametrize("unit", ["us", "ns"])
def test_StressIsCausalAndIndependentOfTimeSpacing(unit):
    """Replace future bars and preserve observed rows bit for bit."""

    rng = np.random.default_rng(53)
    frame = Candles(rng.integers(0, 30, 100), rng.integers(0, 250, 100))
    frame["datetime"] = frame.datetime.dt.as_unit(unit)
    stress = MarketStress(frame)
    assert stress.iloc[:59].isna().all().all() and stress.iloc[59:].notna().all().all()
    pd.testing.assert_frame_equal(MarketStress(frame.iloc[:80]), stress.iloc[:80], check_exact=True)
    frame.loc[80:, ["high", "volume"]] = 1000
    pd.testing.assert_frame_equal(MarketStress(frame).iloc[:80], stress.iloc[:80], check_exact=True)
    frame.loc[40:, "datetime"] += pd.Timedelta(days=5)
    with_gap = MarketStress(frame.iloc[:80])
    pd.testing.assert_frame_equal(with_gap.reset_index(drop=True), stress.iloc[:80].reset_index(drop=True), check_exact=True)
    pd.testing.assert_index_equal(with_gap.index, pd.DatetimeIndex(frame.datetime.iloc[:80]).as_unit("ns"))


@pytest.mark.usefixtures("FuzzyBackend")
def test_ZeroReferenceAndFlatObservationStayDistinguishable():
    """Retain the independent ratio when the other baseline is zero."""

    frame = Candles([0, 0, 2, 2, 0, 0], [8, 8, 0, 0, 4, 4])
    result = MarketStress(frame, observation_window=2, reference_window=2)
    assert np.isnan(result.score.iloc[3]) and np.isnan(result.volatility_ratio.iloc[3])
    assert result.activity_ratio.iloc[3] == 0, "A measured zero is available against a positive reference"
    assert np.isnan(result.score.iloc[5]) and np.isnan(result.activity_ratio.iloc[5])
    assert result.volatility_ratio.iloc[5] == 0, "A flat observation is available against a positive reference"

    positive = Candles([2, 2, 0, 0], [4, 4, 0, 0])
    flat = MarketStress(positive, observation_window=2, reference_window=2).iloc[-1]
    assert tuple(flat) == pytest.approx((0.25, 0, 0)), "A calm measurement must not become unavailable"
    assert MarketStress(positive).isna().all().all(), "Short history should remain an aligned gap"
    assert MarketStress(positive.iloc[:0]).empty, "An empty input should retain an empty aligned index"


@pytest.mark.usefixtures("FuzzyBackend")
def test_ExtremeFiniteVolumesAndUnavailableRangeDoNotPolluteLaterRows():
    """Handle overflow in a window independently from subsequent candles."""

    frame = Candles([2] * 10, [1e308] * 4 + [1] * 6)
    frame.loc[4, ["low", "high"]] = [-1e308, 1e308]
    result = MarketStress(frame, observation_window=2, reference_window=2)
    assert result.iloc[3].activity_ratio == 1, "Mean volume is representable despite an overflowing sum"
    assert result.iloc[4:8].score.isna().all(), "A nonfinite range affects all overlapping windows"
    assert result.iloc[8].score == 0.25, "Independent windows must recover from numerical gaps"


@pytest.mark.parametrize("options", [{"observation_window": True}, {"reference_window": 0}, {"reference_window": 2.5}])
def test_RejectInvalidWindows(options):
    """Reject invalid lengths ahead of optional backend resolution."""

    with pytest.raises(ValueError, match="positive integer"):
        MarketStress(Candles([2], [4]), **options)


@pytest.mark.usefixtures("FuzzyBackend")
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_StandardChartKeepsGeneratedAndImportedDiagnosticsIdentical(tmp_path, theme):
    """Exercise chart APIs, all-panel HTML, CSV round-trip and manifest replay."""

    config = GenerationConfig(seed=42, horizon=128)
    generated = Generate(config)
    manifest = CreateManifest(config, generated)
    imported = tmp_path / "prices.csv"
    direct = tmp_path / "direct.html"
    from_csv = tmp_path / "imported.html"
    WriteCSV(generated, imported)
    Chart(generated, direct, theme=theme, analysis=True, view=False)
    Chart(ReadCSV(imported), from_csv, theme=theme, view=False)
    payload = StressJSON(direct)
    assert payload == StressJSON(from_csv), "Imported and generated bars must use the same Stress computation"
    assert payload[:59] == [[None] * 3] * 59, "Warm-up must serialize as JSON null"
    np.testing.assert_array_equal(np.array(payload[59:]), MarketStress(generated).iloc[59:].to_numpy())
    direction = StressJSON(direct, "pressure")
    assert direction == StressJSON(from_csv, "pressure"), "Directional inputs changed after importing OHLCV"
    assert direction[:10] == [[None] * 3] * 10, "Directional warm-up requires a previous close"
    np.testing.assert_array_equal(np.array(direction[10:]), DirectionalPressure(generated).iloc[10:].to_numpy())
    page = direct.read_text(encoding="utf-8")
    assert 'data-action="stress" aria-pressed="true" aria-controls="chart"' in page
    assert 'data-action="pressure" aria-pressed="false" aria-controls="chart"' in page
    assert Fingerprint(generated) == Fingerprint(Replay(manifest)) == manifest["fingerprint"]
    assert CreateManifest(config, generated) == manifest


@pytest.mark.usefixtures("FuzzyBackend")
def test_StandardCLIEnablesStressWithoutAnalysisFlag(tmp_path):
    """Launch the same command that a user runs against a candle CSV."""

    source = tmp_path / "prices.csv"
    output = tmp_path / "chart.html"
    WriteCSV(Candles([2] * 60, [4] * 60), source)
    result = subprocess.run([sys.executable, "-m", "pricegenerator", "chart", str(source), "--output", str(output),
                             "--no-view"], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert StressJSON(output)[-1] == [0.25, 1, 1]
    assert StressJSON(output, "pressure")[-1] == pytest.approx([0, 0, 0], abs=1e-12)


def test_CoreOnlyChartOffersADiscoverableOfflineInstallHint(tmp_path, monkeypatch):
    """The standard chart continues when fuzzy package metadata is absent."""

    def MissingVersion(_):
        """Make the optional distribution unavailable in an extras-enabled environment."""

        raise PackageNotFoundError("fuzzyroutines")

    monkeypatch.setattr(fuzzy_diagnostics, "version", MissingVersion)
    output = Chart(Candles([2], [4]), tmp_path / "core.html", view=False)
    html = output.read_text(encoding="utf-8")
    assert '<summary>Fuzzy Market Stress unavailable</summary>' in html
    assert "python -m pip install 'pricegenerator[fuzzy]'" in html
    assert 'id="chart-stress"' not in html, "Core-only charts must render without a Stress pane"
    assert 'id="chart-pressure"' not in html and '>Bulls/Bears</button>' not in html, "Unavailable controls must stay hidden"
