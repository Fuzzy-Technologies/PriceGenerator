"""Edit validated wave configurations independently of the terminal widgets."""

from bisect import bisect_right
from dataclasses import dataclass, replace
import json

from pricegenerator.scenarios import PhaseSpec, ScenarioSpec


@dataclass(frozen=True, slots=True)
class WaveFitEvidence:
    """Keep the original fitted scenario and detached read-only provenance."""

    spec: ScenarioSpec
    reference: str
    mode: str
    _diagnostics: str

    def Diagnostics(self) -> dict:
        """Read a detached copy without exposing mutable draft state."""

        return json.loads(self._diagnostics)


@dataclass(frozen=True, slots=True)
class WaveSnapshot:
    """Keep one complete scenario and its editor selection and focus."""

    spec: ScenarioSpec
    selected: int
    focus: str
    fit: WaveFitEvidence | None = None
    fitted_phases: tuple[int | None, ...] = ()


class WaveDraft:
    """Apply one fully validated edit per revision and keep snapshots for undo."""

    def __init__(self, spec: ScenarioSpec, *, focus: str = "phases") -> None:
        """Start at the first phase of a validated configuration."""

        if type(spec) is not ScenarioSpec:
            raise TypeError("WaveDraft requires a ScenarioSpec")

        self._snapshot = WaveSnapshot(spec, 0, focus)
        self._revision = 0
        self._undo: list[WaveSnapshot] = []

    def Snapshot(self) -> WaveSnapshot:
        """Return the immutable configuration, selection and focus."""

        return self._snapshot

    def Revision(self) -> int:
        """Return a monotonic revision changed by edits and undo, never navigation."""

        return self._revision

    def Select(self, index: int) -> None:
        """Select an existing phase without creating an undo entry."""

        if type(index) is not int or not 0 <= index < len(self._snapshot.spec.phases):
            raise ValueError("Select an existing phase")

        self._snapshot = replace(self._snapshot, selected=index)

    def Focus(self, focus: str) -> None:
        """Track the logical editor control to restore if an edit is undone."""

        self._snapshot = replace(self._snapshot, focus=focus)

    def _Commit(self, spec: ScenarioSpec, selected: int, *, fit: WaveFitEvidence | None = None,
                fitted_phases: tuple[int | None, ...] = ()) -> bool:
        """Publish a specification only after the caller has validated the full edit."""

        snapshot = WaveSnapshot(spec, selected, self._snapshot.focus, fit, fitted_phases)

        if snapshot == self._snapshot:
            return False

        self._undo.append(self._snapshot)
        self._snapshot = snapshot
        self._revision += 1

        return True

    def _ReplacePhases(self, rows: list[tuple[int | None, PhaseSpec]], selected: int) -> bool:
        """Retain scheduled events at their original phase-relative start positions."""

        spec = self._snapshot.spec
        intervals = spec.PhaseIntervals()
        stops = tuple(stop for _, stop in intervals)
        new_positions = {}
        offset = 0

        for original, phase in rows:
            if type(phase) is not PhaseSpec:
                raise ValueError("Every editor row must contain a PhaseSpec")

            if original is not None:
                new_positions[original] = (offset, phase.bars)

            offset += phase.bars

        events = []

        for event in spec.events:
            original = bisect_right(stops, event.start_bar)
            relative_start = event.start_bar - intervals[original][0]
            position = new_positions.get(original)

            if position is None or relative_start >= position[1]:
                raise ValueError(f"Edit would orphan a {event.kind} event in phase {original + 1}")

            events.append(replace(event, start_bar=position[0] + relative_start))

        updated = replace(spec, phases=tuple(phase for _, phase in rows), horizon=None, events=tuple(events))
        fit = self._snapshot.fit
        fitted_phases = ()

        if fit is not None:
            fitted_phases = tuple(self._snapshot.fitted_phases[original] if original is not None else None
                                  for original, _ in rows)

        return self._Commit(updated, selected, fit=fit, fitted_phases=fitted_phases)

    def Add(self, phase: PhaseSpec) -> bool:
        """Insert a new phase immediately after the selected phase."""

        selected = self._snapshot.selected + 1
        rows = list(enumerate(self._snapshot.spec.phases))
        rows.insert(selected, (None, phase))

        return self._ReplacePhases(rows, selected)

    def Edit(self, phase: PhaseSpec) -> bool:
        """Replace the selected phase while keeping its event anchor."""

        selected = self._snapshot.selected
        rows = list(enumerate(self._snapshot.spec.phases))
        rows[selected] = (selected, phase)

        return self._ReplacePhases(rows, selected)

    def Duplicate(self) -> bool:
        """Copy the selected phase's controls and leave its events on the original."""

        return self.Add(self._snapshot.spec.phases[self._snapshot.selected])

    def Move(self, offset: int) -> bool:
        """Move the selected phase one position and keep it selected."""

        selected = self._snapshot.selected
        rows = list(enumerate(self._snapshot.spec.phases))

        if type(offset) is not int or offset not in (-1, 1):
            raise ValueError("Move a phase one position up or down")

        target = selected + offset

        if not 0 <= target < len(rows):
            return False

        rows[selected], rows[target] = rows[target], rows[selected]

        return self._ReplacePhases(rows, target)

    def Remove(self) -> bool:
        """Delete one phase and select the nearest surviving row."""

        selected = self._snapshot.selected
        rows = list(enumerate(self._snapshot.spec.phases))

        if len(rows) == 1:
            raise ValueError("Keep at least one phase")

        del rows[selected]

        return self._ReplacePhases(rows, min(selected, len(rows) - 1))

    def Paste(self, source: str) -> bool:
        """Replace all drift phases with validated shorthand as one edit."""

        from pricegenerator.scenarios.waves import ParseWaves

        incoming = ParseWaves(source)
        current = self._snapshot.spec.phases

        if current[0].target_fraction is not None:
            raise ValueError("Wave shorthand sets log drift. Edit the target phases individually.")

        rows = [
            (index, replace(phase, waves=current[index].waves)) if index < len(current) else (None, phase)
            for index, phase in enumerate(incoming)
        ]

        return self._ReplacePhases(rows, min(self._snapshot.selected, len(rows) - 1))

    def Open(self, spec: ScenarioSpec) -> bool:
        """Replace the entire configuration while keeping the previous snapshot undoable."""

        if type(spec) is not ScenarioSpec:
            raise TypeError("Wave preset must contain a ScenarioSpec")

        return self._Commit(spec, min(self._snapshot.selected, len(spec.phases) - 1))

    def ApplyFit(self, spec: ScenarioSpec, diagnostics: dict, *, reference: str) -> bool:
        """Apply the complete fit and all original phase evidence as one undoable edit."""

        if type(spec) is not ScenarioSpec:
            raise TypeError("Wave editor fitting requires an editable ScenarioSpec")

        if not isinstance(diagnostics, dict) or diagnostics.get("kind") != "scenario_fit" or (
            type(diagnostics.get("version")) is not int or diagnostics["version"] != 1
        ):
            raise ValueError("Unsupported wave fit diagnostics")

        mode = diagnostics.get("mode")
        shape = diagnostics.get("shape")
        statistics = diagnostics.get("statistics")

        if mode not in ("statistical", "shape") or not isinstance(shape, dict) or not isinstance(shape.get("phases"), list):
            raise ValueError("Wave fit diagnostics require shape evidence for an editable fit")

        if mode == "statistical" and (not isinstance(statistics, dict) or not isinstance(statistics.get("phases"), list)):
            raise ValueError("Statistical wave fit diagnostics require phase estimates")

        if mode == "shape" and statistics is not None:
            raise ValueError("Shape fit diagnostics cannot include statistical estimates")

        count = len(spec.phases)

        if len(shape["phases"]) != count or (mode == "statistical" and len(statistics["phases"]) != count):
            raise ValueError("Fit evidence does not match the scenario phase count")

        recorded = json.dumps(diagnostics, allow_nan=False, sort_keys=True)
        evidence = WaveFitEvidence(spec, reference, mode, recorded)

        return self._Commit(spec, min(self._snapshot.selected, count - 1), fit=evidence, fitted_phases=tuple(range(count)))

    def Undo(self) -> bool:
        """Restore the prior scenario, selection and focus as a new revision."""

        if not self._undo:
            return False

        self._snapshot = self._undo.pop()
        self._revision += 1

        return True
