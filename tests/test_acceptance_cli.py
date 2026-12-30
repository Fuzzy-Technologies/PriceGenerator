"""Reuse the release launcher probes through ordinary pytest discovery."""

from importlib.util import find_spec
from pathlib import Path
import runpy
from xml.etree import ElementTree

import pytest


OPTIONAL = ("PIL", "resvg_py", "fuzzyroutines", "textual", "textual_image", "IPython", "notebook")


@pytest.fixture(scope="module")
def launcher_checks():
    """Load the standalone driver without adding the checkout to the import path."""

    return runpy.run_path(str(Path(__file__).with_name("cli_acceptance.py")))


def test_ConsoleAndModuleScenarioWithRecovery(tmp_path, launcher_checks):
    """Run both engines through both launchers and protect real files on failure."""

    launcher_checks["CheckScenario"](tmp_path)


def test_AnalysisAndOfflineChartFromCSV(tmp_path, launcher_checks):
    """Inspect saved analysis, comparison and the actual embedded candle payload."""

    launcher_checks["CheckReports"](tmp_path)


def test_ConsoleAndModuleEnsemble(tmp_path, launcher_checks):
    """Verify installed-style parallel console generation and serial module replay."""

    launcher_checks["CheckEnsemble"](tmp_path)


@pytest.mark.skipif(any(find_spec(module) is not None for module in OPTIONAL), reason="requires core-only installation")
def test_CoreInstallExplainsMissingRasterExtra(tmp_path, launcher_checks):
    """Verify a real core-only import boundary and recover using the supported SVG format."""

    candle_csv = launcher_checks["WriteFixture"](tmp_path)
    result = launcher_checks["RunCLI"](tmp_path, "chart", candle_csv.name, "--no-view", "--output", "missing.png")

    assert result.returncode == 2 and not result.stdout, result
    assert "pricegenerator[export]" in result.stderr, "The error must name the extra the user can install."
    assert set(tmp_path.iterdir()) == {candle_csv}, "The failed export left an output or staging file."

    launcher_checks["Success"](tmp_path, "chart", candle_csv.name, "--no-view", "--output", "recovered.svg")

    svg = ElementTree.parse(tmp_path / "recovered.svg")
    candles = svg.findall(".//{http://www.w3.org/2000/svg}g[@data-candle-index]")
    assert len(candles) == 2, "Core SVG recovery did not render both candles."
    assert candle_csv.read_text(encoding="utf-8") == launcher_checks["CANDLES"], "Export changed the source candles."
