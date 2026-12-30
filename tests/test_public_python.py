"""Drive real standalone library scripts in fresh interpreters and temporary directories."""

import argparse
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys
import tempfile


SCRIPTS = Path(__file__).with_name("fixtures") / "public-python"


def Run(directory, *arguments):
    """Run a public module or script without inherited import and coverage overrides."""

    environment = {
        name: value for name, value in os.environ.items()
        if name not in ("PYTHONPATH", "PYTHONHOME") and not name.startswith("COV_CORE_")
    }

    return subprocess.run(
        [sys.executable, "-I", "-X", "utf8", *map(str, arguments)],
        cwd=directory, env=environment, capture_output=True, encoding="utf-8", timeout=30, check=False,
    )


def Check(result):
    """Surface exact stderr when a fresh Python process fails its contract."""

    assert result.returncode == 0 and not result.stderr, result


def PrepareCLI(directory):
    """Materialize the same seed-zero inputs used by the launcher acceptance cases."""

    for engine in ("python", "pcg64"):
        Check(Run(
            directory, "-m", "pricegenerator", "generate", "--rng-engine", engine, "--seed", "0", "--horizon", "7",
            "--start", "2026-01-03T03:00:00+03:00", "--timeframe-seconds", "60", "--chunk-size", "3",
            "--output", f"{engine} café prices.csv",
        ))


def test_StandalonePythonScenarioMatchesBothCliEngines(tmp_path):
    """Prove API CSV, streaming and exact replay through a real script process."""

    PrepareCLI(tmp_path)
    Check(Run(tmp_path, SCRIPTS / "scenario.py"))


def test_StandalonePythonDiagnostics(tmp_path):
    """Exercise the hand oracle, offline chart and small ensemble without a kernel."""

    Check(Run(tmp_path, SCRIPTS / "diagnostics.py"))


def test_StandalonePythonCoreReportsMissingExtra(tmp_path):
    """Check a genuinely missing raster binding and working core SVG recovery."""

    if any(find_spec(name) is not None for name in ("resvg_py", "PIL", "fuzzyroutines", "textual")):
        import pytest

        pytest.skip("requires core-only installation")

    Check(Run(tmp_path, SCRIPTS / "diagnostics.py", "--missing-extra"))


def test_StandalonePythonRejectsChangedCliCandle(tmp_path):
    """Demonstrate the actual script failing on a valid but different CLI candle."""

    PrepareCLI(tmp_path)
    cli = tmp_path / "python café prices.csv"
    header, first, *remaining = cli.read_text(encoding="utf-8").splitlines()
    fields, volume = first.rsplit(",", 1)
    cli.write_text("\n".join((header, f"{fields},{int(volume) + 1}", *remaining, "")), encoding="utf-8")
    result = Run(tmp_path, SCRIPTS / "scenario.py")

    assert result.returncode != 0 and "Candidate CLI CSV differs from the python Python output." in result.stderr, result


def Main():
    """Reuse the source script cases in the existing isolated core artifact install."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-version", required=True)
    options = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="pricegenerator-public-python-") as temporary:
        directory = Path(temporary)
        installed = ("--installed-version", options.installed_version)
        PrepareCLI(directory)
        Check(Run(directory, SCRIPTS / "scenario.py", *installed))
        print("python.standalone-scenario: PASS", flush=True)
        Check(Run(directory, SCRIPTS / "diagnostics.py", *installed))
        print("python.standalone-diagnostics: PASS", flush=True)
        Check(Run(directory, SCRIPTS / "diagnostics.py", *installed, "--missing-extra"))
        print("python.standalone-missing-extra: PASS", flush=True)


if __name__ == "__main__":
    Main()
