"""Review the original preregistered fuzzy experiment without applying a candidate."""

from argparse import ArgumentParser
from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import mean

import pandas as pd

from measure_fuzzy_holdout import PathMetrics, _Candidate, _Covered, _Differences, _Summarize
from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets, WindowScore, _Objective, _SCORE_BOUNDS
from pricegenerator.scenarios.fuzzy_trials import ControlBound, ControlChange
from pricegenerator.scenarios.plan import CompileScenario
from pricegenerator.scenarios.spec import ScenarioSpec
from pricegenerator.streaming import GenerateChunks


_PROTOCOL = Path(__file__).with_name("fuzzy-holdout-protocol-v1.json")
_PROTOCOL_SHA256 = "3bfd44090b095a5c06c1506ea84e7880fb1763fce89b7937b429f6b309539a0d"
_WINDOW_COUNTS = ("eligible_bars", "warmup_bars", "zero_baseline_bars", "nonfinite_bars", "missing_bars", "unclosed_bars")


def _Require(condition: bool, message: str) -> None:
    """Reject missing, stale or inconsistent evidence before presenting it."""

    if not condition:
        raise ValueError(message)


def _Read(data: bytes, kind: str) -> dict:
    """Read versioned records with unambiguous fields and finite numbers."""

    def Unique(pairs: list[tuple[str, object]]) -> dict:
        record = {}

        for key, value in pairs:
            _Require(key not in record, f"duplicate evidence key: {key}")
            record[key] = value

        return record

    def Finite(value: str) -> float:
        number = float(value)
        _Require(isfinite(number), f"nonfinite evidence value: {value}")

        return number

    record = json.loads(data, object_pairs_hook=Unique, parse_float=Finite, parse_constant=Finite)
    _Require(isinstance(record, dict) and record.get("kind") == kind and
             type(record.get("version")) is int and record["version"] == 1, f"unsupported {kind} record")
    return record


def _Count(record: dict, key: str) -> int:
    """Read a nonnegative count with an exact JSON integer type."""

    value = record.get(key)
    _Require(type(value) is int and value >= 0, f"invalid evidence count: {key}")

    return value


def _CheckWindow(window: dict, phase_start: int, phase_end: int, observed: int, completed: int) -> WindowScore:
    """Check the counts and classify the saved observation against its declared band."""

    start, end = (_Count(window, key) for key in ("start_bar", "end_bar"))
    counts = {key: _Count(window, key) for key in _WINDOW_COUNTS}
    target = PhaseTarget(**window["target"])
    span = end - start
    _Require(start == phase_start + target.start_bar and end == phase_start + target.end_bar
             and end <= phase_end, "target window span differs from its declared phase window")
    _Require(span > 0 and sum(counts.values()) == span, "target window bar counts do not match its span")
    closed_end = min(end, completed)
    missing = max(0, closed_end - max(start, observed))
    unclosed = end - max(start, closed_end)
    _Require(counts["missing_bars"] == missing and counts["unclosed_bars"] == unclosed,
             "target window missing or unclosed counts do not match observed bars")
    eligible = counts["eligible_bars"]
    coverage = window["coverage"]
    _Require(type(coverage) in (float, int) and coverage == eligible / span, "target window coverage does not match eligible bars")
    status = window["status"]
    _Require(status in ("met", "missed", "unassessable"), "unknown target window status")
    measure, residual = window["observed"], window["residual"]
    assessable = target.operation == "mean_band" and eligible >= target.minimum_eligible and not missing and not unclosed

    if status == "unassessable":
        _Require(measure is None and residual is None and not assessable,
                 "unassessable target window has a measurement or sufficient eligible bars")

    else:
        _Require(assessable, "assessed target window has insufficient eligible bars")
        _Require(type(measure) in (float, int) and type(residual) in (float, int),
                 "assessed target window is missing a numeric measurement")
        low, high = _SCORE_BOUNDS[target.metric]
        _Require(low <= measure <= high, "target observation is outside its metric range")
        expected = measure - min(max(measure, target.minimum - target.tolerance), target.maximum + target.tolerance)
        _Require(residual == expected and status == ("met" if expected == 0 else "missed"),
                 "target window residual or status differs from its observation")

    return WindowScore(**(window | {"target": target}))


def _CheckScore(score: dict) -> None:
    """Reconcile phase lengths, score counts and the availability of the aggregate."""

    observed = _Count(score, "observed_bars")
    completed = _Count(score, "completed_bars")
    phase_end = 0
    windows = []

    for index, phase in enumerate(score["phases"]):
        start = _Count(phase, "start_bar")
        end = _Count(phase, "end_bar")
        _Require(_Count(phase, "phase") == index and start == phase_end and end > start, "invalid scored phase range")
        scored = tuple(_CheckWindow(window, start, end, observed, completed) for window in phase["windows"])
        _Require(all(window.target.phase == index for window in scored), "target window points to a different phase")
        expected = _Objective(scored)
        _Require(type(phase["objective"]) is type(expected) and phase["objective"] == expected,
                 "phase objective does not match weighted window residuals")
        windows.extend(scored)
        phase_end = end

    _Require(max(observed, completed) <= phase_end and (score["as_of"] is not None or observed == completed),
             "scored path counts do not match its closed observation range")
    assessed = sum(window.residual is not None for window in windows)
    _Require(_Count(score, "total_windows") == len(windows) > 0 and _Count(score, "assessed_windows") == assessed,
             "score window counts do not match its target results")
    expected = _Objective(tuple(windows))
    _Require(type(score["objective"]) is type(expected) and score["objective"] == expected,
             "path objective does not match weighted window residuals")


def _CheckCounts(record: object) -> None:
    """Check counters and score-window coverage in tuning, paired and diagnostic evidence."""

    if isinstance(record, list):
        for child in record:
            _CheckCounts(child)

    elif isinstance(record, dict):
        for key in ("count", "unavailable", "fully_assessed_pairs", "direction_successes"):
            if key in record:
                _Count(record, key)

        if "total_windows" in record or "assessed_windows" in record:
            _CheckScore(record)

        for child in record.values():
            _CheckCounts(child)


def _MetricBytes(metrics: dict) -> str:
    """Compare measurements without equating booleans, integers and floats."""

    return json.dumps(metrics, sort_keys=True, allow_nan=False, separators=(",", ":"))


@lru_cache(maxsize=64)
def _Recreate(spec: ScenarioSpec, chunk_size: int) -> tuple[str, str, str]:
    """Cache exact core evidence across checks of the same frozen path."""

    plan = CompileScenario(spec)
    data = pd.concat(GenerateChunks(plan, chunk_size=chunk_size), ignore_index=True)

    return plan.fingerprint, Fingerprint(data), _MetricBytes(PathMetrics(spec, data))


def _CheckPath(record: dict, spec: ScenarioSpec, chunk_size: int, label: str, *, tuning: bool = False) -> None:
    """Bind the saved records to the generated candles and their core metrics."""

    plan_fingerprint, data_fingerprint, metrics = _Recreate(spec, chunk_size)
    field = "output_fingerprint" if tuning else "data_fingerprint"
    _Require(record["plan_fingerprint"] == plan_fingerprint, f"{label} plan differs at seed {spec.seed}")
    _Require(record[field] == data_fingerprint, f"{label} candle fingerprint differs from regeneration at seed {spec.seed}")

    if not tuning:
        _Require(_MetricBytes(record["paths"]) == metrics, f"{label} path metrics differ from regeneration at seed {spec.seed}")

    score = record["score"]

    if score is not None:
        intervals = tuple((phase["start_bar"], phase["end_bar"]) for phase in score["phases"])
        _Require(score["as_of"] is None and score["observed_bars"] == score["completed_bars"] == spec.horizon
                 and intervals == spec.PhaseIntervals(), f"{label} score does not describe the complete path at seed {spec.seed}")


def _Tuning(protocol: dict, baseline: ScenarioSpec, selected: ScenarioSpec, evidence: dict) -> list[dict]:
    """Rebuild each declared candidate and independently reproduce the selection."""

    trials = [("baseline", ())] + [(entry["id"], tuple(ControlChange(**change) for change in entry["changes"]))
                                  for entry in protocol["candidates"]]
    tuning = protocol["tuning"]
    records = evidence["records"]
    bounds = [ControlBound(**bound) for bound in protocol["bounds"]]
    targets = PhaseTargets.FromDict(protocol["targets"])
    expected_windows = [asdict(target) for target in sorted(targets.windows, key=lambda target: target.phase)]
    _Require([entry["seed"] for entry in records] == tuning["seeds"], "tuning seed partition mismatch")
    spec_by_trial = {name: _Candidate(baseline, changes) for name, changes in trials}
    losses = {name: [] for name, _ in trials}

    for entry in records:
        seed, trace = entry["seed"], entry["trace"]
        saved = trace["trials"]
        _Require(ScenarioSpec.FromDict(trace["baseline"]) == replace(baseline, seed=seed), "tuning baseline changed")
        _Require(trace["kind"] == "fuzzy_wave_trials" and trace["version"] == 1 and trace["objective_version"] == 1
                 and trace["candidate_source"] == "caller" and trace["search_rng"] == "none"
                 and [ControlBound(**bound) for bound in trace["bounds"]] == bounds
                 and PhaseTargets.FromDict(trace["targets"]) == targets and trace["trial_budget"] == tuning["trial_budget"],
                 "tuning objective, target bands, control bounds or budget changed")
        _Require(1 <= len(saved) <= min(len(trials), tuning["trial_budget"]) and
                 [row["index"] for row in saved] == list(range(len(saved))), "tuning trial order changed")
        for (name, changes), row in zip(trials[:len(saved)], saved, strict=True):
            _Require(tuple(ControlChange(**values) for values in row["changes"]) == changes, "tuning candidate changes differ")
            score = row["score"]

            if score is not None:
                scored_windows = [window["target"] for phase in score["phases"] for window in phase["windows"]]
                _Require(scored_windows == expected_windows, "tuning scored windows differ from the frozen targets")
                path = replace(spec_by_trial[name], seed=seed)
                _CheckPath(row, path, protocol["execution"]["chunk_size"], f"tuning trial {name}", tuning=True)

            assessed = row["status"] == "assessed" and _Covered(score, tuning["minimum_coverage_per_window"])
            if assessed:
                losses[name].append(score["objective"])

    minimum = len(records) if tuning["require_all_seeds"] else 1
    objectives = {name: mean(values) if len(values) >= minimum else None for name, values in losses.items()}
    _Require(evidence["mean_objective"] == objectives, "tuning aggregate differs from trial records")
    winner = "baseline"
    if objectives[winner] is not None:
        for name, _ in trials[1:]:
            loss = objectives[name]
            if (loss is not None and objectives["baseline"] - loss >= tuning["minimum_improvement"] and
                    objectives[winner] - loss > tuning["tie_tolerance"]):
                winner = name

    expected = replace(spec_by_trial[winner], seed=protocol["execution"]["selected_plan_seed"])
    _Require(winner == evidence["id"] and selected == expected, "frozen selection differs from eligible tuning trials")
    return [{"candidate": name, "fully_covered_seeds": len(losses[name]), "mean_fuzzy_objective": objectives[name],
             "changes": [asdict(change) for change in changes]} for name, changes in trials]


def _Holdout(protocol: dict, baseline: ScenarioSpec, selected: ScenarioSpec, evidence: dict) -> tuple[dict, list[dict]]:
    """Derive release blockers from paired paths rather than supplied gate flags."""

    rules = protocol["evaluation"]
    records = evidence["records"]
    _Require([entry["seed"] for entry in records] == rules["seeds"], "held-out seed partition mismatch")
    summaries = [{"phase": phase, "baseline_missed": 0, "selected_missed": 0,
                  "baseline_unavailable": 0, "selected_unavailable": 0} for phase in range(len(baseline.phases))]
    targets = PhaseTargets.FromDict(protocol["targets"])
    targets_by_phase = [[window for window in targets.windows if window.phase == phase] for phase in range(len(baseline.phases))]
    deltas = []
    coverage = directions = 0

    for entry in records:
        pair = []
        for label, spec in (("baseline", baseline), ("selected", selected)):
            record = entry[label]
            path = replace(spec, seed=entry["seed"])
            _CheckPath(record, path, protocol["execution"]["chunk_size"], f"held-out {label}")
            assessed = _Covered(record["score"], rules["minimum_coverage_per_window"])
            _Require(assessed == (record["status"] == "assessed"), "held-out coverage and status disagree")
            pair.append(assessed)
            phases = record["score"]["phases"] if record["score"] is not None else [None] * len(summaries)
            for summary, phase, windows in zip(summaries, phases, targets_by_phase, strict=True):
                if phase is None:
                    summary[f"{label}_unavailable"] += len(windows)
                else:
                    _Require(phase["phase"] == summary["phase"] and len(phase["windows"]) == len(windows), "held-out phase windows differ")
                    for row, target in zip(phase["windows"], windows, strict=True):
                        _Require(row["target"] == asdict(target), "held-out target changed")
                        summary[f"{label}_missed"] += row["status"] == "missed"
                        summary[f"{label}_unavailable"] += row["status"] == "unassessable"

        coverage += all(pair)
        properties = entry["selected"]["paths"]
        if properties is not None:
            _Require(type(properties["direction_success"]) is bool, "held-out direction result is not boolean")
            directions += properties["direction_success"]
        actual = _Differences(entry["baseline"], entry["selected"], len(summaries))
        _Require(entry["differences"] == actual, "held-out paired differences changed")
        deltas.append(actual)

    _Require(coverage == evidence["fully_assessed_pairs"] and directions == evidence["direction_successes"],
             "held-out eligibility counts changed")
    checks = {}
    for key in ("fuzzy_objective", "drawdown", "recovery_fraction"):
        values = [entry[key] for entry in deltas]
        _Require(all(value is None or isfinite(value) for value in values), "nonfinite held-out measurement")
        checks[key] = _Summarize(values, rules)
        _Require(checks[key] == evidence["differences"][key], f"held-out {key} summary changed")

    fuzzy, drawdown, recovery = (checks[key] for key in ("fuzzy_objective", "drawdown", "recovery_fraction"))
    interval = fuzzy["paired_mean_interval_95"]
    return {"coverage": coverage >= rules["minimum_paired_paths"],
            "fuzzy_improvement": fuzzy["mean"] is not None and fuzzy["mean"] <= -rules["minimum_mean_fuzzy_improvement"],
            "fuzzy_interval": not rules["require_95_percent_fuzzy_upper_bound_below_zero"] or (interval is not None and interval[1] < 0),
            "drawdown": drawdown["count"] >= rules["minimum_paired_paths"] and drawdown["mean"] <= rules["maximum_mean_drawdown_increase"],
            "recovery": recovery["count"] >= rules["minimum_paired_paths"] and recovery["mean"] >= -rules["maximum_mean_recovery_decrease"],
            "direction": directions / len(records) >= rules["minimum_direction_success_fraction"]}, summaries


def Review(protocol_bytes: bytes, selection_bytes: bytes, selected_bytes: bytes, holdout_bytes: bytes,
           current_draft: bytes | None = None) -> dict:
    """Inspect approved evidence inputs without changing a draft or writing an artifact."""

    digest = sha256(protocol_bytes).hexdigest()
    _Require(digest == _PROTOCOL_SHA256, "expected the original frozen holdout protocol")
    protocol = _Read(protocol_bytes, "fuzzy_wave_holdout_protocol")
    selection = _Read(selection_bytes, "fuzzy_wave_selection")
    holdout = _Read(holdout_bytes, "fuzzy_wave_holdout")
    _CheckCounts(selection)
    _CheckCounts(holdout)
    baseline = ScenarioSpec.FromDict(protocol["baseline"])
    selected = ScenarioSpec.FromDict(_Read(selected_bytes, "scenario"))
    _Require(selection["protocol_sha256"] == holdout["protocol_sha256"] == digest, "protocol fingerprint differs")
    _Require(selection["selected_sha256"] == sha256(selected_bytes).hexdigest(), "frozen portable scenario bytes differ")
    plan_fingerprint = CompileScenario(selected).fingerprint
    _Require(selection["selection"]["plan_fingerprint"] == holdout["plan_fingerprint"] == plan_fingerprint and
             selection["selection"]["id"] == holdout["candidate"], "frozen candidate identity differs")
    _Require(selection["held_out_seed_substitution_unchanged"] is True and selection["runtime"] == holdout["runtime"] and
             holdout["runtime"]["fuzzyroutines"] == protocol["execution"]["fuzzyroutines_version"],
             "qualification of the holdout or scoring runtime differs")

    candidates = _Tuning(protocol, baseline, selected, selection["selection"])
    gates, phases = _Holdout(protocol, baseline, selected, holdout)
    _Require(all(type(value) is bool for value in holdout["gates"].values()) and gates == holdout["gates"], "held-out gates differ")
    decision = "isolated_followup" if all(gates.values()) else "defer"
    _Require(holdout["decision"] == decision and holdout["tuning_controls_exposed"] is False, "held-out decision differs")
    current = ScenarioSpec.FromDict(_Read(current_draft, "scenario")) if current_draft is not None else None
    matches = current == baseline if current is not None else None
    return {"kind": "fuzzy_wave_offline_review", "version": 1, "baseline_fingerprint": CompileScenario(baseline).fingerprint,
            "plan_fingerprint": plan_fingerprint, "candidate": holdout["candidate"], "tuning": candidates,
            "tuning_seeds": protocol["tuning"]["seeds"], "trial_budget": protocol["tuning"]["trial_budget"],
            "holdout_seeds": protocol["evaluation"]["seeds"], "fully_assessed_pairs": holdout["fully_assessed_pairs"],
            "decision": decision, "failed_gates": [name for name, passed in gates.items() if not passed],
            "phase_windows": phases, "draft_matches_baseline": matches,
            "blockers": (["holdout_deferred"] if decision == "defer" else []) + (["draft_differs_from_baseline"] if matches is False else [])}


def _Exercise(inputs: tuple[bytes, ...], report: dict) -> list[str]:
    """Exercise review failures against the original records and a separately edited draft."""

    protocol, selection, selected, holdout = inputs
    _Require(report["decision"] == "defer" and report["failed_gates"] == ["drawdown", "recovery"], "original deferral did not reproduce")
    baseline = ScenarioSpec.FromDict(_Read(protocol, "fuzzy_wave_holdout_protocol")["baseline"])
    edited = json.dumps(replace(baseline, initial_price=101).ToDict()).encode()
    stale = Review(*inputs, current_draft=edited)
    _Require(stale["blockers"] == ["holdout_deferred", "draft_differs_from_baseline"], "edited draft was treated as the original")

    altered_holdout = _Read(holdout, "fuzzy_wave_holdout")
    altered_holdout.update(decision="isolated_followup")
    mislabeled = json.dumps(altered_holdout).encode()
    altered_holdout["gates"]["drawdown"] = True
    bad_gates = json.dumps(altered_holdout).encode()
    altered_selection = _Read(selection, "fuzzy_wave_selection")
    altered_selection["selection"]["records"][0]["trace"]["baseline"]["initial_price"] = 101
    bad_baseline = json.dumps(altered_selection).encode()
    omitted_path = _Read(holdout, "fuzzy_wave_holdout")
    omitted_path["records"].pop()
    missing_path = json.dumps(omitted_path).encode()
    ambiguous = b'{"gates":null,' + holdout.lstrip()[1:]
    malformed = _Read(holdout, "fuzzy_wave_holdout")
    encoded = json.dumps(malformed, separators=(",", ":")).encode()
    nested = encoded.replace(b'"coverage":1.0', b'"coverage":1.0,"coverage":1.0', 1)
    infinite = encoded.replace(b'"coverage":1.0', b'"coverage":1e309', 1)
    nan = encoded.replace(b'"coverage":1.0', b'"coverage":NaN', 1)
    window = malformed["records"][0]["selected"]["score"]["phases"][0]["windows"][0]
    window["coverage"] = 2.0
    impossible_coverage = json.dumps(malformed).encode()
    window.update(coverage=1.0, missing_bars=-1)
    negative_count = json.dumps(malformed).encode()
    span = window["end_bar"] - window["start_bar"]
    window.update(coverage=1 / span, eligible_bars=1, warmup_bars=span - 1, missing_bars=0)
    insufficient_count = json.dumps(malformed).encode()
    short_tuning = _Read(selection, "fuzzy_wave_selection")
    tuning_score = short_tuning["selection"]["records"][0]["trace"]["trials"][0]["score"]
    tuning_score["assessed_windows"] = 1
    too_few_windows = json.dumps(short_tuning).encode()
    misplaced = _Read(holdout, "fuzzy_wave_holdout")
    first = misplaced["records"][0]
    seed = first["seed"]
    paths = first["selected"]["paths"]
    original_drawdown = paths["drawdown"]
    paths["drawdown"] = first["baseline"]["paths"]["drawdown"]
    wrong_risk = json.dumps(misplaced).encode()
    paths["drawdown"] = original_drawdown
    first["selected"]["data_fingerprint"] = first["baseline"]["data_fingerprint"]
    wrong_data = json.dumps(misplaced).encode()
    mismeasured = _Read(holdout, "fuzzy_wave_holdout")
    score = mismeasured["records"][0]["selected"]["score"]
    window = score["phases"][0]["windows"][0]
    upper = window["target"]["maximum"] + window["target"]["tolerance"]
    window["observed"] = (upper + 1) / 2
    wrong_status = json.dumps(mismeasured).encode()
    window.update(status="missed", residual=window["observed"] - upper)
    wrong_phase_objective = json.dumps(mismeasured).encode()
    wrong_aggregate = _Read(holdout, "fuzzy_wave_holdout")
    wrong_aggregate["records"][0]["selected"]["score"]["objective"] += .1
    wrong_path_objective = json.dumps(wrong_aggregate).encode()
    tuning_identity = _Read(selection, "fuzzy_wave_selection")
    tuning_entry = tuning_identity["selection"]["records"][0]
    tuning_entry["trace"]["trials"][0]["output_fingerprint"] = "0" * 64
    wrong_tuning_data = json.dumps(tuning_identity).encode()
    adjusted_protocol = protocol + b"\n"
    adjusted_digest = sha256(adjusted_protocol).hexdigest()
    adjusted_selection = json.dumps(_Read(selection, "fuzzy_wave_selection") | {"protocol_sha256": adjusted_digest}).encode()
    adjusted_holdout = json.dumps(_Read(holdout, "fuzzy_wave_holdout") | {"protocol_sha256": adjusted_digest}).encode()
    holdout_cases = (
        (ambiguous, "duplicate evidence key: gates"),
        (nested, "duplicate evidence key: coverage"),
        (infinite, "nonfinite evidence value: 1e309"),
        (nan, "nonfinite evidence value: NaN"),
        (impossible_coverage, "target window coverage does not match eligible bars"),
        (negative_count, "invalid evidence count: missing_bars"),
        (insufficient_count, "assessed target window has insufficient eligible bars"),
        (wrong_risk, f"held-out selected path metrics differ from regeneration at seed {seed}"),
        (wrong_data, f"held-out selected candle fingerprint differs from regeneration at seed {seed}"),
        (wrong_status, "target window residual or status differs from its observation"),
        (wrong_phase_objective, "phase objective does not match weighted window residuals"),
        (wrong_path_objective, "path objective does not match weighted window residuals"),
    )
    cases = (
        (inputs[:2] + (selected + b"\n", holdout), "frozen portable scenario bytes differ"),
        (inputs[:3] + (mislabeled,), "held-out decision differs"),
        (inputs[:3] + (bad_gates,), "held-out gates differ"),
        ((protocol, bad_baseline, selected, holdout), "tuning baseline changed"),
        (inputs[:3] + (missing_path,), "held-out seed partition mismatch"),
        ((protocol, too_few_windows, selected, holdout), "score window counts do not match its target results"),
        ((protocol, wrong_tuning_data, selected, holdout),
         f"tuning trial baseline candle fingerprint differs from regeneration at seed {tuning_entry['seed']}"),
        ((adjusted_protocol, adjusted_selection, selected, adjusted_holdout), "expected the original frozen holdout protocol"),
        *((inputs[:3] + (data,), reason) for data, reason in holdout_cases),
    )
    for evidence, reason in cases:
        try:
            Review(*evidence)
        except ValueError as error:
            _Require(str(error) == reason, f"unexpected rejection: {error}")
        else:
            raise AssertionError(f"accepted invalid original evidence despite {reason}")

    return ["original_deferral", "edited_draft_preserved", *(reason for _, reason in cases)]


def Main() -> None:
    """Read the experiment bundle and print only the detached comparison."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--draft", type=Path, help="compare an optional existing draft without writing it")
    parser.add_argument("--verify-rejections", action="store_true", help="exercise mismatches against the original evidence")
    args = parser.parse_args()
    parts = tuple((args.evidence / name).read_bytes() for name in ("selection.json", "selected.json", "holdout.json"))
    inputs = (_PROTOCOL.read_bytes(), *parts)
    draft = args.draft.read_bytes() if args.draft else None
    report = Review(*inputs, current_draft=draft)
    if args.verify_rejections:
        report["verified_rejections"] = _Exercise(inputs, report)

    print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    Main()
