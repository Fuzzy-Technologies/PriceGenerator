"""Fill gaps in functional CLI evidence using a two-candle CSV oracle."""

from importlib.util import find_spec
import json
import os
import re
import subprocess
import sys
from xml.etree import ElementTree

import pytest


CANDLES = (
    "datetime,open,high,low,close,volume\n"
    "2026-01-01T00:00:00Z,100,105,95,100,10\n"
    "2026-01-01T01:00:00Z,100,101,70,75,20\n"
)
OPTIONAL = ("PIL", "resvg_py", "fuzzyroutines", "textual", "textual_image", "IPython", "notebook")


@pytest.fixture
def candle_csv(tmp_path):
    """Write the hand-calculated input outside the checkout."""

    path = tmp_path / "café candles.csv"
    path.write_text(CANDLES, encoding="utf-8")

    return path


def RunCLI(directory, *arguments):
    """Use the public module launcher without checkout import overrides."""

    # The installed wheel is a second copy of the package, outside the source coverage run.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("COV_CORE_")}

    return subprocess.run(
        [sys.executable, "-I", "-m", "pricegenerator", *arguments],
        cwd=directory, env=environment, capture_output=True, encoding="utf-8", timeout=30, check=False,
    )


def test_AnalysisAndOfflineChartFromCSV(candle_csv):
    """Inspect saved analysis and the actual embedded candle payload."""

    directory = candle_csv.parent
    analysis = directory / "analysis.json"
    result = RunCLI(directory, "analyze", candle_csv.name, "--acf-lags", "1", "--output", analysis.name)

    assert result.returncode == 0 and not result.stdout and not result.stderr, result
    report = json.loads(analysis.read_text(encoding="utf-8"))
    assert report["candle_count"] == 2 and report["cadence_regular"], "Two hourly candles must keep their cadence."
    assert report["maximum_drawdown"]["value"] == .25, "The close fell from 100 to 75."
    assert report["simple_returns"] == [None, -.25], "Only the second candle has a close-to-close return."
    assert len(report["return_acf"]) == 1, "The report ignored the requested ACF lag count."

    chart = directory / "offline chart.html"
    result = RunCLI(directory, "chart", candle_csv.name, "--no-view", "--output", chart.name)
    assert result.returncode == 0 and not result.stdout and not result.stderr, result
    html = chart.read_text(encoding="utf-8")
    payload = re.search(r'<script id="chart-spec" type="application/json">(.*?)</script>', html)
    assert payload and "PriceGeneratorView.Mount" in html, "The saved chart lost its local payload or runtime."
    assert json.loads(payload[1])["candles"] == [
        {"datetime": "2026-01-01T00:00:00.000Z", "open": 100, "high": 105, "low": 95, "close": 100, "volume": 10},
        {"datetime": "2026-01-01T01:00:00.000Z", "open": 100, "high": 101, "low": 70, "close": 75, "volume": 20},
    ], "The chart altered the source timestamp or OHLCV values."


@pytest.mark.skipif(any(find_spec(module) is not None for module in OPTIONAL), reason="requires core-only installation")
def test_CoreInstallExplainsMissingRasterExtra(candle_csv):
    """Verify a real core-only import boundary and recover using the supported SVG format."""

    directory = candle_csv.parent
    result = RunCLI(directory, "chart", candle_csv.name, "--no-view", "--output", "missing.png")

    assert result.returncode == 2 and not result.stdout, result
    assert "pricegenerator[export]" in result.stderr, "The error must name the extra the user can install."
    assert set(directory.iterdir()) == {candle_csv}, "The failed export left an output or staging file."

    result = RunCLI(directory, "chart", candle_csv.name, "--no-view", "--output", "recovered.svg")

    assert result.returncode == 0 and not result.stdout and not result.stderr, result
    svg = ElementTree.parse(directory / "recovered.svg")
    candles = svg.findall(".//{http://www.w3.org/2000/svg}g[@data-candle-index]")
    assert len(candles) == 2, "Core SVG recovery did not render both candles."
    assert candle_csv.read_text(encoding="utf-8") == CANDLES, "Export changed the source candles."
