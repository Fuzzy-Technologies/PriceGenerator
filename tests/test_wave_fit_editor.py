"""Exercise fit provenance, undo and the installed Workbench-to-CLI workflow."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event

import pandas as pd
import pytest

from pricegenerator.scenarios import CompileScenario, PhaseSpec, ScenarioSpec
from pricegenerator.scenarios.fit import FitScenario
from pricegenerator.scenarios.phase_estimates import PhaseFitOptions
from pricegenerator.scenarios.spec import WaveParameters
from pricegenerator.streaming import ExportScenario
from pricegenerator.workbench.fit import DescribeWaveFit
from pricegenerator.workbench.session import LoadPreset, MakePreview
from pricegenerator.workbench.waves import WaveDraft


@pytest.fixture
def reference_csv(tmp_path):
    """Export a known three-wave training path with some unavailable gap metrics."""

    parameters = WaveParameters(volatility_log_return_per_bar=0.003, wick_probability=0.55)
    phases = tuple(PhaseSpec(24, drift_log_return_per_bar=drift, waves=parameters) for drift in (0.014, -0.015, 0.0))
    spec = ScenarioSpec(phases, seed=7, initial_price=152)
    path = tmp_path / "reference.csv"
    ExportScenario(CompileScenario(spec), path)

    return path


def _InitialDraft():
    """Distinguish the prior editor state from any successful fit."""

    return ScenarioSpec((PhaseSpec(15, target_fraction=0.07), PhaseSpec(18, target_fraction=-0.04)),
                        seed=42, initial_price=250)


async def _OpenFit(pilot, reference, mode="statistical"):
    """Choose a local CSV and submit the same mode and seed as the CLI."""

    from textual.widgets import Input

    await pilot.press("f8")
    await pilot.pause()
    form = pilot.app.screen
    form.query_one("#fit-reference", Input).value = str(reference)
    assert form.query_one("#fit-mode", Input).value == "statistical", "The editor default differs from the CLI fit mode"
    form.query_one("#fit-mode", Input).value = mode
    assert form.query_one("#fit-seed", Input).value == "0", "The generation seed was inferred from the previous draft"
    await pilot.press("enter")
    await pilot.pause()


def test_ApplyFitAndManualEditsPreserveEvidenceAndAreIndividuallyUndoable(reference_csv):
    """Fit once, override one value, then restore both the evidence and prior draft."""

    result = FitScenario(reference_csv, seed=0, options=PhaseFitOptions(bootstrap_block_bars=2))
    diagnostics = result.Diagnostics()
    draft = WaveDraft(_InitialDraft(), focus="list")
    draft.Select(1)
    draft.Focus("preview")
    initial = draft.Snapshot()
    assert draft.ApplyFit(result.spec, diagnostics, reference=str(reference_csv)), "Fit did not replace the entire draft"
    fitted = draft.Snapshot()
    assert fitted.spec == result.spec and draft.Revision() == 1, "Fit did not commit the complete validated scenario once"

    report = DescribeWaveFit(fitted)
    assert "72 observations" in report and "fitted" in report and "assumed · fixed fallback" in report, "Fit origins or sample sizes are absent"
    assert "unavailable" in report and "95% interval" in report, "Unavailable estimates or measured uncertainty are absent"
    assert json.dumps(fitted.spec.ToDict(), indent=2, allow_nan=False) in report, "Fit report does not include the full editable configuration"
    diagnostics["observations"] = 1
    assert fitted.fit.Diagnostics()["observations"] == 72, "The fit snapshot retained an editable diagnostics object"

    selected = fitted.spec.phases[fitted.selected]
    assert draft.Edit(replace(selected, drift_log_return_per_bar=0.037)), "Manual override did not commit"
    edited = draft.Snapshot()
    assert edited.spec.phases[edited.selected].waves == selected.waves, "One override changed the other fitted parameters"
    assert edited.fit == fitted.fit, "Editing lost the original observations"
    manual = [line for line in DescribeWaveFit(edited).splitlines() if "manually overridden" in line]
    assert len(manual) == 1 and "drift_log_return_per_bar" in manual[0], "The report relabeled untouched estimates as manual"

    with pytest.raises(ValueError, match="require phase estimates"):
        invalid = result.Diagnostics() | {"statistics": None}
        draft.ApplyFit(result.spec, invalid, reference=str(reference_csv))

    assert draft.Snapshot() == edited and draft.Revision() == 2, "Invalid replacement changed state or history"
    assert draft.Undo() and draft.Snapshot() == fitted, "Undo did not restore the fitted controls and evidence"
    assert draft.Undo() and draft.Snapshot() == initial, "A second undo did not recover the complete pre-fit draft"


def test_FitReportShowsEachUnavailableReasonOnce(reference_csv):
    """Keep distinct explanations without repeating an unavailable observation reason."""

    result = FitScenario(reference_csv, seed=0)
    diagnostics = result.Diagnostics()
    estimates = diagnostics["statistics"]["phases"][0]["estimates"]
    missing = next(estimate for estimate in estimates if estimate["name"] == "scheduled_gap_rms")
    assert missing["interval_95"] is None
    assert missing["reason"] and missing["reason"] == missing["interval_reason"]
    draft = WaveDraft(_InitialDraft())
    draft.ApplyFit(result.spec, diagnostics, reference=str(reference_csv))
    line = next(line for line in DescribeWaveFit(draft.Snapshot()).splitlines() if line.startswith("scheduled_gap_rms ·"))
    assert line.count(missing["reason"]) == 1

    missing["interval_reason"] = "interval needs additional observations"
    draft.ApplyFit(result.spec, diagnostics, reference=str(reference_csv))
    line = next(line for line in DescribeWaveFit(draft.Snapshot()).splitlines() if line.startswith("scheduled_gap_rms ·"))
    assert missing["interval_reason"] in line and missing["reason"] in line


def test_ShapeFitKeepsTargetsSeparateFromStatisticalControls(reference_csv):
    """Apply a shape-only fit and display its residuals without invented estimates."""

    result = FitScenario(reference_csv, mode="shape")
    draft = WaveDraft(_InitialDraft())
    assert draft.ApplyFit(result.spec, result.Diagnostics(), reference=str(reference_csv)), "Shape fit was not accepted as a draft"
    report = DescribeWaveFit(draft.Snapshot())

    assert result.Diagnostics()["statistics"] is None and all(phase.target_fraction is not None for phase in result.spec.phases), "Shape fit used stochastic controls"
    assert "Shape fit · 72 observations" in report and "target_fraction" in report and "scripted_v1" in report, "Shape-only provenance or model was lost"
    assert "unavailable in shape mode" in report and "95% interval" not in report, "Shape mode displayed unsupported uncertainty"


def test_KeyboardFitReopenPreviewAndExportMatchSavedConfigInCli(tmp_path, reference_csv, monkeypatch):
    """Fit once from a local file, inspect and save it, then generate without history."""

    pytest.importorskip("textual")
    from textual.containers import VerticalScroll
    from textual.widgets import Input, Static

    from pricegenerator.workbench import app as terminal

    calls = []
    run_fit = terminal._FitReference

    def TrackFit(reference, *, mode, seed):
        """Verify the keyboard action calls the genuine shared service exactly once."""

        calls.append((reference, mode, seed))

        return run_fit(reference, mode=mode, seed=seed)

    monkeypatch.setattr(terminal, "_FitReference", TrackFit)
    saved_file = tmp_path / "fitted.json"
    exported = tmp_path / "terminal.csv"

    async def Check():
        """Use both layouts and the real staged terminal preview/export workflow."""

        async with terminal.WaveLayoutTrial("compact", spec=_InitialDraft()).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            await _OpenFit(pilot, reference_csv)
            await app.workers.wait_for_complete()
            await pilot.pause()
            fitted = app._draft.Snapshot()
            assert calls == [(reference_csv, "statistical", 0)], "The Workbench did not use one shared-service fit with explicit mode and seed"
            assert fitted.spec.horizon == 72 and fitted.spec.initial_price == 152 and app._draft.Revision() == 1, "Fit did not fill all settings in one revision"

            await pilot.press("f9")
            await pilot.pause()
            text = app.screen.query_one("#fit-details", Static).render().plain
            assert app.focused.id == "fit-report-scroll", "The report is not keyboard-scrollable"
            assert "72 observations" in text and "Complete scenario configuration" in text and "volume_log_sigma" in text, "The editor did not show estimate evidence and complete parameters"
            await pilot.press("pagedown")
            await pilot.pause()
            assert app.screen.query_one("#fit-report-scroll", VerticalScroll).scroll_y > 0, "The report did not scroll through its full configuration"
            await pilot.press("escape", "f5")
            await pilot.pause()
            app.screen.query_one("#wave-preset", Input).value = str(saved_file)
            await pilot.press("enter")
            await pilot.pause()
            assert LoadPreset(saved_file) == fitted.spec, "The saved fit lost hidden inputs"

            await pilot.press("ctrl+z")
            await pilot.pause()
            assert app._draft.Snapshot().spec == _InitialDraft() and app._draft.Snapshot().fit is None, "Undo did not restore the pre-fit draft"
            await pilot.resize_terminal(120, 32)
            await pilot.press("f7", "f6")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert app._layout == "split" and app._draft.Snapshot().spec == fitted.spec, "Reopening lost the fitted configuration"

            await pilot.press("f2")
            await app.workers.wait_for_complete()
            await pilot.pause()
            plan = CompileScenario(fitted.spec)
            pd.testing.assert_frame_equal(app._preview, MakePreview(plan), check_exact=True)
            app.query_one("#trial-output", Input).value = str(exported.with_suffix(""))
            await pilot.press("f3")
            await app.workers.wait_for_complete()
            await pilot.pause()
            manifest = json.loads(exported.with_suffix(".json").read_text(encoding="utf-8"))
            assert manifest["plan_fingerprint"] == plan.fingerprint, "F3 exported a different plan from the preview"

    asyncio.run(Check())

    # Keep the source history outside the generation directory to prove the preset is sufficient.
    portable = tmp_path / "portable"
    portable.mkdir()
    shutil.copyfile(saved_file, portable / "config.json")
    cli = subprocess.run([sys.executable, "-I", "-m", "pricegenerator", "generate", "--config", "config.json", "--output", "cli.csv"],
                         cwd=portable, capture_output=True, encoding="utf-8", timeout=30, check=False)
    assert cli.returncode == 0, cli.stderr
    assert (portable / "cli.csv").read_bytes() == exported.read_bytes(), "CLI generation from the saved fit changed the CSV"


@pytest.mark.parametrize("interrupt", ["edit", "cancel", "open edit form"])
def test_LateFitDoesNotReplaceNewEditsOrCancelledDrafts(reference_csv, monkeypatch, interrupt):
    """Delay a genuine fit result and exercise the revision and dialog guards."""

    pytest.importorskip("textual")
    from pricegenerator.workbench import app as terminal

    fitted = FitScenario(reference_csv, mode="shape")
    entered, release = Event(), Event()
    requests = []

    def ParkFit(reference, *, mode, seed):
        """Release a fitted result only after the editor has interrupted it."""

        requests.append((Path(reference), mode, seed))
        entered.set()
        assert release.wait(12), "Test never released the fitted result"

        return fitted.spec, fitted.Diagnostics()

    monkeypatch.setattr(terminal, "_FitReference", ParkFit)

    async def Check():
        """Ensure pending results cannot replace a current or in-progress draft."""

        async with terminal.WaveLayoutTrial("split", spec=_InitialDraft()).run_test(size=(120, 32)) as pilot:
            app = pilot.app
            await _OpenFit(pilot, reference_csv, "shape")

            try:
                assert await asyncio.to_thread(entered.wait, 8), "The shape fit worker did not start"

                if interrupt == "edit":
                    await pilot.press("d")

                elif interrupt == "cancel":
                    await pilot.press("escape")

                else:
                    await pilot.press("enter")

                await pilot.pause()
                expected = app._draft.Snapshot()

            finally:
                release.set()

            await app.workers.wait_for_complete()
            await pilot.pause()
            assert requests == [(reference_csv, "shape", 0)], "The editor launched duplicate or wrong-mode fits"
            assert app._draft.Snapshot() == expected and expected.fit is None, "Late fit replaced a draft after it was interrupted"

    asyncio.run(Check())


def test_InvalidReferenceLeavesThePreviousDraftVisible(tmp_path):
    """Read an invalid local replacement and keep the original snapshot intact."""

    pytest.importorskip("textual")
    from textual.widgets import Static

    from pricegenerator.workbench import app as terminal

    invalid = tmp_path / "invalid.csv"
    invalid.write_text("x,y\n1,2\n", encoding="utf-8")

    async def Check():
        """Report a genuine history validation error without an undo entry."""

        async with terminal.WaveLayoutTrial("compact", spec=_InitialDraft()).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            prior = app._draft.Snapshot()
            await _OpenFit(pilot, invalid)

            async with asyncio.timeout(8):
                while app._fit_worker is not None:
                    await pilot.pause(0.05)

            status = app.query_one("#trial-status", Static).render().plain
            assert status.startswith("Fit failed") and app._draft.Snapshot() == prior, "Invalid reference changed the editor state"
            assert app._draft.Revision() == 0, "Invalid reference created an undo step"

    asyncio.run(Check())
