"""Verify bounded, deterministic wave trials with the real profile scorer."""

from dataclasses import replace
from hashlib import sha256
import json
from threading import Event

import pytest

from pricegenerator.models import GenerateWavesBatches
from pricegenerator.scenarios import CompileScenario, EventSpec, PhaseSpec, ScenarioSpec
from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets
from pricegenerator.scenarios.fuzzy_trials import ControlBound, ControlChange, RunTuningExperiment
from pricegenerator.scenarios.spec import WaveParameters
from pricegenerator.streaming import ExportScenario, ReplayToCSV


@pytest.fixture
def fuzzy_backend():
    """Require the real optional backend in the trial-oracle tests."""

    return pytest.importorskip("fuzzyroutines")


def _Scenario():
    """Use a strong direction with noise and independently fixed activity controls."""

    phase = PhaseSpec(12, drift_log_return_per_bar=-.01, waves=WaveParameters(volatility_log_return_per_bar=.001))

    return ScenarioSpec((phase,), seed=0, instrument_id="TRIAL-0", events=(EventSpec("volume_multiplier", 4, 1.3),))


def _Targets(minimum=.75, maximum=.75, *, start=1):
    """Select a directional score band with an independently known endpoint."""

    return PhaseTargets((PhaseTarget(0, start, 12, "pressure", minimum, maximum),),
                        observation_window=1, reference_window=1)


def _Drift(value):
    """Request a single explicit change within the test fixture's declared bound."""

    return (ControlChange(0, "drift_log_return_per_bar", value),)


DRIFT_BOUNDS = (ControlBound(0, "drift_log_return_per_bar", -.02, .02),)


def test_TrialUsesRealProfilesAlignedInnovationsAndOrdinaryReplay(tmp_path, fuzzy_backend):
    """Reject a locked edit and select a measured change without altering the draft."""

    spec = _Scenario()
    initial = spec.ToDict()
    report = RunTuningExperiment(spec, _Targets(), bounds=DRIFT_BOUNDS,
                                 proposals=((ControlChange(0, "seed", 1),), _Drift(.01)), trial_budget=3, chunk_size=3)
    baseline, rejected, improvement = report.trials

    assert spec.ToDict() == initial, "A trial mutated the original scenario"
    assert baseline.score.objective == pytest.approx(1.5), "Baseline direction was not measured"
    assert rejected.status == "rejected" and "locked" in rejected.reason and rejected.output_fingerprint is None, "A seed change was evaluated"
    assert improvement.score.objective == 0 and report.selected_index == 2 and report.stop_reason == "target_met", "The eligible path was not selected"
    selected = report.selected_spec
    assert selected == replace(spec, phases=(replace(spec.phases[0], drift_log_return_per_bar=.01),)), "A trial changed locked settings"

    traces = []

    for candidate in (spec, selected):
        digest = sha256()
        list(GenerateWavesBatches(CompileScenario(candidate), batch_size=3, innovation_trace=digest.update))
        traces.append(digest.hexdigest())

    assert traces[0] == traces[1], "The intervention changed the underlying Philox innovations"
    destination = tmp_path / "selected.csv"
    manifest = ExportScenario(CompileScenario(selected), destination, chunk_size=1)
    replay = tmp_path / "replay.csv"
    ReplayToCSV(manifest, replay, chunk_size=37)

    assert replay.read_bytes() == destination.read_bytes(), "The selected ordinary plan failed exact replay"
    assert manifest["plan_fingerprint"] == improvement.plan_fingerprint, "Selected plan differs from the measured trial"
    assert manifest["output_fingerprint"] == improvement.output_fingerprint, "Selected output differs from the measured trial"
    data = json.loads(json.dumps(report.ToDict(), allow_nan=False))
    assert data["selected_spec"] == selected.ToDict() and data["search_rng"] == "none", "The report cannot be read as standard JSON"


def test_TrialOrderAndTieBreakAreIndependentOfChunkSize(fuzzy_backend):
    """Treat an unreachable band as an observed miss and break equal scores by input order."""

    settings = {"bounds": DRIFT_BOUNDS, "proposals": (_Drift(.01), _Drift(.015)), "trial_budget": 3}
    reports = [RunTuningExperiment(_Scenario(), _Targets(.9, .95), chunk_size=size, **settings)
               for size in (1, 37, 48, 10_000)]
    reference = reports[0]

    assert all(report == reference for report in reports), "Chunk size changed trial order, scoring or fingerprints"
    assert reference.stop_reason == "improved" and reference.selected_index == 1, "A later equal score replaced the incumbent"
    assert reference.trials[1].score.objective == pytest.approx(.15), "The physically unreachable band was reported as attained"
    assert reference.trials[1].score.objective == reference.trials[2].score.objective, "The tie fixture no longer has equal objective scores"


@pytest.mark.parametrize(("proposals", "budget", "reason", "count"), [
    ((), 1, "proposal_api_unavailable", 1),
    ((_Drift(.01),), 1, "budget_exhausted", 1),
    ((_Drift(-.015),), 2, "no_improvement", 2),
    ((_Drift(.04),), 2, "no_eligible_candidates", 2),
    (((),), 2, "no_eligible_candidates", 2),
    (((ControlChange(0, "drift_log_return_per_bar", .01), ControlChange(0, "drift_log_return_per_bar", .02)),),
     2, "no_eligible_candidates", 2),
])
def test_BudgetAndUnavailableProposalsReturnExplicitStopReasons(proposals, budget, reason, count, fuzzy_backend):
    """Never infer a global search result from a finite proposal list or missing provider."""

    spec = _Scenario()
    report = RunTuningExperiment(spec, _Targets(), bounds=DRIFT_BOUNDS, proposals=proposals, trial_budget=budget)

    assert report.stop_reason == reason and len(report.trials) == count, "Trial budget or stop reason is inconsistent"
    assert report.selected_index == 0 and report.selected_spec == spec, "An unmeasured improvement displaced the baseline"


def test_WarmupAndUnsupportedOperationsDoNotCreateAnEligibleBaseline(fuzzy_backend):
    """Preserve full baseline evidence without confusing missing coverage with success."""

    spec = _Scenario()
    temporal = PhaseTargets((PhaseTarget(0, 1, 12, "pressure", .75, .75, operation="duration"),), observation_window=1)

    for targets in (_Targets(start=0), temporal):
        report = RunTuningExperiment(spec, targets, bounds=DRIFT_BOUNDS, proposals=(_Drift(.01),), trial_budget=2)

        assert report.stop_reason == "missing_baseline_coverage" and len(report.trials) == 1, "The experiment advanced despite an unassessable baseline"
        assert report.selected_index is None and report.selected_spec is None, "Missing evidence produced a recommendation"
        assert report.trials[0].score.phases[0].windows[0].reason is not None, "Missing coverage lost its cause"


def test_RejectIncompatibleControlsAndTargetsBeforeGeneration(monkeypatch, fuzzy_backend):
    """Fail early for scripted input, invalid bounds and undeclared target phases."""

    def Forbidden(*_args, **_kwargs):
        """Detect any accidental market generation after invalid input."""

        raise AssertionError("Invalid experiment reached generation")

    monkeypatch.setattr("pricegenerator.scenarios.fuzzy_trials.GenerateChunks", Forbidden)
    target_plan = ScenarioSpec((PhaseSpec(12, target_fraction=.08),))

    with pytest.raises(ValueError, match="requires stochastic|require stochastic"):
        RunTuningExperiment(target_plan, _Targets())

    with pytest.raises(ValueError, match="unsupported tunable field"):
        ControlBound(0, "seed", 0, 2)

    with pytest.raises(ValueError, match="outside the bounds"):
        RunTuningExperiment(_Scenario(), _Targets(), bounds=(ControlBound(0, "drift_log_return_per_bar", 0, .02),))

    with pytest.raises(ValueError, match="bounds must increase"):
        ControlBound(0, "volume_base", 50, 25)

    with pytest.raises(ValueError, match="outside its declared scenario phase"):
        outside = PhaseTargets((PhaseTarget(0, 1, 13, "pressure", .75, .75),))
        RunTuningExperiment(_Scenario(), outside)


def test_CancelledPathDoesNotReplaceTheEligibleBaseline(tmp_path, monkeypatch, fuzzy_backend):
    """Cancel while generating a candidate and retain the prior eligible plan and files."""

    from pricegenerator.scenarios import fuzzy_trials

    spec = _Scenario()
    cancelled = Event()
    real = fuzzy_trials.GenerateChunks

    def InterruptCandidate(plan, *, chunk_size):
        """Signal cancellation on a real model chunk from the edited plan."""

        for frame in real(plan, chunk_size=chunk_size):
            if plan.phases[0].drift_log_return_per_bar > 0:
                cancelled.set()

            yield frame

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fuzzy_trials, "GenerateChunks", InterruptCandidate)
    report = RunTuningExperiment(spec, _Targets(), bounds=DRIFT_BOUNDS, proposals=(_Drift(.01),),
                                 trial_budget=2, chunk_size=4, cancelled=cancelled.is_set)

    assert report.stop_reason == "cancelled" and report.selected_spec == spec, "Cancellation changed the eligible selection"
    last = report.trials[-1]
    assert last.status == "cancelled" and last.score is None and last.output_fingerprint is None, "A partial candidate was scored or fingerprinted"
    assert not list(tmp_path.iterdir()), "The trial runner wrote output despite cancellation"
