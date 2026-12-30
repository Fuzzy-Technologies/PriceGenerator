"""Verify atomic wave editing, keyboard navigation and complete local presets."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from pricegenerator.scenarios import EventSpec, PhaseSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.spec import WaveParameters
from pricegenerator.scenarios.waves import WaveSyntaxError
from pricegenerator.workbench.session import LoadPreset, SavePreset
from pricegenerator.workbench.waves import WaveDraft


def _Scenario():
    """Use a draft containing a movable event and hidden coefficients."""

    phases = (PhaseSpec(3, drift_log_return_per_bar=0.01),
              PhaseSpec(4, drift_log_return_per_bar=-0.02, waves=WaveParameters(gap_probability=0.22, volume_base=320)),
              PhaseSpec(2, drift_log_return_per_bar=0))

    return ScenarioSpec(phases, events=(EventSpec("volume_multiplier", 4, 2, bars=2),),
                        instrument_id="XEU-λ", seed=0, initial_price=125)


def test_PhaseOperationsRenumberRangesAndKeepEventAnchors():
    """Add, duplicate, move, edit and remove phases without flattening hidden settings."""

    draft = WaveDraft(_Scenario())
    draft.Select(1)
    prior = draft.Snapshot()
    hidden = prior.spec.phases[1].waves

    assert draft.Duplicate(), "The selected phase was not duplicated"
    copied = draft.Snapshot()
    assert copied.selected == 2 and copied.spec.phases[2].waves == hidden, "Duplicate lost the hidden coefficients"
    assert copied.spec.events == prior.spec.events, "Duplicating phase controls changed the original scheduled event"
    assert copied.spec.PhaseIntervals() == ((0, 3), (3, 7), (7, 11), (11, 13)), "Intervals were not derived after duplicate"

    assert draft.Move(-1), "Selected phase did not move up"
    moved = draft.Snapshot()
    assert moved.selected == 1 and moved.spec.events[0].start_bar == 8, "Event did not move with its original phase"
    assert moved.spec.events[0].bars == 2, "Moving a phase changed the event duration"

    assert draft.Edit(replace(moved.spec.phases[1], bars=2)), "Phase length edit did not commit"
    assert draft.Snapshot().spec.PhaseIntervals() == ((0, 3), (3, 5), (5, 9), (9, 11)), "Editing length left stale intervals"
    assert draft.Snapshot().spec.events[0].start_bar == 6, "A preceding phase edit shifted the event's relative offset"

    assert draft.Remove(), "Removing the selected duplicate did not commit"
    assert draft.Snapshot().spec == prior.spec, "Removing the duplicate did not restore the original scenario"
    assert draft.Add(PhaseSpec(1, drift_log_return_per_bar=0)), "Adding a new phase did not commit"
    assert draft.Snapshot().spec.horizon == 10 and draft.Revision() == 5, "The revision or total failed to follow committed edits"


def test_UndoRestoresSelectionAndFocusWithoutReusingARevision():
    """Keep navigation outside history and preserve pre-edit metadata for undo."""

    draft = WaveDraft(_Scenario(), focus="list")
    draft.Select(1)
    draft.Focus("preview")
    prior = draft.Snapshot()
    assert draft.Revision() == 0, "Navigation marked the draft changed"

    assert draft.Duplicate(), "Expected an undoable edit"
    draft.Select(0)
    draft.Focus("list")
    assert draft.Undo(), "Undo did not find the prior edit"

    assert draft.Snapshot() == prior and draft.Revision() == 2, "Undo failed to restore draft, selection and focus at a new revision"
    assert not draft.Undo() and draft.Revision() == 2, "Undo created history for navigation or repeated an edit"


def test_OneInvalidPasteRowOrOrphanedEventPreservesTheDraft():
    """Reject a complete edit before changing any part of the current draft."""

    draft = WaveDraft(_Scenario())
    draft.Select(1)
    prior = draft.Snapshot()

    with pytest.raises(WaveSyntaxError, match="phase 2"):
        draft.Paste("up:5,down:no,sideways:6")

    with pytest.raises(ValueError, match="orphan.*phase 2"):
        draft.Paste("up:5")

    with pytest.raises(ValueError, match="orphan.*phase 2"):
        draft.Edit(replace(prior.spec.phases[1], bars=1))

    with pytest.raises(ValueError, match="orphan.*phase 2"):
        draft.Remove()

    assert draft.Snapshot() == prior and draft.Revision() == 0 and not draft.Undo(), "Rejected edit modified draft history"
    assert draft.Paste(r"/:5,\:6,-:7"), "Symbol shorthand did not commit as one edit"
    replacement = draft.Snapshot().spec

    assert replacement.PhaseIntervals() == ((0, 5), (5, 11), (11, 18)), "Valid paste did not update all ranges"
    assert replacement.phases[1].waves == prior.spec.phases[1].waves, "Paste erased hidden phase settings"
    assert replacement.events[0].start_bar == 6 and replacement.instrument_id == prior.spec.instrument_id, "Paste erased event anchors or global settings"
    assert draft.Undo() and draft.Snapshot() == prior, "Pasting required more than one undo"


def test_PresetRoundTripPreservesAllFieldsAndRejectsUnsupportedRecords(tmp_path):
    """Round-trip session timing, instrument, phase coefficients and ordinal events."""

    start = datetime(2026, 1, 1, 14, tzinfo=timezone.utc)
    next_session = start + timedelta(days=1, minutes=30)
    clock = SessionClockSpec((SessionWindow(start, start + timedelta(hours=3)),
                              SessionWindow(next_session, next_session + timedelta(hours=6))))
    spec = replace(_Scenario(), clock=clock)
    path = SavePreset(spec, tmp_path / "complete.json")

    assert json.loads(path.read_text(encoding="utf-8")) == spec.ToDict(), "The stored preset omitted full wave fields"
    assert LoadPreset(path) == spec, "The reopened preset changed hidden settings"

    with pytest.raises(FileExistsError, match="already exists"):
        SavePreset(spec, path)

    bogus = tmp_path / "invalid.json"
    invalid = spec.ToDict()
    invalid["phases"][1]["waves"]["unknown"] = 2
    bogus.write_text(json.dumps(invalid), encoding="utf-8")

    with pytest.raises(ValueError, match="phase 2 waves contains unsupported fields"):
        LoadPreset(bogus)

    target_draft = WaveDraft(ScenarioSpec((PhaseSpec(1, target_fraction=0),)))

    with pytest.raises(ValueError, match="Edit the target phases individually"):
        target_draft.Paste("up:5")

    with pytest.raises(ValueError, match="Keep at least one phase"):
        target_draft.Remove()


def test_KeyboardEditorPastesMovesAndReopensWithoutLosingFocus(tmp_path):
    """Operate both layouts with keyboard commands at the supported terminal sizes."""

    pytest.importorskip("textual")
    from textual.widgets import Input, ListView, Static

    from pricegenerator.workbench.app import WaveForm, WaveLayoutTrial

    async def Check():
        """Exercise the editor forms, rejection, undo and preset actions."""

        async with WaveLayoutTrial("compact", spec=_Scenario()).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            await pilot.press("down", "enter")
            await pilot.pause()
            form = app.screen
            assert isinstance(form, WaveForm) and form.query_one("#wave-bars", Input).value == "4", "Enter did not edit the selected phase"
            prior = app._draft.Snapshot()
            form.query_one("#wave-bars", Input).value = "0"
            await pilot.press("enter")
            await pilot.pause()
            assert app.screen is form and app._draft.Snapshot() == prior, "An invalid edit closed the form or changed the draft"
            form.query_one("#wave-bars", Input).value = "5"
            await pilot.press("enter")
            await pilot.pause()
            assert app._draft.Snapshot().spec.PhaseIntervals() == ((0, 3), (3, 8), (8, 10)), "The edited length did not renumber the list"

            await pilot.press("a")
            await pilot.pause()
            assert app.screen.query_one("#wave-bars", Input).value == "1", "Add did not expose a new phase form"
            await pilot.press("enter", "d", "shift+up", "delete")
            await pilot.pause()
            assert app._draft.Snapshot().spec.horizon == 11, "Keyboard add, duplicate, move or remove failed"
            await pilot.press("ctrl+z")
            await pilot.pause()
            assert app._draft.Snapshot().spec.horizon == 12, "Undo did not restore the removed phase"
            assert app.query_one(ListView).index == app._draft.Snapshot().selected, "Undo did not restore the highlighted phase"

            await pilot.press("f5")
            await pilot.pause()
            path = tmp_path / "keyboard.json"
            app.screen.query_one("#wave-preset", Input).value = str(path)
            await pilot.press("enter")
            await pilot.pause()
            saved = app._draft.Snapshot().spec
            assert LoadPreset(path) == saved, "F5 lost a hidden phase setting or event"

            await pilot.press("p")
            await pilot.pause()
            app.screen.query_one("#wave-source", Input).value = "up:8,unknown:3,sideways:4"
            await pilot.press("enter")
            await pilot.pause()
            reason = app.screen.query_one("#wave-form-error", Static).render().plain
            assert "phase 2" in reason and app._draft.Snapshot().spec == saved, "Invalid paste committed a partial list"
            await pilot.press("escape")
            await pilot.pause()
            assert app.query_one(ListView).has_focus, "Esc did not return focus to the phase list"

            await pilot.press("p")
            await pilot.pause()
            app.screen.query_one("#wave-source", Input).value = r"/:8,\:6,-:4"
            await pilot.press("enter")
            await pilot.pause()
            assert app._draft.Snapshot().spec.horizon == 18, "Valid paste did not replace the entire list"

            await pilot.resize_terminal(120, 32)
            await pilot.press("f7", "f6")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert app._layout == "split" and app._draft.Snapshot().spec == saved, "Switching layout or reopening lost the preset"
            assert app.query_one(ListView).index == app._draft.Snapshot().selected, "The list lost its selection after reopening"

            await pilot.press("tab", "d", "shift+tab", "ctrl+z")
            await pilot.pause()
            assert app.focused.id == "trial-preview" and app._draft.Snapshot().spec == saved, "Undo did not restore the prior keyboard focus"

    asyncio.run(Check())


def test_AutoLayoutFollowsWidthUntilManualChoice():
    """Keep the editor position and revision through automatic and explicit reflow."""

    pytest.importorskip("textual")
    from pricegenerator.workbench.app import WaveLayoutTrial

    async def Check():
        """Exercise the threshold itself and both supported terminal sizes."""

        async with WaveLayoutTrial().run_test(size=(80, 24)) as pilot:
            app = pilot.app
            await pilot.press("down")
            snapshot = app._draft.Snapshot()
            assert app._layout == "compact" and snapshot.selected == 1

            for width, expected in ((100, "split"), (99, "compact"), (120, "split")):
                await pilot.resize_terminal(width, 32)
                await pilot.pause()
                assert app._layout == expected
                assert app._draft.Snapshot() == snapshot
                assert app.focused.id == "trial-phase-list"

            await pilot.press("f7")
            assert app._layout == "compact"
            await pilot.resize_terminal(80, 24)
            await pilot.resize_terminal(120, 32)
            await pilot.pause()
            assert app._layout == "compact" and app._draft.Snapshot() == snapshot
            await pilot.press("f7")
            assert app._layout == "split"

    asyncio.run(Check())


def test_ResizeDuringPhaseReplacementDrawsOnlyMountedRows(monkeypatch):
    """Run a pending resize between registering the new items and mounting their labels."""

    pytest.importorskip("textual")
    from textual.widgets import Label, ListView

    from pricegenerator.workbench.app import WaveLayoutTrial

    async def Check():
        """Duplicate a phase, interrupt the rebuild, and verify the resulting selection."""

        async with WaveLayoutTrial().run_test(size=(80, 24)) as pilot:
            app = pilot.app
            rows = app.query_one("#trial-phase-list", ListView)
            extend = rows.extend
            interrupted = []

            def Extend(items):
                """Deliver the resize callback before the awaitable finishes mounting rows."""

                pending = extend(items)
                interrupted.append(len(rows.children))
                app._ApplyLayout()

                return pending

            monkeypatch.setattr(rows, "extend", Extend)
            await pilot.press("d")
            await pilot.pause()
            assert interrupted == [4], "The resize did not overlap the list replacement"
            assert rows.index == app._draft.Snapshot().selected == 1, "The duplicate lost keyboard selection"
            labels = [row.query_one(Label).render().plain for row in rows.children]
            assert labels[1].startswith("> 2") and "51–100" in labels[1], "The second row did not refresh after mounting"
            assert all(labels), "A phase row stayed blank after the resize"

    asyncio.run(Check())
