"""Exercise installed wave and fit workflows outside the source checkout."""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from importlib.metadata import distribution
from importlib.resources import files
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pandas as pd
from textual.widgets import Input, Static

import pricegenerator
from pricegenerator import ReadCSV, WriteCSV
from pricegenerator.scenarios import CompileScenario, EventSpec, PhaseSpec, ScenarioPlan, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.fit import FitScenario
from pricegenerator.streaming import ExportScenario, ReplayToCSV
from pricegenerator.workbench.app import WaveLayoutTrial
from pricegenerator.workbench.session import LoadPreset, SavePreset


LENGTHS = (1, 47, 48, 49, 77)
CHUNKS = (1, 37, 48, 10_000)


@dataclass(frozen=True)
class ScenarioCase:
    """Keep the independent Python baseline for one installed user scenario."""

    directory: Path
    plan: ScenarioPlan
    csv: Path
    preset: Path
    manifest: dict


class _ChartTags(HTMLParser):
    """Identify asset tags that could fetch dependencies outside the HTML."""

    def __init__(self) -> None:
        """Start with no externally loaded assets."""

        super().__init__()
        self.external = []

    def handle_starttag(self, tag, attrs) -> None:
        """Check real asset tags outside inline JavaScript and JSON content."""

        attributes = dict(attrs)

        if tag in {"script", "img", "iframe"} and attributes.get("src", "") and not attributes["src"].startswith("data:"):
            self.external.append(attributes["src"])

        if tag == "link" and attributes.get("rel") == "stylesheet" and attributes.get("href", ""):
            self.external.append(attributes["href"])


def RunCLI(directory: Path, *arguments: object, error: str | None = None) -> None:
    """Run the installed module launcher with an explicit timeout and encoding."""

    command = [sys.executable, "-I", "-m", "pricegenerator", *map(str, arguments)]
    environment = {name: value for name, value in os.environ.items() if name not in {"PYTHONPATH", "PYTHONHOME"}}
    environment["PYTHONUTF8"] = "1"
    result = subprocess.run(command, cwd=directory, env=environment, capture_output=True, encoding="utf-8", timeout=40, check=False)
    expected = 0 if error is None else 2

    assert result.returncode == expected, f"Installed command {arguments} exited {result.returncode}: {result.stderr}"

    if error is not None:
        assert error in result.stderr, f"Expected diagnostic {error!r} from {arguments}, got {result.stderr!r}"


def _Baseline(directory: Path, spec: ScenarioSpec) -> ScenarioCase:
    """Write portable JSON and canonical CSV through the installed Python API."""

    directory.mkdir()
    plan = CompileScenario(spec)
    preset = SavePreset(spec, directory / "Python preset.json")
    csv = directory / "Python candles.csv"
    manifest = ExportScenario(plan, csv, chunk_size=CHUNKS[-1])
    frame = ReadCSV(csv)

    assert len(frame) == plan.horizon and str(frame["datetime"].dt.tz) == "UTC", "Python export changed horizon or UTC timestamps"
    assert spec.seed == 0 and manifest["plan_fingerprint"] == plan.fingerprint, "Python export did not preserve seed or plan identity"

    return ScenarioCase(directory, plan, csv, preset, manifest)


def _CompareCSV(case: ScenarioCase, output: Path, manifest: dict) -> None:
    """Require both semantic identity and exact artifact bytes."""

    assert manifest["plan_fingerprint"] == case.plan.fingerprint, f"{output.name} changed the plan hash"
    assert manifest["plan"] == case.manifest["plan"], f"{output.name} changed effective plan controls"
    assert manifest["output_fingerprint"] == case.manifest["output_fingerprint"], f"{output.name} changed its candle digest"
    assert output.read_bytes() == case.csv.read_bytes(), f"{output.name} differs from the Python CSV"


def _CompareChart(case: ScenarioCase, output: Path) -> None:
    """Decode the packed candle data independently of the chart renderer."""

    html = output.read_text(encoding="utf-8")
    tags = _ChartTags()
    tags.feed(html)
    packed = re.search(r'<script id="chart-spec" type="application/json">(.*?)</script>', html, re.DOTALL)
    runtime = files("pricegenerator.rendering").joinpath("assets", "echarts", "echarts-financial.min.js").read_text(encoding="utf-8")

    assert not tags.external and runtime in html, "Wave HTML lost its packed offline JavaScript"
    assert packed is not None and "PriceGeneratorView.Mount" in html, "Wave HTML omitted its candle payload or mount code"
    actual = json.loads(packed[1])["candles"]
    expected = ReadCSV(case.csv)
    rows = pd.DataFrame(actual)
    rows["datetime"] = pd.to_datetime(rows["datetime"], utc=True).astype(expected["datetime"].dtype)
    rows = rows.astype(expected.dtypes.to_dict())
    pd.testing.assert_frame_equal(rows.loc[:, expected.columns], expected, check_exact=True)


def _CompareChunks(case: ScenarioCase, *, replay: bool) -> None:
    """Exercise all chunk geometries against the same compiled Python baseline."""

    for size in CHUNKS:
        if size != CHUNKS[-1]:
            destination = case.directory / f"Python chunk {size}.csv"
            _CompareCSV(case, destination, ExportScenario(case.plan, destination, chunk_size=size))

        if replay:
            output = case.directory / f"replayed chunk {size}.csv"
            ReplayToCSV(case.manifest, output, chunk_size=size)
            assert output.read_bytes() == case.csv.read_bytes(), f"Replay changed canonical bytes at chunk {size}"


def _CLIPlan(case: ScenarioCase, arguments: tuple[object, ...], *, chunk: int, name: str) -> None:
    """Check one CLI entry against the API's plan and exact CSV."""

    output = case.directory / f"{name}.csv"
    manifest = case.directory / f"{name}.json"
    RunCLI(case.directory, "generate", *arguments, "--chunk-size", chunk, "--output", output, "--manifest", manifest)
    _CompareCSV(case, output, json.loads(manifest.read_text(encoding="utf-8")))


def _WaveCases(root: Path) -> list[tuple[ScenarioCase, str]]:
    """Exercise the complete boundary grid in Python and both CLI wave spellings."""

    cases = []

    for index, length in enumerate(LENGTHS):
        parts = (("up", "/", 37, .001), ("down", "\\", 21, -.001), ("sideways", "-", 19, 0)) if length == 77 else (
            ("up", "/", length, .001),
        )
        phases = tuple(PhaseSpec(bars, drift_log_return_per_bar=drift) for _, _, bars, drift in parts)
        case = _Baseline(root / f"wave {length}", ScenarioSpec(phases, seed=0))
        words = ",".join(f"{word}:{bars}" for word, _, bars, _ in parts)
        symbols = ",".join(f"{symbol}:{bars}" for _, symbol, bars, _ in parts)
        _CompareChunks(case, replay=length == 77)
        chunk = CHUNKS[index % len(CHUNKS)]
        _CLIPlan(case, ("--waves", words, "--seed", 0), chunk=chunk, name="CLI words")
        _CLIPlan(case, ("--config", case.preset), chunk=CHUNKS[-1], name="CLI JSON")

        if length == 77:
            _CLIPlan(case, ("--waves", symbols, "--seed", 0), chunk=48, name="CLI symbols")

        cases.append((case, symbols))

    return cases


def _SessionCase(root: Path, phases: tuple[PhaseSpec, ...]) -> ScenarioCase:
    """Resolve an off-grid reopening gap and verify its two expiring modifiers."""

    start = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)
    reopen = start + timedelta(days=4, minutes=30)
    clock = SessionClockSpec((SessionWindow(start, start + timedelta(hours=37)),
                              SessionWindow(reopen, reopen + timedelta(hours=40))))
    events = (EventSpec("opening_gap", 37, -.07), EventSpec("volatility_multiplier", 37, 3, bars=20),
              EventSpec("volume_multiplier", 37, 2, bars=3))
    case = _Baseline(root / "session shocks", ScenarioSpec(phases, seed=0, clock=clock, events=events))
    explicit = case.plan.configuration.ToDict()

    for event in explicit["events"]:
        event.pop("start_bar")
        event["at"] = reopen.isoformat()

    timed = case.directory / "scheduled events.json"
    timed.write_text(json.dumps(explicit), encoding="utf-8")
    _CLIPlan(case, ("--config", timed), chunk=37, name="CLI scheduled")
    _CompareChunks(case, replay=True)
    baseline = _Baseline(root / "session control", ScenarioSpec(phases, seed=0, clock=clock))
    plain, stressed = ReadCSV(baseline.csv), ReadCSV(case.csv)
    pd.testing.assert_frame_equal(plain.iloc[:37], stressed.iloc[:37], check_exact=True)
    assert stressed["datetime"].iloc[37] == reopen, "Session writer moved the reopening bar"
    assert math.isclose(stressed["open"].iloc[37] / stressed["close"].iloc[36], .93, rel_tol=1e-12), "Opening shock was lost"
    assert stressed["open"].iloc[38] == stressed["close"].iloc[37], "The opening shock lasted more than one bar"
    observed = [(record["start_bar"], record["end_bar"]) for record in case.manifest["plan"]["event_intervals"]]
    assert observed == [(37, 38), (37, 57), (37, 40)], "The event expiry boundaries changed"

    return case


def _TargetCase(root: Path) -> ScenarioCase:
    """Verify cumulative scripted targets through a portable installed preset."""

    phases = tuple(PhaseSpec(bars, target_fraction=target) for bars, target in ((37, .08), (21, -.06), (19, 0)))
    case = _Baseline(root / "scripted targets", ScenarioSpec(phases, seed=0))
    _CLIPlan(case, ("--config", case.preset), chunk=37, name="CLI targets")
    closes = ReadCSV(case.csv)["close"].iloc[[36, 57, 76]]

    assert all(
        math.isclose(actual, expected, rel_tol=1e-10) for actual, expected in zip(closes, (108, 101.52, 101.52), strict=True)
    ), "Installed scripted generation missed its independent cumulative targets"

    return case


async def _Status(pilot, prefix: str) -> None:
    """Wait for a visible Workbench result while keeping the pilot responsive."""

    status = pilot.app.query_one("#trial-status", Static)

    try:
        async with asyncio.timeout(30):
            while not status.render().plain.startswith(prefix):
                await pilot.pause(0.03)

    except TimeoutError as error:
        raise AssertionError(f"Expected Workbench status {prefix!r}, saw {status.render().plain!r}") from error


async def _Submit(pilot, shortcut: str, values: dict[str, str], status: str) -> None:
    """Open, fill and submit a supported keyboard dialog."""

    await pilot.press(shortcut)
    await pilot.pause()

    for name, value in values.items():
        pilot.app.screen.query_one(f"#{name}", Input).value = value

    await pilot.press("enter")
    await _Status(pilot, status)


async def _WorkbenchCheck(pilot, case: ScenarioCase, *, html: bool = False) -> None:
    """Compare a real F2 preview and F3/F4 exports to the Python baseline."""

    await pilot.press("f2")
    await _Status(pilot, "Preview ready")
    frame = ReadCSV(case.csv)
    pd.testing.assert_frame_equal(pilot.app._preview, frame.iloc[:48], check_exact=True)
    prefix = case.directory / "Workbench output"
    pilot.app.query_one("#trial-output", Input).value = str(prefix)
    await pilot.press("f3")
    await _Status(pilot, "Saved")
    _CompareCSV(case, prefix.with_suffix(".csv"), json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8")))

    if html:
        await pilot.press("f4")
        await _Status(pilot, "Saved Workbench output.html")
        _CompareChart(case, prefix.with_suffix(".html"))


async def _WorkbenchWaves(cases: list[tuple[ScenarioCase, str]], session: ScenarioCase, targets: ScenarioCase) -> None:
    """Prove all boundary prefixes and installed exports in both terminal layouts."""

    initial = ScenarioSpec((PhaseSpec(1, drift_log_return_per_bar=0),))

    async with WaveLayoutTrial("compact", spec=initial).run_test(size=(80, 24)) as pilot:
        await _Status(pilot, "Preview ready")

        for case, symbols in cases:
            await _Submit(pilot, "p", {"wave-source": symbols}, "Waves pasted")
            await _WorkbenchCheck(pilot, case, html=case.plan.horizon == 77)

        await pilot.resize_terminal(120, 32)
        await pilot.press("f7")

        for case in (targets, session):
            await _Submit(pilot, "f6", {"wave-preset": str(case.preset)}, "Wave preset opened")
            await _WorkbenchCheck(pilot, case, html=True)


def _ReferenceFiles(root: Path) -> tuple[Path, Path, Path]:
    """Produce training, replacement and deliberately damaged local CSV inputs."""

    phases = tuple(PhaseSpec(24, drift_log_return_per_bar=drift) for drift in (.014, -.015, 0))
    source = _Baseline(root / "training", ScenarioSpec(phases, seed=0, initial_price=152))
    replacement = root / "replacement candles.csv"
    data = ReadCSV(source.csv)
    prices = ["open", "high", "low", "close"]
    data[prices] *= 1.25
    WriteCSV(data, replacement)
    damaged = root / "damaged candles.csv"
    lines = source.csv.read_bytes().splitlines(keepends=True)
    damaged.write_bytes(b"".join((lines[0], lines[1], *lines[1:])))

    return source.csv, replacement, damaged


async def _WorkbenchFit(root: Path) -> None:
    """Verify replacement, error recovery, undo and portability from the installed editor."""

    reference, replacement, damaged = _ReferenceFiles(root)
    model = FitScenario(reference, seed=0)
    cli_fit = root / "CLI fitted preset.json"
    diagnostics = root / "CLI fit evidence.json"
    invalid_output = root / "invalid-fit.json"
    RunCLI(root, "fit", "--reference", damaged, "--output", invalid_output, error="strictly increasing and unique")
    assert not invalid_output.exists(), "Failed fit left a configuration"
    RunCLI(root, "fit", "--reference", reference, "--output", cli_fit, "--diagnostics", diagnostics, "--seed", 0)
    assert LoadPreset(cli_fit) == model.spec, "CLI fit computed a different editable scenario"
    assert json.loads(diagnostics.read_text(encoding="utf-8")) == model.Diagnostics(), "CLI fit changed its evidence"

    initial = ScenarioSpec((PhaseSpec(2, drift_log_return_per_bar=0),), seed=0)
    async with WaveLayoutTrial("split", spec=initial).run_test(size=(120, 32)) as pilot:
        await _Status(pilot, "Preview ready")
        app = pilot.app
        await _Submit(pilot, "f8", {"fit-reference": str(reference)}, "Fit applied")
        first = app._draft.Snapshot()
        assert app._draft.Revision() == 1 and first.spec == model.spec, "Autofill did not apply the shared fit in one edit"
        await pilot.press("f9")
        await pilot.pause()
        report = app.screen.query_one("#fit-details", Static).render().plain
        assert "72 observations" in report and "Complete scenario configuration" in report, "Autofill hid samples or configuration"
        await pilot.press("escape")

        await _Submit(pilot, "f8", {"fit-reference": str(damaged)}, "Fit failed")
        assert app._draft.Snapshot() == first and app._draft.Revision() == 1, "A damaged replacement changed the draft"
        await _Submit(pilot, "f8", {"fit-reference": str(replacement)}, "Fit applied")
        assert math.isclose(app._draft.Snapshot().spec.initial_price, 190), "A new reference did not update global inputs"
        await pilot.press("ctrl+z")
        await _Status(pilot, "Edit undone")
        assert app._draft.Snapshot() == first, "One undo did not recover the complete earlier fit"

        await _Submit(pilot, "enter", {"wave-return": "0.017"}, "Phase updated")
        edited = app._draft.Snapshot().spec
        assert edited.phases[0].waves == first.spec.phases[0].waves and edited.phases[1:] == first.spec.phases[1:], "A manual edit erased other estimates"
        case = _Baseline(root / "edited fit", edited)
        saved = root / "Workbench edited preset.json"
        await _Submit(pilot, "f5", {"wave-preset": str(saved)}, "Saved preset")
        assert LoadPreset(saved) == edited, "Workbench preset omitted hidden fitted parameters"
        await pilot.press("ctrl+z")
        await _Status(pilot, "Edit undone")
        await _Submit(pilot, "f6", {"wave-preset": str(saved)}, "Wave preset opened")
        await _WorkbenchCheck(pilot, case, html=True)

    portable = root / "moved configuration only"
    portable.mkdir()
    reference.rename(root / "reference archived.csv")
    replacement.rename(root / "replacement archived.csv")
    local = portable / "portable.json"
    shutil.copyfile(saved, local)
    output = portable / "generated.csv"
    manifest = portable / "generated.json"
    RunCLI(portable, "generate", "--config", local.name, "--output", output.name, "--manifest", manifest.name)
    _CompareCSV(case, output, json.loads(manifest.read_text(encoding="utf-8")))
    assert output.read_bytes() == (case.directory / "Workbench output.csv").read_bytes(), "Portable JSON changed the fitted path"


def Main() -> None:
    """Verify candidate package origin and all four installed scenario interfaces."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-version", required=True)
    arguments = parser.parse_args()
    artifact = distribution("pricegenerator")
    origin = Path(pricegenerator.__file__).resolve()

    assert artifact.version == pricegenerator.__version__ == arguments.expected_version, "The installed candidate version differs"
    assert origin == Path(artifact.locate_file("pricegenerator/__init__.py")).resolve(), "Package imports do not come from the installed distribution"
    assert origin.is_relative_to(Path(sys.prefix).resolve()), "The script imported PriceGenerator outside the clean environment"

    root = Path.cwd() / "installed wave scenarios"
    root.mkdir()
    cases = _WaveCases(root)
    session = _SessionCase(root, cases[-1][0].plan.configuration.phases)
    targets = _TargetCase(root)
    asyncio.run(_WorkbenchWaves(cases, session, targets))
    asyncio.run(_WorkbenchFit(root))
    print(f"Verified installed wave and fit workflows for {artifact.version}, lengths {LENGTHS}, chunks {CHUNKS}")


if __name__ == "__main__":
    Main()
