"""Exercise genuine wave previews, frozen exports and worker lifecycle."""

import asyncio
from dataclasses import replace
import json
from threading import Event

import pandas as pd
import pytest

from pricegenerator.io import ReadCSV
from pricegenerator.rendering.api import Chart
from pricegenerator.scenarios import CompileScenario, PhaseSpec, ScenarioSpec
from pricegenerator.streaming import ExportScenario, ReplayToCSV
from pricegenerator.workbench.session import MakePreview, PrepareExport, RunExport


def _Scenario(lengths=(37, 21, 19)):
    """Use explicit targets with the first transition inside the bounded preview."""

    return ScenarioSpec(tuple(PhaseSpec(bars, target_fraction=target)
                              for bars, target in zip(lengths, (0.08, -0.06, 0), strict=True)), seed=0)


def test_WavePreviewIsTheFirst48OfTheUnmodifiedFullPlan(tmp_path):
    """Compare the preview to the actual CSV and an independent price oracle."""

    plan = CompileScenario(_Scenario())
    preview = MakePreview(plan)
    destination = tmp_path / "complete.csv"
    ExportScenario(plan, destination, chunk_size=37)

    assert len(preview) == 48 and plan.horizon == 77, "Preview changed the full horizon"
    assert preview["close"].iloc[36] == pytest.approx(108, rel=1e-10), "First phase target was evaluated on a shortened plan"
    assert preview["close"].iloc[47] == pytest.approx(108 * 0.94 ** (11 / 21), rel=1e-10), "The falling phase got a different duration"
    pd.testing.assert_frame_equal(preview, ReadCSV(destination).iloc[:48], check_exact=True)


def test_WorkbenchExportsTheFrozenPlanWhileTheDraftChanges(tmp_path, monkeypatch):
    """Drive F3/F4 from a terminal and compare their artifacts to the public APIs."""

    pytest.importorskip("textual")
    from textual.widgets import Input, Static

    from pricegenerator.workbench import app as terminal

    spec = _Scenario()
    plan = CompileScenario(spec)
    baseline = tmp_path / "baseline.csv"
    baseline_manifest = ExportScenario(plan, baseline)
    baseline_html = tmp_path / "baseline.html"
    Chart(ReadCSV(baseline), baseline_html, view=False)
    entered, release = Event(), Event()
    jobs = []

    def ParkFirstExport(job, cancelled, progress):
        """Pause F3 after state capture and let the real exporter publish afterward."""

        jobs.append(job)

        if len(jobs) == 1:
            entered.set()
            assert release.wait(12), "Test never released the frozen worker"

        return RunExport(job, cancelled, progress)

    monkeypatch.setattr(terminal, "RunExport", ParkFirstExport)

    async def Check():
        """Edit through the keyboard while F3 runs, then export HTML after undo."""

        async with terminal.WaveLayoutTrial("compact", spec=spec).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(app._preview) == 48 and app._preview_revision == app._draft.Revision(), "The initial preview has stale provenance"
            output = app.query_one("#trial-output", Input)
            output.value = str(tmp_path / "frozen")
            await pilot.press("f3")

            try:
                assert await asyncio.to_thread(entered.wait, 8), "F3 did not start a worker"
                await pilot.press("enter")
                await pilot.pause()
                app.screen.query_one("#wave-bars", Input).value = "39"
                await pilot.press("enter")
                await pilot.pause()
                assert app._draft.Snapshot().spec.horizon == 79 and jobs[0].config == plan, "Editing changed the in-flight full plan"

            finally:
                release.set()

            await app.workers.wait_for_complete()
            await pilot.pause()
            exported = tmp_path / "frozen.csv"
            manifest = json.loads((tmp_path / "frozen.json").read_text(encoding="utf-8"))
            assert exported.read_bytes() == baseline.read_bytes() and manifest == baseline_manifest, "F3 output differs from the direct frozen-plan export"
            replayed = tmp_path / "replay.csv"
            ReplayToCSV(manifest, replayed, chunk_size=48)
            assert replayed.read_bytes() == exported.read_bytes(), "F3 manifest failed to replay"

            await pilot.press("ctrl+z", "f7")
            await pilot.resize_terminal(120, 32)
            output.value = str(tmp_path / "chart")
            await pilot.press("f4")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert jobs[1].config == plan and (tmp_path / "chart.html").read_bytes() == baseline_html.read_bytes(), "F4 did not chart the full restored plan"
            assert "Saved" in app.query_one("#trial-status", Static).render().plain, "F4 omitted its success status"

    asyncio.run(Check())


def test_WavePreviewDebouncesRequestsAndDiscardsAnOldRevision(monkeypatch):
    """Control worker completion order to expose stale results and duplicate requests."""

    pytest.importorskip("textual")
    from pricegenerator.workbench import app as terminal

    first_entered, first_release = Event(), Event()
    latest_entered, latest_release = Event(), Event()
    requested = []

    def ParkPreviews(plan):
        """Keep old and latest work in flight until the test permits completion."""

        requested.append(plan.horizon)

        if len(requested) == 1:
            first_entered.set()
            assert first_release.wait(12), "Test never released the old preview"

        else:
            latest_entered.set()
            assert latest_release.wait(12), "Test never released the new preview"

        return MakePreview(plan)

    monkeypatch.setattr(terminal, "MakePreview", ParkPreviews)

    async def Check():
        """Queue two drafts and accept only the new preview at its own revision."""

        async with terminal.WaveLayoutTrial("split", spec=_Scenario()).run_test(size=(80, 24)) as pilot:
            app = pilot.app

            try:
                assert await asyncio.to_thread(first_entered.wait, 8), "Initial preview never started"
                await pilot.press("f2", "f2")
                app._draft.Add(PhaseSpec(1, target_fraction=0))
                await app._SyncDraft("Intermediate draft")
                await pilot.press("f2")
                app._draft.Edit(PhaseSpec(3, target_fraction=0))
                await app._SyncDraft("Latest draft")
                await pilot.press("f2", "f2")
                assert requested == [77], "Debounce started concurrent or duplicate preview workers"
                first_release.set()
                assert await asyncio.to_thread(latest_entered.wait, 8), "Latest pending preview never started"
                assert requested == [77, 80] and app._preview is None, "A superseded plan ran or displayed an old preview"

            finally:
                first_release.set()
                latest_release.set()

            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app._preview_revision == app._draft.Revision(), "Latest preview lost revision provenance"
            pd.testing.assert_frame_equal(app._preview, MakePreview(CompileScenario(app._draft.Snapshot().spec)), check_exact=True)

    asyncio.run(Check())


def test_WaveExportCancellationDiscardsStagingAndProtectsExistingFiles(tmp_path, monkeypatch):
    """Cancel after real progress, verify cleanup, and deny an overwrite in the UI."""

    pytest.importorskip("textual")
    from textual.widgets import Input, Static

    from pricegenerator.workbench import app as terminal

    entered, release = Event(), Event()
    jobs = []

    def ParkProgress(job, cancelled, progress):
        """Pause the real writer after generating staged candles."""

        jobs.append(job)

        def Observe(completed, total):
            """Provide a cancellation point after the staged writer emits progress."""

            progress(completed, total)

            if completed:
                entered.set()
                assert release.wait(12), "Test never released the cancelled worker"

        return RunExport(job, cancelled, Observe)

    monkeypatch.setattr(terminal, "RunExport", ParkProgress)

    async def Check():
        """Cancel via Esc and exercise destination preflight in the same session."""

        async with terminal.WaveLayoutTrial("compact", spec=_Scenario()).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            output = app.query_one("#trial-output", Input)
            output.value = str(tmp_path / "cancel")
            await pilot.press("f3")

            try:
                assert await asyncio.to_thread(entered.wait, 8), "The writer did not reach staged progress"
                await pilot.press("escape")
                assert app._cancelled.is_set() and not (tmp_path / "cancel.csv").exists(), "Esc failed to cancel before publishing"

            finally:
                release.set()

            async with asyncio.timeout(8):
                while app._export_worker is not None:
                    await pilot.pause(0.05)

            assert not list(tmp_path.iterdir()), "Cancelled staging left a published or partial file"
            status = app.query_one("#trial-status", Static)
            assert "Export cancelled" in status.render().plain, "Cancellation was reported as a completed run"
            existing = tmp_path / "cancel.csv"
            previous = b"existing\n"
            existing.write_bytes(previous)
            await pilot.press("f3")
            await pilot.pause()
            assert len(jobs) == 1 and existing.read_bytes() == previous, "The workbench overwrote an existing destination"
            assert "already exists" in status.render().plain, "The destination conflict was not shown"

    asyncio.run(Check())


def test_LongWaveExportRequiresConfirmationAndHtmlLimitStillApplies(tmp_path):
    """Verify long-run guards without running an expensive export."""

    pytest.importorskip("textual")
    from textual.widgets import Input, Static

    from pricegenerator.workbench import app as terminal

    spec = _Scenario((37, 21, 100_000))

    async def Check():
        """Disarm the warning when changing the destination and preserve the HTML limit."""

        async with terminal.WaveLayoutTrial("split", spec=spec).run_test(size=(120, 32)) as pilot:
            app = pilot.app
            output = app.query_one("#trial-output", Input)
            output.value = str(tmp_path / "first")
            await pilot.press("f3")
            await pilot.pause()
            assert app._pending_confirmation.config.horizon == spec.horizon and app._export_worker is None, "F3 started a long run without confirmation"
            output.value = str(tmp_path / "second")
            await pilot.pause()
            assert app._pending_confirmation is None, "A new destination retained the prior confirmation"
            await pilot.press("f4")
            await pilot.pause()
            status = app.query_one("#trial-status", Static).render().plain
            assert "25,000 candles" in status and app._export_worker is None, "F4 ignored the HTML limit"

    asyncio.run(Check())

    with pytest.raises(ValueError, match="25,000 candles"):
        PrepareExport(CompileScenario(replace(spec, seed=1)), str(tmp_path / "oversize"), html=True)
