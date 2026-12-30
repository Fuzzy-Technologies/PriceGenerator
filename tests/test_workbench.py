"""Exercise optional terminal scenarios, file safety and installed CLI parity."""

import asyncio
from dataclasses import replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from pricegenerator import streaming
from pricegenerator.config import GenerationConfig
from pricegenerator.generation import Generate
from pricegenerator.workbench import session


TERMINAL = pytest.mark.skipif(find_spec("textual") is None, reason="requires the terminal extra")
LONG_SMOKE = pytest.mark.skipif(os.getenv("PRICEGENERATOR_WORKBENCH_LONG") != "1", reason="opt-in million-candle smoke")


def _CLI(folder: Path, *arguments: str) -> None:
    """Invoke the installed command adapter from the output directory."""

    # Installed-parity subprocesses may use the wheel while the source gate measures checkout files.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("COV_CORE_")}
    subprocess.run([sys.executable, "-I", "-m", "pricegenerator", *arguments], cwd=folder, env=environment, check=True)


async def _WaitFor(pilot, observed, *, seconds: float = 10):
    """Wait for a visible worker outcome while yielding to the application loop."""

    deadline = monotonic() + seconds
    result = observed()

    while not result and monotonic() < deadline:
        await pilot.pause(0.02)
        result = observed()

    assert result, "the requested workbench status never appeared"

    return result


def _VisibleScreen(app) -> tuple[str, ...]:
    """Read the composited terminal rows after layout and clipping."""

    return tuple(strip.text for strip in app.screen._compositor.render_strips())


def test_PreviewIsOneBoundedPrefix() -> None:
    """Compare the preview to the exact beginning of an ordinary full scenario."""

    config = GenerationConfig(seed=52, timeframe_seconds=60)
    preview = session.MakePreview(config)
    assert preview.equals(Generate(config).head(session.PREVIEW_CANDLES)), "preview diverged from the seeded scenario"
    compact = session.DrawCandles(preview, 20, 5)
    assert "Last 10 of first 48" in compact and "█ up  ░ down" in compact, "preview lacks monochrome scope and legend"


@pytest.mark.parametrize(("body", "error"), [
    ("[]", "must be an object"),
    ('{"horizon":', "Expecting value"),
    ('{"seed": 1, "seed": 2}', "Duplicate JSON object member"),
    ('{"volatility": NaN}', "Nonstandard JSON constant"),
    ('{"rng_engine": "unknown"}', "Unknown rng_engine"),
    ('{"unexpected": true}', "Invalid generation configuration"),
])
def test_RejectInvalidPreset(tmp_path, body, error) -> None:
    """Explain malformed or unsupported input through the canonical validation path."""

    path = tmp_path / "invalid.json"
    path.write_text(body, encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        session.LoadPreset(path)


def test_ProtectPresetCreatedDuringSave(tmp_path, monkeypatch) -> None:
    """Keep a concurrent writer's preset and remove staging on publication failure."""

    path = tmp_path / "preset.json"
    link = os.link

    def Link(source, destination) -> None:
        """Install the competing file immediately before exclusive publication."""

        destination.write_text("competing writer", encoding="utf-8")
        link(source, destination)

    monkeypatch.setattr(os, "link", Link)

    with pytest.raises(FileExistsError, match="already exists"):
        session.SavePreset(GenerationConfig(), path)

    assert path.read_text(encoding="utf-8") == "competing writer", "the other writer lost its file"
    assert list(tmp_path.iterdir()) == [path], "publication failure left temporary files"


@pytest.mark.parametrize("replace_first", [False, True])
def test_ProtectFilesCreatedDuringExport(tmp_path, monkeypatch, replace_first) -> None:
    """A second-file collision reports partial publication and preserves each public name."""

    job = session.PrepareExport(GenerationConfig(horizon=2), str(tmp_path / "scenario"))
    csv, manifest = job.destinations
    manifest.write_text("other writer", encoding="utf-8")
    monkeypatch.setattr(streaming, "ExportScenario", None, raising=False)
    link = os.link
    same_file = Path.samefile
    replacement = tmp_path / "replacement.csv"

    if replace_first:
        replacement.write_text("concurrent CSV writer", encoding="utf-8")

    def Link(source, target) -> None:
        """Replace the first public name while the second link fails."""

        if target == manifest and replace_first:
            assert csv.is_file(), "the CSV must have been published before the race"
            replacement.replace(csv)

        link(source, target)

    def SameFile(path, other) -> bool:
        """Expose path-based rollback as another unsafe publication attempt."""

        assert path != csv, "an inode check cannot authorize unlinking a public path"

        return same_file(path, other)

    monkeypatch.setattr(os, "link", Link)
    monkeypatch.setattr(Path, "samefile", SameFile)

    with pytest.raises(OSError, match=r"Partial output\. Published scenario\.csv\. Could not create scenario\.json"):
        session.RunExport(job, Event(), lambda *_: None)

    assert manifest.read_text(encoding="utf-8") == "other writer", "race overwrote another writer's manifest"
    content = csv.read_text(encoding="utf-8")

    if replace_first:
        assert content == "concurrent CSV writer", "publication failure removed or replaced a concurrent CSV"

    else:
        assert len(content.splitlines()) == 3, "the partially published CSV must be complete"

    assert sorted(tmp_path.iterdir()) == [csv, manifest], "staging files leaked after a failed export"


def test_CancelDuringStaging(tmp_path, monkeypatch) -> None:
    """Cancellation after a generated chunk does not leave partial artifacts or a staging directory."""

    job = session.PrepareExport(GenerationConfig(horizon=2), str(tmp_path / "scenario"))
    token = Event()

    def Stream(config, destination, *, chunk_size, progress):
        """Simulate cancellation at the first completed chunk on disk."""

        destination.write_text("staged content", encoding="utf-8")
        token.set()
        progress(1, config.horizon)

    monkeypatch.setattr(streaming, "ExportScenario", Stream, raising=False)

    with pytest.raises(session.Cancelled):
        session.RunExport(job, token, lambda *_: None)

    assert list(tmp_path.iterdir()) == [], "cancelled export left stale files"


@TERMINAL
@pytest.mark.parametrize("request_preview", [False, True])
def test_PreviewRetainsTheLatestRequest(monkeypatch, request_preview) -> None:
    """A slow preview keeps only the latest F2 request and reports stale data accurately."""

    from textual.widgets import Static

    from pricegenerator.workbench import app as workbench_app

    started = Event()
    release = Event()
    seeds = []

    def Preview(config):
        """Hold the initial preview until the user has edited the draft."""

        seeds.append(config.seed)

        if config.seed == 0:
            started.set()
            assert release.wait(15), "the keyboard interaction failed to release the initial preview"

        return session.MakePreview(config)

    monkeypatch.setattr(workbench_app, "MakePreview", Preview)

    async def Interact() -> None:
        """Edit seed twice and exercise queued and unrequested draft changes."""

        app = workbench_app.Workbench()

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            preview = app.query_one("#preview", Static)
            await _WaitFor(pilot, started.is_set)
            await pilot.press("end", "ctrl+u", "7")

            if request_preview:
                await pilot.press("f2")

            await pilot.press("end", "ctrl+u", "8")

            if request_preview:
                await pilot.press("f2")
                assert "Preview queued" in status.render().plain, "the second F2 request was lost"

            assert seeds == [0], "rapid preview requests started overlapping workers"
            release.set()

            if request_preview:
                await _WaitFor(pilot, lambda: "Preview ready" in status.render().plain)
                assert seeds == [0, 8], "the worker ran an obsolete request instead of just the latest draft"
                assert preview.render().plain.startswith("Preview\n"), "the queued result is still marked stale"

            else:
                await _WaitFor(pilot, lambda: "Draft changed" in status.render().plain)
                assert seeds == [0], "unsubmitted edits unexpectedly started a preview"
                assert preview.render().plain.startswith("Stale preview"), "old output is shown as current after the draft changed"

            await pilot.press("ctrl+q")

    try:
        asyncio.run(Interact())

    finally:
        release.set()


@TERMINAL
@pytest.mark.parametrize("rng_engine", ["python", "pcg64"])
@pytest.mark.parametrize("model", ["regime_v2", "regime_v3"])
def test_KeyboardResizeExportAndReplay(tmp_path, monkeypatch, rng_engine, model) -> None:
    """Drive the same keyboard actions used in a terminal and compare actual exported data."""

    from textual.widgets import Input, Label, Select, Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NO_COLOR", "1")

    async def Interact() -> None:
        """Edit the draft, retain focus during resize and export its reproducible outputs."""

        app = Workbench(GenerationConfig(model=model))

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            preview = app.query_one("#preview", Static)
            await _WaitFor(pilot, lambda: "Preview ready" in status.render().plain)
            original = preview.render().plain
            assert app.focused.id == "seed", "the form must start on the seed"
            assert app.query_one("#preview").region.x > app.query_one("#interval").region.x, "80-column preview must be alongside the draft"
            await pilot.press("end", "ctrl+u", "4", "2", "tab", "tab", "end", "ctrl+u", "6", "0")
            assert app.focused.id == "interval", "tab order must follow the scenario fields"
            assert "Stale preview" in preview.render().plain, "old candles were presented as the edited draft"
            assert "F1 Help" in app.query_one("#keys", Static).render().plain, "keyboard help is missing from the action strip"
            await pilot.press("f1")
            assert "[Commands]" in app.query_one("#heading", Static).render().plain, "F1 did not show the command reference"
            await pilot.press("down", "escape")
            assert app.focused.id == "interval", "leaving help did not restore the previous field"
            assert "Stale preview" in preview.render().plain, "help changed the retained preview provenance"
            await pilot.press("f2")
            await _WaitFor(pilot, lambda: "Preview ready" in status.render().plain)
            assert preview.render().plain != original, "F2 did not generate the edited seed"
            await pilot.press("tab", "end", "tab", "tab")
            start = app.query_one("#start", Input)
            assert start.render_line(0).text.rstrip() == start.value, "the start timestamp lost its first character after leaving the field"
            engine = app.query_one("#rng-engine", Select)
            assert app.focused is engine and engine.value == "python", "the default random engine is missing or out of tab order"
            engine_label = app.query_one("#label-rng-engine", Label)
            assert engine_label.render().plain == "> RNG engine", "the engine field lacks a text focus marker"
            assert engine.region.x > engine_label.region.x + len(engine_label.render().plain), "the label and selected value run together"
            await pilot.press("tab", "shift+tab")
            assert app.focused is engine, "reverse navigation did not restore the random engine field"
            await pilot.press("f1")
            assert "random engine (python / pcg64)" in app.query_one("#help-copy", Static).render().plain, "help omitted the engine choices"
            await pilot.press("escape")
            assert app.focused is engine, "help did not restore focus to the engine field"

            if rng_engine == "pcg64":
                await pilot.press("enter", "down", "enter")
                assert engine.value == "pcg64", "keyboard selection did not choose PCG64"
                assert "Stale preview" in preview.render().plain, "changing only the engine did not mark the preview stale"
                await pilot.press("f2")
                await _WaitFor(pilot, lambda: "Preview ready" in status.render().plain)

            config = GenerationConfig(seed=42, timeframe_seconds=60, rng_engine=rng_engine, model=model)
            assert app._preview.equals(Generate(config).head(session.PREVIEW_CANDLES)), "F2 preview used a different engine or draft"
            await pilot.resize_terminal(120, 32)
            assert "First 48 candles" in preview.render().plain, "resize did not use wider chart geometry"
            assert app.focused is engine and engine.value == rng_engine, "widening lost engine focus or selection"
            assert start.render_line(0).text.rstrip() == start.value, "widening clipped the start timestamp"
            await pilot.resize_terminal(80, 24)
            assert app.focused is engine and engine.value == rng_engine, "shrinking lost engine focus or selection"
            assert start.render_line(0).text.rstrip() == start.value, "shrinking clipped the start timestamp"
            assert app.query_one("#interval", Input).value == "60", "resize replaced the interval draft"
            await pilot.press("f3")
            await _WaitFor(pilot, lambda: "Saved scenario.csv, scenario.json" in status.render().plain)
            await pilot.press("f4")
            await _WaitFor(pilot, lambda: "Saved scenario.html" in status.render().plain)
            await pilot.press("f3")
            assert "already exists" in status.render().plain, "export failed to explain an existing output"
            await pilot.press("shift+tab", "shift+tab", "shift+tab", "end", "ctrl+u", "0", "f2")
            assert "Invalid scenario" in status.render().plain, "invalid interval did not explain the validation failure"
            await pilot.press("f4")
            assert "Export blocked" in status.render().plain, "invalid interval reached the exporter"
            await pilot.press("ctrl+q")

    asyncio.run(Interact())
    _CLI(tmp_path, "generate", "--seed", "42", "--timeframe-seconds", "60", "--rng-engine", rng_engine, "--model", model,
         "--output", "cli.csv", "--manifest", "cli.json")
    _CLI(tmp_path, "replay", "scenario.json", "--output", "replay.csv")
    manifest = json.loads((tmp_path / "scenario.json").read_bytes())
    assert manifest["configuration"]["rng_engine"] == rng_engine, "manifest did not record the selected engine"
    assert manifest == json.loads((tmp_path / "cli.json").read_bytes()), "manifest or scenario identity differs from CLI"
    actual_csv = (tmp_path / "scenario.csv").read_bytes()
    assert actual_csv == (tmp_path / "cli.csv").read_bytes(), "terminal OHLCV CSV differs from CLI"
    assert actual_csv == (tmp_path / "replay.csv").read_bytes(), "manifest replay changed output"
    html = (tmp_path / "scenario.html").read_text(encoding="utf-8")
    assert 'id="chart-spec"' in html and "PriceGeneratorView.Mount" in html, "export lacks the interactive chart specification or local runtime"
    _CLI(tmp_path, "chart", "cli.csv", "--output", "cli.html", "--no-view")
    cli_html = (tmp_path / "cli.html").read_text(encoding="utf-8")
    chart_spec = re.compile(r'<script id="chart-spec"[^>]*>.*?</script>', re.DOTALL)
    assert chart_spec.findall(html) == chart_spec.findall(cli_html), "F4 chart specification differs from the selected engine's CLI chart"


@TERMINAL
def test_JSONConfigPreselectsEngine(tmp_path, monkeypatch) -> None:
    """Use the startup JSON engine and keep hidden parameters when it is changed."""

    from textual.widgets import Select, Static

    from pricegenerator.workbench.__main__ import Main
    from pricegenerator.workbench.app import Workbench

    config = GenerationConfig(horizon=65, initial_price=250, rng_engine="pcg64")
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config.ToDict()), encoding="utf-8")

    async def RunWithTestDriver(app) -> None:
        """Keep the real launch configuration and drive the live form without a TTY."""

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            engine = app.query_one("#rng-engine", Select)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            assert engine.value == "pcg64", "the form ignored the engine loaded from --config"
            assert app._preview.equals(Generate(config).head(session.PREVIEW_CANDLES)), "startup preview ignored the JSON configuration"
            await pilot.press("tab", "tab", "tab", "tab", "tab", "enter", "up", "enter", "f2")
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            assert engine.value == "python", "the engine loaded from --config could not be changed"
            expected = Generate(replace(config, rng_engine="python")).head(session.PREVIEW_CANDLES)
            assert app._preview.equals(expected), "changing the loaded engine lost parameters from the JSON configuration"

    monkeypatch.setattr(sys, "argv", ["pricegenerator.workbench", "--config", str(path)])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "addaudithook", lambda _hook: None)
    monkeypatch.setattr(Workbench, "run_async", RunWithTestDriver)
    Main()


@TERMINAL
def test_KeyboardPresetRoundTrip(tmp_path, monkeypatch) -> None:
    """Round-trip hidden inputs through F5/F6 and consume the same preset from the CLI."""

    from textual.widgets import Input, Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.chdir(tmp_path)
    config = GenerationConfig(
        seed=7, horizon=64, timeframe_seconds=60, model="regime_v2", initial_price=250, price_floor=10,
        price_ceiling=500, drift=-0.001, volatility=0.03, regime_persistence=0.98, regime_scale=2,
        shock_probability=0.02, shock_scale=4, wick_scale=1, wick_outlier_probability=0.05,
        wick_outlier_scale=6, volume_base=50, volume_sigma=0.4, volume_return_coupling=2,
        volume_persistence=0.3, volume_ceiling=2_000, rng_engine="pcg64",
    )
    path = tmp_path / "scenario.preset.json"
    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"horizon": 0}', encoding="utf-8")

    async def Interact() -> None:
        """Save an edited draft, retain edits on failures and reopen from the keyboard."""

        app = Workbench(config)

        async with app.run_test(size=(80, 24)) as pilot:
            preview = app.query_one("#preview", Static)
            status = app.query_one("#status", Static)
            seed = app.query_one("#seed", Input)
            preset = app.query_one("#preset", Input)

            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            await pilot.press("end", "ctrl+u", "4", "2", *("tab",) * 7, "f1")
            help_text = app.query_one("#help-copy", Static).render().plain
            assert "Preset JSON" in help_text and "F5" in help_text and "F6" in help_text, "help omitted preset controls"

            await pilot.press("escape", "f5")
            assert app.focused is preset, "the preset path is missing from keyboard navigation"
            assert "F5 Save F6 Open" in app.query_one("#keys", Static).render().plain, "the strip omitted preset shortcuts"
            assert status.render().plain.startswith("Saved preset"), "save did not report success"
            saved = path.read_bytes()
            expected = replace(config, seed=42)
            assert json.loads(saved) == expected.ToDict(), "the preset lost generation fields"

            seed.value = "99"
            await pilot.pause()
            await pilot.press("f5")
            assert "already exists" in status.render().plain and path.read_bytes() == saved, "F5 overwrote a preset"

            seed.value = ""
            preset.value = "draft.json"
            await pilot.pause()
            await pilot.press("f5")
            assert "seed must be an integer" in status.render().plain, "invalid draft was not explained"
            assert not (tmp_path / "draft.json").exists(), "an invalid draft produced a preset"

            preset.value = invalid.name
            await pilot.press("f6")
            assert "horizon must be a positive integer" in status.render().plain, "invalid preset was not explained"
            assert seed.value == "", "failed open replaced the current draft"

            preset.value = path.name
            await pilot.press("f6")
            assert seed.value == "42" and app.focused is preset, "open did not restore the preset and retain focus"
            assert "Stale preview" in preview.render().plain, "reopening left the old preview looking fresh"

            await pilot.press("f2")
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            assert app._preview.equals(Generate(expected).head(session.PREVIEW_CANDLES)), "reopened hidden inputs did not reach preview"

            await pilot.press("f3")
            await _WaitFor(pilot, lambda: "Saved scenario.csv, scenario.json" in status.render().plain)

    asyncio.run(Interact())
    _CLI(tmp_path, "generate", "--config", path.name, "--output", "cli.csv", "--manifest", "cli.json")
    assert (tmp_path / "scenario.csv").read_bytes() == (tmp_path / "cli.csv").read_bytes(), "preset generation differs from CLI"
    assert (tmp_path / "scenario.json").read_bytes() == (tmp_path / "cli.json").read_bytes(), "preset manifest differs from CLI"


@TERMINAL
def test_HiddenPresetChangeInvalidatesPreviewAndConfirmation(tmp_path, monkeypatch) -> None:
    """Disarm the long-run confirmation even when every visible field is unchanged."""

    from textual.widgets import Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.chdir(tmp_path)
    config = GenerationConfig(horizon=session.LONG_RUN)
    loaded = replace(config, initial_price=250)
    session.SavePreset(loaded, "scenario.preset.json")

    async def Interact() -> None:
        """Confirm that loading a hidden change requires F2 and a fresh F3 warning."""

        app = Workbench(config)

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            preview = app.query_one("#preview", Static)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            await pilot.press("f3", "f6")
            assert status.render().plain == "Preset opened · F2 to refresh", "opening did not acknowledge the preset"
            assert "Stale preview" in preview.render().plain, "the preview ignored the hidden configuration change"

            await pilot.press("f3")
            assert "Long run" in status.render().plain, "opening inherited the old export confirmation"
            assert not (tmp_path / "scenario.csv").exists(), "opening silently approved the next export"

            await pilot.press("escape", "f2")
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
            assert app._preview.equals(session.MakePreview(loaded)), "the loaded hidden change did not reach preview"

    asyncio.run(Interact())


@TERMINAL
def test_PNGPreviewFallback(monkeypatch) -> None:
    """Keep the text chart and explain why native image rendering is disabled."""

    from textual.widgets import Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.setenv("NO_COLOR", "1")

    async def Interact() -> None:
        """Check the text preview in the actual workbench."""

        app = Workbench(GenerationConfig(seed=42, horizon=160, timeframe_seconds=60, rng_engine="pcg64"), preview="png")

        async with app.run_test(size=(80, 24)) as pilot:
            preview = app.query_one("#preview", Static)
            status = app.query_one("#status", Static)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")

            for columns, rows in ((80, 24), (120, 32), (80, 24)):
                await pilot.resize_terminal(columns, rows)
                await pilot.press("f2")
                await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")
                screen = "\n".join(_VisibleScreen(app))
                bottom_plot = preview.render().plain.splitlines()[-2].rstrip()
                assert "PNG disabled by NO_COLOR" in screen, "the fallback notice was not visible"
                assert "candles" in screen, "the fallback omitted the text chart"
                assert bottom_plot in screen, "the bottom plot row was clipped"
                assert "█ up  ░ down  ─ flat" in screen, "the chart legend was clipped"

    asyncio.run(Interact())


@TERMINAL
def test_ScrollPaneFocusRequiresOverflow(monkeypatch) -> None:
    """Wrap directly between marked fields and keep keyboard scrolling on narrow screens."""

    from textual.widgets import Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.setenv("NO_COLOR", "1")

    async def Interact() -> None:
        """Exercise actual Tab and scroll bindings as the workspace reflows."""

        app = Workbench(preview="png")

        async with app.run_test(size=(120, 32)) as pilot:
            status = app.query_one("#status", Static)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready")

            for columns, rows in ((120, 32), (80, 24)):
                await pilot.resize_terminal(columns, rows)
                await pilot.press("shift+tab")
                assert app.focused.id == "preset", "reverse Tab stopped between Seed and Preset JSON"
                assert "> Preset JSON" in "\n".join(_VisibleScreen(app)), "the preset focus marker was invisible"
                await pilot.press("tab")
                assert app.focused.id == "seed", "Tab stopped between Preset JSON and Seed"
                assert "> Seed" in "\n".join(_VisibleScreen(app)), "the seed focus marker was invisible"

            await pilot.press("shift+tab", "shift+tab")
            assert app.focused.id == "output", "reverse Tab skipped the output prefix"
            assert "> Output prefix " in "\n".join(_VisibleScreen(app)), "the output focus marker was invisible"
            await pilot.press("tab", "tab")
            assert "> Output prefix" not in "\n".join(_VisibleScreen(app)), "the output marker persisted after leaving the field"
            await pilot.resize_terminal(60, 24)
            await pilot.press("shift+tab")
            assert app.focused.id == "body", "the overflowing workspace lost keyboard scrolling"
            assert "> Scroll workspace" in "\n".join(_VisibleScreen(app)), "the scroll focus marker was invisible"
            await pilot.press("end")
            await _WaitFor(pilot, lambda: any("█ up  ░ down  ─ flat" in row for row in _VisibleScreen(app)))
            await pilot.press("f1", "escape")
            assert app.focused.id == "body", "help did not restore focus to the scroll pane"
            await pilot.resize_terminal(80, 24)
            await _WaitFor(pilot, lambda: app.focused.id == "seed")
            await pilot.press("shift+tab")
            assert app.focused.id == "preset", "the scroll stop remained after widening the terminal"
            await pilot.resize_terminal(60, 24)
            await pilot.press("tab")
            assert app.focused.id == "body", "the scroll stop was missing before opening help"
            await pilot.press("f1")
            assert app.focused.id == "help", "F1 did not move focus into the command reference"
            await pilot.resize_terminal(80, 24)
            await pilot.press("escape")
            assert app.focused.id == "seed", "help restored focus to a scroll pane that now fits"
            assert "> Seed" in "\n".join(_VisibleScreen(app)), "the restored field focus was invisible"

    asyncio.run(Interact())


@TERMINAL
def test_PNGPreviewWithoutExtra(monkeypatch) -> None:
    """Keep the text preview usable without the optional graphics widget."""

    from pricegenerator.workbench import png

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(png, "find_spec", lambda name: None if name == "textual_image" else find_spec(name))
    assert png.ProbeImageWidget() == (None, "PNG needs [terminal-png]"), "missing extra was not explained"


@TERMINAL
def test_PNGProbeUsesOnlySixel(monkeypatch) -> None:
    """Keep the text chart for a Kitty-only capability result."""

    pytest.importorskip("resvg_py")
    renderable = pytest.importorskip("textual_image.renderable")
    widgets = pytest.importorskip("textual_image.widget")

    from pricegenerator.workbench.png import ProbeImageWidget

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(renderable, "Image", renderable.TGPImage)
    assert ProbeImageWidget() == (None, "PNG needs Sixel"), "Kitty must use the text preview"
    monkeypatch.setattr(renderable, "Image", renderable.SixelImage)
    assert ProbeImageWidget() == (widgets.SixelImage, ""), "Sixel should enable the native widget"


@TERMINAL
def test_PNGProbeRestoresWindowsOutputMode(monkeypatch) -> None:
    """Enable Windows output processing for detection and restore it on failure."""

    from pricegenerator.workbench.png import _VTOutput

    terminal = SimpleNamespace(isatty=lambda: True)
    observed = []

    def SetMode(stream, mode) -> bool:
        """Record a successful console mode change."""

        observed.append((stream, mode))

        return True

    api = SimpleNamespace(
        ENABLE_PROCESSED_OUTPUT=1, ENABLE_VIRTUAL_TERMINAL_PROCESSING=4,
        get_console_mode=lambda stream: 2, set_console_mode=SetMode,
    )
    monkeypatch.setitem(sys.modules, "textual.drivers.win32", api)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "__stdout__", terminal)

    with pytest.raises(ValueError, match="probe interrupted"), _VTOutput():
        raise ValueError("probe interrupted")

    assert observed == [(terminal, 7), (terminal, 2)], "the probe changed the user's Windows console mode"


@TERMINAL
def test_PNGPreviewWidget(monkeypatch) -> None:
    """Feed the real terminal widget a decoded PriceGenerator export."""

    pytest.importorskip("resvg_py")
    widgets = pytest.importorskip("textual_image.widget")

    from textual.widgets import Static

    from pricegenerator.workbench import app as workbench

    monkeypatch.setattr(workbench, "ProbeImageWidget", lambda: (widgets.SixelImage, ""))

    async def Interact() -> None:
        """Refresh real chart pixels and reflow the widget through the test driver."""

        app = workbench.Workbench(preview="png")

        async with app.run_test(size=(80, 24)) as pilot:
            preview = app.query_one("#preview", Static)
            image = app.query_one("#preview-image", widgets.SixelImage)
            await _WaitFor(pilot, lambda: image.image is not None)
            original = image.image.tobytes()
            width = image.region.width
            await pilot.press("end", "ctrl+u", "4", "2")
            assert "Stale preview" in preview.render().plain, "the displayed PNG lost its draft provenance"
            await pilot.press("f1")
            assert not app.query_one("#body").display, "the chart body remained visible in help"
            await pilot.press("escape")
            assert app.focused.id == "seed", "returning from help failed to restore focus"
            await pilot.press("f2")
            await _WaitFor(pilot, lambda: preview.render().plain == "Preview · PNG · First 48 of 150")
            assert image.image.tobytes() != original, "the edited draft did not change the rendered PNG"
            await pilot.resize_terminal(120, 32)
            assert image.region.width > width, "the PNG widget did not grow with the terminal"

            def RejectRaster(data):
                """Simulate an unavailable rasterizer during the next refresh."""

                raise OSError("rasterizer unavailable")

            monkeypatch.setattr(workbench, "RasterizePreview", RejectRaster)
            await pilot.press("f2")
            await _WaitFor(pilot, lambda: "PNG rendering failed" in preview.render().plain)
            assert not image.display and "candles" in preview.render().plain, "a failed export left stale pixels"

    asyncio.run(Interact())


@TERMINAL
def test_LongWarningProgressAndCancel(tmp_path, monkeypatch) -> None:
    """Exercise warning, pending cancellation, observed ETA and keyboard handling deterministically."""

    from textual.widgets import Static

    from pricegenerator.workbench.app import Workbench

    monkeypatch.chdir(tmp_path)
    release = Event()
    export_engines = []

    def Stream(config, destination, *, chunk_size, progress):
        """Hold the test worker between observed chunks until the keyboard test can cancel."""

        export_engines.append(config.rng_engine)
        destination.write_text("staged data", encoding="utf-8")
        progress(chunk_size, config.horizon)
        progress(2 * chunk_size, config.horizon)
        assert release.wait(10), "keyboard test did not release the staging worker"
        progress(3 * chunk_size, config.horizon)

    monkeypatch.setattr(streaming, "ExportScenario", Stream, raising=False)

    async def Interact() -> None:
        """Show a warning, then cancel the confirmed export with the retained draft intact."""

        app = Workbench(GenerationConfig(horizon=session.LONG_RUN, timeframe_seconds=60))

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            await _WaitFor(pilot, lambda: "Preview ready" in status.render().plain)
            await pilot.press("f3")
            assert "Long run" in status.render().plain and not list(tmp_path.iterdir()), "warning began writing without confirmation"
            await pilot.press("escape")
            assert "Long run cancelled" in status.render().plain, "Escape failed to disarm the warning"
            await pilot.press("f3", "tab", "tab", "tab", "tab", "tab", "enter", "down", "enter")
            assert "Draft changed" in status.render().plain, "changing the engine did not clear the pending confirmation"
            await pilot.press("enter", "up", "enter", "f3")
            assert "Long run" in status.render().plain and not export_engines, "restoring the engine reused an old confirmation"
            await pilot.press("enter", "down", "enter", "f3")
            assert "Long run" in status.render().plain and not export_engines, "the changed engine exported without a fresh confirmation"
            await pilot.press("f3")
            await _WaitFor(pilot, lambda: "20,000/100,000 candles · ETA" in status.render().plain)
            assert export_engines == ["pcg64"], "the confirmed export did not use the selected engine"
            await pilot.press("tab", "f2")
            assert app.focused.id == "output", "the worker blocked keyboard navigation"
            await pilot.press("escape")
            release.set()
            await _WaitFor(pilot, lambda: "Export cancelled" in status.render().plain)
            assert not list(tmp_path.iterdir()), "cancelled worker published or leaked files"

    try:
        asyncio.run(Interact())

    finally:
        release.set()


@TERMINAL
@LONG_SMOKE
def test_MillionCandleTerminalSmoke(tmp_path, monkeypatch, capsys) -> None:
    """Observe actual preview time, warning, ETA and completion using the streaming engine."""

    from pricegenerator.workbench.app import Workbench

    assert hasattr(streaming, "ExportScenario"), "the long smoke requires the streaming scenario implementation"
    monkeypatch.chdir(tmp_path)
    history: list[tuple[str, float]] = []

    class ObservedWorkbench(Workbench):
        """Observe only the statuses presented to the user."""

        def _ShowStatus(self, text: str) -> None:
            """Record the exact displayed estimate and actual completion time."""

            super()._ShowStatus(text)
            history.append((text, monotonic()))

    async def Interact(horizon: int, *, export: bool = False) -> None:
        """Measure the preview then exercise keyboard navigation during a full export."""

        history.clear()
        app = ObservedWorkbench(GenerationConfig(horizon=horizon, timeframe_seconds=60))

        async with app.run_test(size=(80, 24)) as pilot:
            await _WaitFor(pilot, lambda: next(((line, at) for line, at in history if line == "Preview ready"), None))
            preview_elapsed = history[-1][1] - next(at for line, at in history if line == "Generating preview…")

            with capsys.disabled():
                print(f"{horizon:,}-candle draft preview elapsed {preview_elapsed:.3f}s")

            if not export:
                return

            await pilot.press("f3")
            assert "Long run: 1,000,001 candles" in history[-1][0], "long-run warning was absent"
            await pilot.press("f3")
            await pilot.press("tab")
            await pilot.resize_terminal(120, 32)
            assert app.focused.id == "horizon", "keyboard focus was lost during the resize"
            await pilot.resize_terminal(80, 24)
            estimate = await _WaitFor(pilot, lambda: next((line for line, _ in history if "ETA" in line), ""), seconds=45)
            saved = await _WaitFor(pilot, lambda: next((line for line, _ in history if line.startswith("Saved ")), ""), seconds=180)

            with capsys.disabled():
                print(estimate)
                print(saved)

    asyncio.run(Interact(150))
    asyncio.run(Interact(1_000_001, export=True))
    assert any("0/1,000,001 candles · Estimating…" in line for line, _ in history), "ETA appeared before observing throughput"
    assert any("1,000,001/1,000,001 candles" in line for line, _ in history), "completion did not reach the total"
    manifest = json.loads((tmp_path / "scenario.json").read_text(encoding="utf-8"))
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["fingerprint"]), "missing full-series fingerprint"

    with (tmp_path / "scenario.csv").open(encoding="utf-8") as stream:
        assert sum(1 for _ in stream) == 1_000_002, "expected one header and exactly 1,000,001 candles"


@TERMINAL
def test_WaveKeyboardRecoveryAndReflow(tmp_path, monkeypatch):
    """Move from a valid preview through a broken reference and return without losing work."""

    from textual.widgets import Input, Static

    from pricegenerator.workbench.app import WaveLayoutTrial

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NO_COLOR", "1")

    async def Check():
        """Use visible status, selection and measured rows as completion signals."""

        async with WaveLayoutTrial().run_test(size=(80, 24)) as pilot:
            app = pilot.app

            def Screen():
                """Inspect the same clipped cells as a terminal user."""

                return "\n".join(strip.text for strip in app.screen._compositor.render_strips(app.size))

            await _WaitFor(pilot, lambda: "Wave editor · Compact" in Screen() and "48 of 300 calculated" in Screen())
            assert "F8 Fit" in Screen()
            await pilot.press("down", "f1")
            await pilot.press("escape")
            assert app.focused.id == "trial-phase-list"
            await pilot.press("p")
            app.screen.query_one("#wave-source", Input).value = "up:37,down:21,sideways:19"
            await pilot.press("enter")
            await _WaitFor(pilot, lambda: "77 bars" in Screen() and "F2 previews this scenario" in Screen())
            assert "48 of 300" not in Screen()
            await pilot.press("f2")
            await _WaitFor(pilot, lambda: "48 of 77 calculated" in Screen())
            before = app._draft.Snapshot()
            await pilot.press("f8")
            app.screen.query_one("#fit-reference", Input).value = "missing.csv"
            await pilot.press("enter")
            await _WaitFor(pilot, lambda: "Fit failed" in str(app.query_one("#trial-status", Static).content))
            assert "48 of 77 calculated" in Screen() and app._draft.Snapshot().spec == before.spec
            assert app.focused.id == "trial-phase-list"
            await pilot.resize_terminal(120, 32)
            await _WaitFor(pilot, lambda: "Wave editor · Split" in Screen())
            await pilot.press("f7")
            await _WaitFor(pilot, lambda: "Wave editor · Compact" in Screen())
            await pilot.press("f3")
            await _WaitFor(pilot, lambda: "Saved waves.csv" in Screen())
            assert (tmp_path / "waves.json").is_file()
            assert len((tmp_path / "waves.csv").read_bytes().splitlines()) == 78
            assert not (tmp_path / "missing.csv").exists()
            await pilot.press("ctrl+q")

    asyncio.run(Check())


@TERMINAL
def test_WavePNGPreviewUsesExactBoundedScenario(tmp_path, monkeypatch):
    """Render the canonical prefix, preserve it through layout changes and clear it on edits."""

    pytest.importorskip("resvg_py")
    pytest.importorskip("PIL")
    import pandas as pd
    from textual.widgets import Input, Static

    from pricegenerator.workbench import app as terminal

    class PreviewWidget(Static):
        """Measure PNG geometry through the same terminal widget interface."""

        image = None

        def get_content_width(self, container, viewport):
            """Use the region passed to the actual adapter."""

            return container.width

    monkeypatch.setattr(terminal, "ProbeImageWidget", lambda: (PreviewWidget, ""))
    monkeypatch.chdir(tmp_path)
    rendered = []
    rasterizer = terminal.RasterizePreview

    def Rasterize(data):
        """Record projected chart input and render the actual offline PNG."""

        rendered.append(data)
        return rasterizer(data)

    monkeypatch.setattr(terminal, "RasterizePreview", Rasterize)

    async def Check():
        """Use an editable draft with the experiment's sub-millisecond start."""

        app = terminal.WaveLayoutTrial("compact", preview="png")

        async with app.run_test(size=(80, 24)) as pilot:
            image = app.query_one("#trial-preview-image", PreviewWidget)
            caption = app.query_one("#trial-preview-caption", Static)
            status = app.query_one("#trial-status", Static)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready" and image.display)
            assert "Scenario OHLCV · 48 of 300 · PNG" in caption.render().plain
            assert image.image.size == (720, 440)
            assert app._preview.datetime.iat[0].microsecond == 123456
            expected = app._preview.assign(datetime=app._preview.datetime.dt.floor("ms"))
            pd.testing.assert_frame_equal(rendered[0], expected, check_exact=True)

            old_raster = image.image
            await pilot.resize_terminal(120, 32)
            await pilot.press("f7")
            assert image.display and image.image is old_raster, "Layout or resize replaced the frozen raster"
            assert app.focused.id == "trial-phase-list"
            assert len(rendered) == 1

            await pilot.press("p")
            app.screen.query_one("#wave-source", Input).value = "up:19,down:25,sideways:33"
            await pilot.press("enter")
            await _WaitFor(pilot, lambda: app._draft.Snapshot().spec.horizon == 77 and not image.display)
            assert image.image is None and not caption.display
            assert "F2 previews this scenario" in app.query_one("#trial-preview", Static).render().plain
            await pilot.press("f2")
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready" and image.display)
            assert "Scenario OHLCV · 48 of 77 · PNG" in caption.render().plain
            assert image.image is not old_raster and len(rendered) == 2
            assert [len(frame) for frame in rendered] == [48, 48]
            await pilot.press("ctrl+q")

    asyncio.run(Check())


@TERMINAL
@pytest.mark.parametrize("reason", ["PNG disabled by NO_COLOR", "PNG needs Sixel", "PNG rendering failed"])
def test_WavePreviewFallsBackToMeasuredText(monkeypatch, reason):
    """Keep the same prefix and navigation when probing or rasterization fails."""

    from textual.widgets import Static

    from pricegenerator.workbench import app as terminal

    if reason == "PNG disabled by NO_COLOR":
        monkeypatch.setenv("NO_COLOR", "1")

    elif reason == "PNG needs Sixel":
        monkeypatch.setattr(terminal, "ProbeImageWidget", lambda: (None, reason))

    else:
        class PreviewWidget(Static):
            """Expose image state where the requested backend normally writes."""

            image = None

        def Fail(_frame):
            """Simulate an unavailable raster backend after a successful probe."""

            raise OSError("test raster failure")

        monkeypatch.setattr(terminal, "ProbeImageWidget", lambda: (PreviewWidget, ""))
        monkeypatch.setattr(terminal, "RasterizePreview", Fail)

    async def Check():
        """Keep both measured OHLCV and the symbolic plan visible in either layout."""

        app = terminal.WaveLayoutTrial("split", preview="png")

        async with app.run_test(size=(80, 24)) as pilot:
            preview = app.query_one("#trial-preview", Static)
            status = app.query_one("#trial-status", Static)
            await _WaitFor(pilot, lambda: status.render().plain == "Preview ready" and reason in preview.render().plain)
            assert "Scenario OHLCV · 48 of 300" in preview.render().plain
            assert "█ up" in preview.render().plain
            await pilot.resize_terminal(120, 32)
            await pilot.press("f7")
            assert reason in preview.render().plain and app.focused.id == "trial-phase-list"
            await pilot.press("ctrl+q")

    asyncio.run(Check())
