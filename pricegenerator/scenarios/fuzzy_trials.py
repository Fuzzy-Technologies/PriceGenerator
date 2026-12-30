"""Evaluate explicitly supplied scenario changes with a frozen offline trial policy."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass, replace

import pandas as pd

from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios.fuzzy_targets import PhaseTargets, ScenarioScore, ScoreScenario
from pricegenerator.scenarios.plan import CompileScenario, ScenarioPlan
from pricegenerator.scenarios.spec import PhaseSpec, ScenarioSpec, _Finite, _Integer
from pricegenerator.streaming import GenerateChunks


_DRIFT = "drift_log_return_per_bar"
_SUPPORTED = {_DRIFT, "volatility_log_return_per_bar", "volume_base", "volume_log_sigma",
              "volume_persistence", "volume_return_coupling"}


@dataclass(frozen=True, slots=True)
class ControlBound:
    """Unlock one phase field within an inclusive, finite numeric interval."""

    phase: int
    field: str
    minimum: float
    maximum: float

    def __post_init__(self) -> None:
        """Require a supported field and a finite ordered interval."""

        _Integer(self.phase, "control phase", 0)

        if not isinstance(self.field, str) or self.field not in _SUPPORTED:
            raise ValueError(f"unsupported tunable field: {self.field!r}")

        minimum = _Finite(self.minimum, "control minimum")
        maximum = _Finite(self.maximum, "control maximum")

        if minimum > maximum:
            raise ValueError("control bounds must increase")

        object.__setattr__(self, "minimum", minimum)
        object.__setattr__(self, "maximum", maximum)


@dataclass(frozen=True, slots=True)
class ControlChange:
    """Request an absolute replacement for one field of a zero-based phase."""

    phase: int
    field: str
    value: float

    def __post_init__(self) -> None:
        """Validate the requested value without granting permission to change it."""

        _Integer(self.phase, "change phase", 0)

        if not isinstance(self.field, str) or not self.field:
            raise ValueError("change field must be a nonempty string")

        object.__setattr__(self, "value", _Finite(self.value, "change value"))


@dataclass(frozen=True, slots=True)
class TrialResult:
    """Record one baseline or candidate outcome. The baseline uses index zero."""

    index: int
    changes: tuple[ControlChange, ...]
    status: str
    plan_fingerprint: str | None = None
    output_fingerprint: str | None = None
    score: ScenarioScore | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class TuningReport:
    """Keep the chosen eligible scenario and the complete ordered trial trace."""

    baseline: ScenarioSpec
    bounds: tuple[ControlBound, ...]
    targets: PhaseTargets
    trial_budget: int
    trials: tuple[TrialResult, ...]
    selected_index: int | None
    selected_spec: ScenarioSpec | None
    stop_reason: str

    def ToDict(self) -> dict:
        """Return versioned standard JSON values without serializing runtime objects."""

        return {"kind": "fuzzy_wave_trials", "version": 1, "objective_version": 1,
                "candidate_source": "caller", "search_rng": "none", "convergence_objective": 0.0,
                "tie_break": "first_eligible", "baseline": self.baseline.ToDict(),
                "targets": self.targets.ToDict(), "bounds": [asdict(bound) for bound in self.bounds],
                "trial_budget": self.trial_budget, "trials": [asdict(trial) for trial in self.trials],
                "selected_index": self.selected_index,
                "selected_spec": self.selected_spec.ToDict() if self.selected_spec is not None else None,
                "stop_reason": self.stop_reason}


class _TrialCancelled(Exception):
    """Stop a trial before publishing any partial evaluation in its report."""


def _ReplaceControls(phase: PhaseSpec, changes: dict[str, float]) -> PhaseSpec:
    """Use the stochastic model's existing parameter validators for each replacement."""

    waves = replace(phase.waves, **{name: value for name, value in changes.items() if name != _DRIFT})

    return replace(phase, drift_log_return_per_bar=changes.get(_DRIFT, phase.drift_log_return_per_bar), waves=waves)


def _BoundsByCoordinate(spec: ScenarioSpec, bounds: tuple[ControlBound, ...]) -> dict[tuple[int, str], ControlBound]:
    """Require controls, bounds and baseline values to agree before any trial runs."""

    if not isinstance(bounds, tuple) or any(type(bound) is not ControlBound for bound in bounds):
        raise ValueError("bounds must be a tuple of ControlBound values")

    by_coordinate = {}

    for bound in bounds:
        key = (bound.phase, bound.field)

        if bound.phase >= len(spec.phases) or key in by_coordinate:
            raise ValueError("unlocked control refers to an unknown phase or repeats a bound")

        phase = spec.phases[bound.phase]
        current = phase.drift_log_return_per_bar if bound.field == _DRIFT else getattr(phase.waves, bound.field)

        if not bound.minimum <= current <= bound.maximum:
            raise ValueError(f"baseline value is outside the bounds for phase {bound.phase} {bound.field}")

        _ReplaceControls(phase, {bound.field: bound.minimum})
        _ReplaceControls(phase, {bound.field: bound.maximum})
        by_coordinate[key] = bound

    return by_coordinate


def _Propose(spec: ScenarioSpec, controls: dict[tuple[int, str], ControlBound],
             proposal: tuple[ControlChange, ...]) -> ScenarioSpec:
    """Apply one explicit bounded edit while preserving all unrelated inputs."""

    if not proposal:
        raise ValueError("a proposal must contain at least one control change")

    by_phase = {}

    for change in proposal:
        bound = controls.get((change.phase, change.field))

        if bound is None:
            raise ValueError(f"locked or unsupported control: phase {change.phase} {change.field}")

        if not bound.minimum <= change.value <= bound.maximum:
            raise ValueError(f"proposal is outside the bounds for phase {change.phase} {change.field}")

        fields = by_phase.setdefault(change.phase, {})

        if change.field in fields:
            raise ValueError(f"proposal repeats phase {change.phase} {change.field}")

        fields[change.field] = change.value

    phases = list(spec.phases)

    for index, fields in by_phase.items():
        phases[index] = _ReplaceControls(phases[index], fields)

    return replace(spec, phases=tuple(phases))


def _Evaluate(plan: ScenarioPlan, targets: PhaseTargets, chunk_size: int,
              cancelled: Callable[[], bool] | None) -> tuple[ScenarioScore, str]:
    """Generate and measure one complete ordinary path, keeping only that path in memory."""

    def CheckCancelled() -> None:
        """Observe cooperative cancellation at a bounded work boundary."""

        if cancelled is not None and cancelled():
            raise _TrialCancelled

    CheckCancelled()
    frames = []

    with closing(GenerateChunks(plan, chunk_size=chunk_size)) as chunks:
        for frame in chunks:
            CheckCancelled()
            frames.append(frame)

    data = pd.concat(frames, ignore_index=True)
    CheckCancelled()
    score = ScoreScenario(plan.configuration, data, targets)
    CheckCancelled()
    digest = Fingerprint(data)
    CheckCancelled()

    return score, digest


def _RunTrial(index: int, plan: ScenarioPlan, changes: tuple[ControlChange, ...], targets: PhaseTargets,
              chunk_size: int, cancelled: Callable[[], bool] | None) -> TrialResult:
    """Translate a model, scorer or cancellation outcome into a trial record."""

    try:
        score, digest = _Evaluate(plan, targets, chunk_size, cancelled)

    except _TrialCancelled:
        return TrialResult(index, changes, "cancelled", plan_fingerprint=plan.fingerprint)

    except ValueError as error:
        return TrialResult(index, changes, "rejected", plan_fingerprint=plan.fingerprint, reason=str(error))

    status = "assessed" if score.objective is not None else "unassessable"
    reason = "incomplete target coverage" if score.objective is None else None

    return TrialResult(index, changes, status, plan.fingerprint, digest, score, reason)


def RunTuningExperiment(
    spec: ScenarioSpec, targets: PhaseTargets, *, bounds: tuple[ControlBound, ...] = (),
    proposals: tuple[tuple[ControlChange, ...], ...] = (), trial_budget: int = 1,
    chunk_size: int = 10_000, cancelled: Callable[[], bool] | None = None,
) -> TuningReport:
    """Evaluate a baseline and declared proposals without an automatic candidate search.

    The baseline and each attempted proposal use one budget slot, including
    rejected proposals. Every proposal edits the original baseline. Trial
    order is caller order, ties keep the earlier incumbent and a zero
    objective ends the experiment. No seed,
    phase length, clock, event, or locked field can change. Zero proposals
    returns the baseline evidence while the automatic proposal API is pending.
    """

    if type(spec) is not ScenarioSpec or type(targets) is not PhaseTargets:
        raise TypeError("RunTuningExperiment requires a ScenarioSpec and PhaseTargets")

    if spec.phases[0].target_fraction is not None:
        raise ValueError("fuzzy trials require stochastic waves_v1 phases")

    _Integer(trial_budget, "trial_budget", 1)
    _Integer(chunk_size, "chunk_size", 1)

    if not isinstance(proposals, tuple) or any(not isinstance(proposal, tuple) or any(
        type(change) is not ControlChange for change in proposal
    ) for proposal in proposals):
        raise ValueError("proposals must contain tuples of ControlChange values")

    if cancelled is not None and not callable(cancelled):
        raise TypeError("cancelled must be callable")

    targets.ValidateAgainst(spec)
    controls = _BoundsByCoordinate(spec, bounds)
    baseline = _RunTrial(0, CompileScenario(spec), (), targets, chunk_size, cancelled)
    trials = [baseline]
    best_index = best_spec = best_score = None

    def Finish(reason: str) -> TuningReport:
        """Freeze the currently eligible selection and trace."""

        return TuningReport(spec, bounds, targets, trial_budget, tuple(trials), best_index, best_spec, reason)

    if baseline.status == "cancelled":
        return Finish("cancelled")

    if baseline.status == "rejected":
        return Finish("baseline_rejected")

    if baseline.score.objective is None:
        return Finish("missing_baseline_coverage")

    best_index, best_spec, best_score = 0, spec, baseline.score.objective

    if best_score == 0:
        return Finish("target_met")

    if not proposals:
        return Finish("proposal_api_unavailable")

    for index, changes in enumerate(proposals, start=1):
        if index >= trial_budget:
            return Finish("budget_exhausted")

        if cancelled is not None and cancelled():
            return Finish("cancelled")

        try:
            candidate = _Propose(spec, controls, changes)

        except ValueError as error:
            trials.append(TrialResult(index, changes, "rejected", reason=str(error)))

            continue

        trial = _RunTrial(index, CompileScenario(candidate), changes, targets, chunk_size, cancelled)
        trials.append(trial)

        if trial.status == "cancelled":
            return Finish("cancelled")

        objective = trial.score.objective if trial.score is not None else None

        if objective is not None and objective < best_score:
            best_index, best_spec, best_score = index, candidate, objective

            if best_score == 0:
                return Finish("target_met")

    if not any(trial.status == "assessed" for trial in trials[1:]):
        return Finish("no_eligible_candidates")

    return Finish("improved" if best_index != 0 else "no_improvement")
