"""Review the original preregistered fuzzy experiment without applying a candidate."""

from argparse import ArgumentParser
from dataclasses import asdict, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import mean

from measure_fuzzy_holdout import _Candidate, _Covered, _Differences, _Summarize
from pricegenerator.scenarios.fuzzy_targets import PhaseTargets
from pricegenerator.scenarios.fuzzy_trials import ControlBound, ControlChange
from pricegenerator.scenarios.plan import CompileScenario
from pricegenerator.scenarios.spec import ScenarioSpec


_PROTOCOL = Path(__file__).with_name("fuzzy-holdout-protocol-v1.json")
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


def _CheckWindow(window: dict, phase_start: int, phase_end: int, observed: int, completed: int) -> bool:
    """Check that eligible and excluded bars partition the target's full window."""

    start, end = (_Count(window, key) for key in ("start_bar", "end_bar"))
    counts = {key: _Count(window, key) for key in _WINDOW_COUNTS}
    target = window["target"]
    span = end - start
    _Require(start == phase_start + _Count(target, "start_bar") and end == phase_start + _Count(target, "end_bar")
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
    minimum = _Count(target, "minimum_eligible")
    _Require(0 < minimum <= span, "target window minimum eligible count is outside its span")
    status = window["status"]
    _Require(status in ("met", "missed", "unassessable"), "unknown target window status")

    if status == "unassessable":
        _Require(window["observed"] is None and window["residual"] is None, "unassessable target window has a measurement")

        return False

    _Require(eligible >= minimum and not missing and not unclosed, "assessed target window has insufficient eligible bars")
    _Require(type(window["observed"]) in (float, int) and type(window["residual"]) in (float, int),
             "assessed target window is missing a numeric measurement")

    return True


def _CheckScore(score: dict) -> None:
    """Reconcile phase lengths, score counts and the availability of the aggregate."""

    observed = _Count(score, "observed_bars")
    completed = _Count(score, "completed_bars")
    phase_end = total = assessed = 0

    for index, phase in enumerate(score["phases"]):
        start = _Count(phase, "start_bar")
        end = _Count(phase, "end_bar")
        _Require(_Count(phase, "phase") == index and start == phase_end and end > start, "invalid scored phase range")
        windows = phase["windows"]
        total += len(windows)
        assessed += sum(_CheckWindow(window, start, end, observed, completed) for window in windows)
        phase_end = end

    _Require(max(observed, completed) <= phase_end and (score["as_of"] is not None or observed == completed),
             "scored path counts do not match its closed observation range")
    _Require(_Count(score, "total_windows") == total > 0 and _Count(score, "assessed_windows") == assessed,
             "score window counts do not match its target results")
    _Require((score["objective"] is None) == (assessed != total), "score objective availability does not match assessed windows")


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

            assessed = row["status"] == "assessed" and _Covered(score, tuning["minimum_coverage_per_window"])
            if assessed:
                expected = CompileScenario(replace(spec_by_trial[name], seed=seed)).fingerprint
                _Require(row["plan_fingerprint"] == expected, "assessed tuning candidate plan differs")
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
            expected = CompileScenario(replace(spec, seed=entry["seed"])).fingerprint
            _Require(record["plan_fingerprint"] == expected, f"held-out {label} plan differs")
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

    protocol = _Read(protocol_bytes, "fuzzy_wave_holdout_protocol")
    selection = _Read(selection_bytes, "fuzzy_wave_selection")
    holdout = _Read(holdout_bytes, "fuzzy_wave_holdout")
    _CheckCounts(selection)
    _CheckCounts(holdout)
    baseline = ScenarioSpec.FromDict(protocol["baseline"])
    selected = ScenarioSpec.FromDict(_Read(selected_bytes, "scenario"))
    digest = sha256(protocol_bytes).hexdigest()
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
    holdout_cases = (
        (ambiguous, "duplicate evidence key: gates"),
        (nested, "duplicate evidence key: coverage"),
        (infinite, "nonfinite evidence value: 1e309"),
        (nan, "nonfinite evidence value: NaN"),
        (impossible_coverage, "target window coverage does not match eligible bars"),
        (negative_count, "invalid evidence count: missing_bars"),
        (insufficient_count, "assessed target window has insufficient eligible bars"),
    )
    cases = (
        (inputs[:2] + (selected + b"\n", holdout), "frozen portable scenario bytes differ"),
        (inputs[:3] + (mislabeled,), "held-out decision differs"),
        (inputs[:3] + (bad_gates,), "held-out gates differ"),
        ((protocol, bad_baseline, selected, holdout), "tuning baseline changed"),
        (inputs[:3] + (missing_path,), "held-out seed partition mismatch"),
        ((protocol, too_few_windows, selected, holdout), "score window counts do not match its target results"),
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
