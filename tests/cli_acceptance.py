"""Exercise both public PriceGenerator launchers without pytest or checkout imports."""

import argparse
import csv
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from importlib.metadata import distribution
import json
import math
import os
from pathlib import Path
from zipfile import ZipFile
import re
import subprocess
import sys
import tarfile
import tempfile


CANDLES = (
    "datetime,open,high,low,close,volume\n"
    "2026-01-01T00:00:00Z,100,105,95,100,10\n"
    "2026-01-01T01:00:00Z,100,101,70,75,20\n"
)
COLUMNS = ("datetime", "open", "high", "low", "close", "volume")
START = "2026-01-03T03:00:00+03:00"


def ConsolePath():
    """Find the console script beside the interpreter under verification."""

    return Path(sys.executable).with_name("pricegenerator.exe" if os.name == "nt" else "pricegenerator")


def RunCLI(directory, *arguments, console=False):
    """Run one real CLI process in the fixture sandbox under a bounded deadline."""

    environment = {
        name: value for name, value in os.environ.items()
        if name not in ("PYTHONPATH", "PYTHONHOME") and not name.startswith("COV_CORE_")
    }
    environment.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    launcher = [ConsolePath()] if console else [sys.executable, "-I", "-X", "utf8", "-m", "pricegenerator"]

    return subprocess.run(
        [*map(str, launcher), *map(str, arguments)], cwd=directory, env=environment,
        capture_output=True, encoding="utf-8", timeout=30, check=False,
    )


def Success(directory, *arguments, console=False, stdout=False):
    """Require the documented successful status and output channels."""

    result = RunCLI(directory, *arguments, console=console)
    assert result.returncode == 0 and not result.stderr, result

    if stdout:
        assert result.stdout, "A successful reporting command returned an empty stdout stream."

    else:
        assert not result.stdout, result

    return result.stdout


def _Error(directory, arguments, diagnostic, *, console=False):
    """Verify actionable errors leave every prior file and directory entry intact."""

    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    result = RunCLI(directory, *arguments, console=console)

    assert result.returncode == 2 and not result.stdout and diagnostic in result.stderr, result
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files, "A failed command changed outputs or left staging files."


def _CandleRows(path):
    """Validate generated UTC cadence, canonical geometry and actual row count."""

    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        assert tuple(reader.fieldnames) == COLUMNS, "The launcher changed the canonical CSV schema."
        rows = list(reader)

    assert len(rows) == 7, "Generate did not honor the explicit horizon."
    start = datetime(2026, 1, 3, tzinfo=timezone.utc)

    for index, row in enumerate(rows):
        assert row["datetime"].endswith("Z"), "Generate lost the explicit UTC timestamp."
        assert datetime.fromisoformat(row["datetime"]) == start + timedelta(minutes=index), "Candle cadence or UTC start changed."
        opening, high, low, closing, volume = (float(row[field]) for field in COLUMNS[1:])
        assert all(map(math.isfinite, (opening, high, low, closing, volume))), "Generate produced a nonfinite candle."
        assert 0 < low <= min(opening, closing) <= max(opening, closing) <= high, "Generate violated price geometry."
        assert volume >= 1 and volume.is_integer(), "The default whole-count model changed its activity domain."


def CheckScenario(directory):
    """Generate with flags and JSON overrides, replay, validate and recover from bad input."""

    config = directory / "café configuration.json"
    config.write_text(json.dumps({"seed": 12, "horizon": 99, "start": START, "rng_engine": "python"}), encoding="utf-8")
    variants = (
        ("python", "python.random.Random/MT19937", "regime-python-interleaved-v1", True, ("--start", START)),
        ("pcg64", "numpy.PCG64", "regime-pcg64-split-streams-v1", False, ("--config", config.name, "--rng-engine", "pcg64")),
    )
    manifests = []

    for engine, identity, scheme, console, inputs in variants:
        bars = directory / f"{engine} café prices.csv"
        manifest = directory / f"{engine} manifest.json"
        replay = directory / f"{engine} replay.csv"
        Success(directory, "generate", *inputs, "--seed", "0", "--horizon", "7", "--timeframe-seconds", "60",
                "--chunk-size", "3", "--output", bars.name, "--manifest", manifest.name, console=console)
        _CandleRows(bars)
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        assert recorded["rng"] == identity and recorded["draw_scheme"] == scheme, "The manifest misidentified its random stream."
        assert recorded["seed"] == recorded["configuration"]["seed"] == 0, "A launcher lost seed zero or the JSON override."
        assert recorded["configuration"]["rng_engine"] == engine, "The requested engine was not recorded."

        Success(directory, "replay", manifest.name, "--chunk-size", "2", "--output", replay.name, console=not console)
        assert bars.read_bytes() == replay.read_bytes(), "Replay changed the selected engine's CSV."
        output = Success(directory, "validate", replay.name, "--timeframe-seconds", "60", "--no-gaps",
                         console=console, stdout=True)
        assert json.loads(output) == {"rows": 7, "fingerprint": recorded["fingerprint"], "valid": True}, (
            "Validate did not report the manifest's canonical rows and identity."
        )
        manifests.append((manifest, recorded, bars))

    default_manifest, recorded, original = manifests[0]
    assert original.read_bytes() != manifests[1][2].read_bytes(), "The engine override did not change the generated path."
    malformed = directory / "invalid.json"
    malformed.write_text("{", encoding="utf-8")
    _Error(directory, ("generate", "--config", malformed.name, "--output", "partial.csv"),
           "Expecting property name", console=True)
    _Error(directory, ("generate", "--config", config.name, "--output", config.name), "output paths must be distinct")
    _Error(directory, ("generate", "--output", "same.csv", "--manifest", "same.csv"), "output paths must be distinct")

    damaged = directory / "damaged.json"
    damaged.write_text(json.dumps({**recorded, "fingerprint": "0" * 64}), encoding="utf-8")
    protected = directory / "protected.csv"
    protected.write_text("previous complete output\n", encoding="utf-8")
    _Error(directory, ("replay", damaged.name, "--output", protected.name, "--chunk-size", "3"),
           "replayed data fingerprint does not match the manifest")
    Success(directory, "replay", default_manifest.name, "--output", protected.name, console=True)
    assert protected.read_bytes() == original.read_bytes(), "The valid replay did not recover after the failed one."
    versions = {manifest["library_version"] for _, manifest, _ in manifests}
    assert len(versions) == 1, "The console and module launchers used different package versions."

    return versions.pop()


def WriteFixture(directory):
    """Create the hand-calculated candle path without invoking generation code."""

    source = directory / "café candles.csv"
    source.write_text(CANDLES, encoding="utf-8")

    return source


def CheckReports(directory, source=None):
    """Inspect saved analysis, reference comparison and actual offline candles."""

    source = WriteFixture(directory) if source is None else source
    analysis = directory / "analysis.json"
    Success(directory, "analyze", source.name, "--acf-lags", "1", "--output", analysis.name)
    report = json.loads(analysis.read_text(encoding="utf-8"))
    assert report["candle_count"] == 2 and report["cadence_regular"], "Two hourly candles must keep their cadence."
    assert report["maximum_drawdown"]["value"] == .25, "The close fell from 100 to 75."
    assert report["simple_returns"] == [None, -.25], "Only the second candle has a close-to-close return."
    assert len(report["return_acf"]) == 1, "The report ignored the requested ACF lag count."

    synthetic = directory / "synthetic.csv"
    synthetic.write_text(CANDLES.replace(",100,10\n", ",100,2\n").replace(",75,20\n", ",75,4\n"), encoding="utf-8")
    tolerances = directory / "tolerances.json"
    tolerances.write_text('{"volume_mean": 1, "maximum_drawdown": 0}', encoding="utf-8")
    output = Success(directory, "compare", source.name, synthetic.name, "--timeframe-seconds", "3600", "--tolerances",
                     tolerances.name, console=True, stdout=True)
    comparison = json.loads(output)
    metrics = {item["name"]: item for item in comparison["metrics"]}
    volume = metrics["volume_mean"]
    drawdown = metrics["maximum_drawdown"]
    assert (comparison["reference_rows"], comparison["synthetic_rows"], comparison["timeframe_seconds"]) == (2, 2, 3600)
    assert volume["reference"] == 15 and volume["synthetic"] == 3 and volume["within_tolerance"] is False
    assert drawdown["reference"] == drawdown["synthetic"] == .25 and drawdown["within_tolerance"] is True

    chart = directory / "offline chart.html"
    Success(directory, "chart", source.name, "--no-view", "--output", chart.name)
    html = chart.read_text(encoding="utf-8")
    payload = re.search(r'<script id="chart-spec" type="application/json">(.*?)</script>', html)
    assert payload and "PriceGeneratorView.Mount" in html, "The saved chart lost its local payload or runtime."
    assert json.loads(payload[1])["candles"] == [
        {"datetime": "2026-01-01T00:00:00.000Z", "open": 100, "high": 105, "low": 95, "close": 100, "volume": 10},
        {"datetime": "2026-01-01T01:00:00.000Z", "open": 100, "high": 101, "low": 70, "close": 75, "volume": 20},
    ], "The chart altered the source timestamp or OHLCV values."


def CheckEnsemble(directory):
    """Check the existing two-worker installed ensemble and one-worker replay."""

    report = directory / "ensemble.json"
    manifest = directory / "ensemble-manifest.json"
    replayed = directory / "ensemble-replayed.json"
    Success(directory, "monte-carlo", "--seed", "0", "--horizon", "4", "--paths", "4", "--workers", "2",
            "--output", report.name, "--manifest", manifest.name, console=True)
    Success(directory, "replay-ensemble", manifest.name, "--workers", "1", "--output", replayed.name)

    assert report.read_bytes() == replayed.read_bytes(), "Worker count changed the serialized ensemble."
    observed = json.loads(report.read_text(encoding="utf-8"))
    configuration = observed["configuration"]
    assert observed["path_count"] == configuration["horizon"] == 4 and configuration["seed"] == 0
    assert observed["quantile_levels"] == [.05, .5, .95] and observed["metric_version"] == "close-ensemble-v1"
    quantiles = observed["close_quantiles"]
    assert len(quantiles) == 3 and all(len(row) == 4 for row in quantiles), "The quantile grid changed shape."
    assert all(0 < low <= median <= high < math.inf for low, median, high in zip(*quantiles, strict=True))
    assert len(observed["maximum_drawdowns"]) == 4 and all(0 <= value < 1 for value in observed["maximum_drawdowns"])
    identity = json.loads(manifest.read_text(encoding="utf-8"))
    assert identity["path_count"] == 4 and identity["configuration"] == configuration
    assert re.fullmatch(r"[a-f0-9]{64}", identity["output_fingerprint"]), "The ensemble lost its output identity."
    assert identity["library_version"] == observed["library_version"], "Report and replay metadata identify different releases."

    return observed["library_version"]


def ArtifactVersion(path):
    """Read the expected candidate identity from wheel or source archive metadata."""

    if path.suffix == ".whl":
        with ZipFile(path) as archive:
            names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
            assert len(names) == 1, "Expected exactly one wheel metadata record."
            data = archive.read(names[0])

    else:
        with tarfile.open(path) as archive:
            names = [name for name in archive.getnames() if name.count("/") == 1 and name.endswith("/PKG-INFO")]
            assert len(names) == 1, "Expected exactly one source metadata record."

            with archive.extractfile(names[0]) as stream:
                data = stream.read()

    metadata = BytesParser().parsebytes(data)
    assert metadata["Name"] == "pricegenerator" and metadata["Version"], "The artifact lacks a PriceGenerator identity."

    return metadata["Version"]


def CheckCandidate(expected_version):
    """Require the launcher and installed distribution in this candidate's environment."""

    import pricegenerator

    installed = distribution("pricegenerator")
    console = ConsolePath()
    origins = (Path(pricegenerator.__file__), Path(installed.locate_file("")), console)
    prefix = Path(sys.prefix).resolve()
    assert console.is_file(), "The installed candidate console launcher is absent."
    assert all(path.resolve().is_relative_to(prefix) for path in origins), "Candidate import or launcher resolved outside its installation."
    assert installed.version == pricegenerator.__version__ == expected_version, "The installed candidate version differs from the artifact."
    entry_points = [entry.value for entry in installed.entry_points if entry.group == "console_scripts" and entry.name == "pricegenerator"]
    assert entry_points == ["pricegenerator.cli:Main"], "The installed launcher points outside the public CLI."


def Main():
    """Run all launcher checks from new folders under the existing artifact test environment."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    args = parser.parse_args()
    version = ArtifactVersion(args.artifact)
    CheckCandidate(version)

    with tempfile.TemporaryDirectory(prefix="pricegenerator-cli-", dir=Path.cwd()) as temporary:
        root = Path(temporary)

        checks = (
            ("cli.launchers", CheckScenario), ("cli.analyze-chart", CheckReports), ("cli.ensemble", CheckEnsemble),
        )

        for case_id, check in checks:
            directory = root / case_id
            directory.mkdir()
            actual_version = check(directory)
            assert actual_version is None or actual_version == version, "CLI results identify a different release than the artifact."
            print(f"{case_id}: PASS", flush=True)


if __name__ == "__main__":
    Main()
