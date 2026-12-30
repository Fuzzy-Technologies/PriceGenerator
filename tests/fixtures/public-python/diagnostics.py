"""Inspect analysis, indicators, comparison, ensembles and charts as a library user."""

import argparse
from importlib.metadata import version
from importlib.util import find_spec
import json
import math
from pathlib import Path
import re
import sys

import pandas as pd

import pricegenerator
from pricegenerator import Analyze, Chart, GenerationConfig, Indicators
from pricegenerator.evaluation import Compare
from pricegenerator.monte_carlo import CreateEnsembleManifest, ReplayEnsemble, RunEnsemble


def Observations():
    """Create rising hourly closes followed by a known 50 percent drawdown."""

    close = list(range(1, 61)) + [30, 31, 32, 33]

    return pd.DataFrame({
        "datetime": pd.date_range("2026-02-01T00:00:00Z", periods=len(close), freq="h"),
        "open": close, "high": [value + 1 for value in close], "low": [value - .25 for value in close],
        "close": close, "volume": 10,
    })


def CheckDiagnostics():
    """Verify independent formula expectations and the actual saved HTML payload."""

    candles = Observations()
    original = candles.copy(deep=True)
    stats = Analyze(candles, acf_lags=1)
    assert stats.candle_count == 64 and stats.cadence_regular and stats.path.elapsed_seconds == 63 * 3600
    assert stats.maximum_drawdown.value == .5 and stats.simple_returns[60] == -.5

    indicators = {item.key: item for item in Indicators(candles).series}
    assert all(len(item.values) == 64 for item in indicators.values()), "Indicator series lost candle alignment."
    sma50 = indicators["sma50"].values
    assert sma50[:49] == (None,) * 49 and math.isclose(sma50[49], 25.5) and math.isclose(sma50[50], 26.5)

    comparison = Compare(candles, candles.assign(volume=25), tolerances={"volume_mean": 1})
    metrics = {item.name: item for item in comparison.metrics}
    volume = metrics["volume_mean"]
    assert volume.reference == 10 and volume.synthetic == 25 and volume.within_tolerance is False
    assert metrics["maximum_drawdown"].reference == metrics["maximum_drawdown"].synthetic == .5

    config = GenerationConfig(seed=0, horizon=3, initial_price=100, drift=0, volatility=0, shock_probability=0)
    ensemble = RunEnsemble(config, path_count=3)
    assert ensemble.path_count == 3 and ensemble.quantile_levels == (.05, .5, .95)
    assert all(math.isclose(value, 100, abs_tol=1e-12) for row in ensemble.close_quantiles for value in row)
    assert ensemble.maximum_drawdowns == (0, 0, 0)
    manifest = json.loads(json.dumps(CreateEnsembleManifest(ensemble), allow_nan=False))
    assert ReplayEnsemble(manifest) == ensemble, "The small ensemble did not replay exactly."

    path = Chart(candles, "offline analysis.html", view=False, analysis=True)
    html = path.read_text(encoding="utf-8")
    payload = re.search(r'<script id="chart-spec" type="application/json">(.*?)</script>', html)
    assert payload and "PriceGeneratorView.Mount" in html, "The chart lost its local data or runtime."
    data = json.loads(payload[1])
    assert len(data["candles"]) == 64
    assert data["candles"][0]["datetime"] == "2026-02-01T00:00:00.000Z"
    assert data["candles"][-1]["datetime"] == "2026-02-03T15:00:00.000Z"
    assert data["candles"][60]["close"] == 30
    saved_sma = next(series["values"] for series in data["series"] if series["key"] == "sma50")
    assert tuple(saved_sma) == sma50, "Saved indicator values differ from the aligned report."
    pd.testing.assert_frame_equal(candles, original, check_exact=True)


def CheckCoreExtra():
    """Use a genuinely core-only installation, then recover with built-in SVG."""

    assert all(find_spec(name) is None for name in ("resvg_py", "PIL", "fuzzyroutines", "textual")), "Expected real optional backends to be absent."
    candles = Observations()
    output = Path("requires export.png")

    try:
        Chart(candles, output, view=False)

    except ImportError as error:
        assert "pricegenerator[export]" in str(error), "The error must name the missing extra."

    else:
        raise AssertionError("Core-only PNG export unexpectedly succeeded.")

    assert not output.exists(), "A failed raster export left a partial file."
    fallback = Chart(candles, "recovered.svg", view=False)
    assert 'data-candle-index="63"' in fallback.read_text(encoding="utf-8"), "The core SVG did not preserve the last candle."


def Main():
    """Use public imports from the isolated interpreter under test."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-version")
    parser.add_argument("--missing-extra", action="store_true")
    options = parser.parse_args()
    installed = version("pricegenerator")
    assert installed == pricegenerator.__version__, "Distribution and public runtime versions differ."

    if options.installed_version is not None:
        assert installed == options.installed_version, "The script imported a different candidate version."
        assert Path(pricegenerator.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), "Import escaped the installed environment."

    if options.missing_extra:
        CheckCoreExtra()

    else:
        CheckDiagnostics()


if __name__ == "__main__":
    Main()
