"""Run the preregistered synthetic fuzzy wave experiment in two stages."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
from statistics import mean
from sys import version as python_version
from time import perf_counter
import tracemalloc

import numpy as np
import pandas as pd

from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets, ScoreScenario
from pricegenerator.scenarios.fuzzy_trials import ControlBound, ControlChange, RunTuningExperiment
from pricegenerator.scenarios.plan import CompileScenario
from pricegenerator.scenarios.spec import EventSpec, ScenarioSpec
from pricegenerator.streaming import ExportScenario, GenerateChunks


_PROTOCOL_PATH = Path(__file__).with_name("fuzzy-holdout-protocol-v1.json")


def ReadProtocol(data: bytes) -> dict:
    """Check protocol identity, runtime and seed partition before any generation."""

    protocol = json.loads(data)
    if protocol["kind"] != "fuzzy_wave_holdout_protocol" or type(protocol["version"]) is not int or protocol["version"] != 1:
        raise ValueError("unsupported fuzzy holdout protocol")

    partitions = (protocol["tuning"]["seeds"], protocol["evaluation"]["seeds"], protocol["evaluation"]["unused_isolation_seeds"])
    seeds = [seed for partition in partitions for seed in partition]
    if not all(partitions) or any(type(seed) is not int or seed < 0 for seed in seeds) or len(seeds) != len(set(seeds)):
        raise ValueError("tuning, evaluation and isolation seeds must be nonempty and disjoint")

    if version("fuzzyroutines") != protocol["execution"]["fuzzyroutines_version"]:
        raise ValueError("the runtime FuzzyRoutines version differs from the preregistration")

    return protocol


def _WriteJSON(path: Path, contents: dict) -> None:
    """Preserve the first measurement at its destination."""

    result = json.dumps(contents, allow_nan=False, indent=2, sort_keys=True) + "\n"
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(result)


def _Covered(score: dict | None, coverage: float) -> bool:
    """Require both a finite aggregate and sufficient evidence in every window."""

    return score is not None and score["objective"] is not None and all(
        window["coverage"] >= coverage for phase in score["phases"] for window in phase["windows"]
    )


def _Candidate(spec: ScenarioSpec, changes: tuple[ControlChange, ...]) -> ScenarioSpec:
    """Materialize already validated controls and verify against the trace later."""

    phases = list(spec.phases)
    for change in changes:
        phase = phases[change.phase]
        if change.field == "drift_log_return_per_bar":
            phases[change.phase] = replace(phase, drift_log_return_per_bar=change.value)
        else:
            waves = replace(phase.waves, **{change.field: change.value})
            phases[change.phase] = replace(phase, waves=waves)

    return replace(spec, phases=tuple(phases))


def Select(protocol: dict) -> tuple[ScenarioSpec, dict]:
    """Use only the declared tuning partition and the caller's frozen proposals."""

    spec = ScenarioSpec.FromDict(protocol["baseline"])
    targets = PhaseTargets.FromDict(protocol["targets"])
    bounds = tuple(ControlBound(**entry) for entry in protocol["bounds"])
    proposals = ((), *(tuple(ControlChange(**entry) for entry in candidate["changes"]) for candidate in protocol["candidates"]))
    identifiers = ["baseline", *(candidate["id"] for candidate in protocol["candidates"])]
    settings = protocol["tuning"]
    records = []
    losses = {identifier: [] for identifier in identifiers}

    for seed in settings["seeds"]:
        run = RunTuningExperiment(replace(spec, seed=seed), targets, bounds=bounds, proposals=proposals[1:],
                                  trial_budget=settings["trial_budget"], chunk_size=protocol["execution"]["chunk_size"])
        trials = {trial.index: trial for trial in run.trials}
        eligible = {}
        for index, (identifier, changes) in enumerate(zip(identifiers, proposals, strict=True)):
            trial = trials.get(index)
            if trial is None:
                eligible[identifier] = {"status": "unattempted", "reason": run.stop_reason}
                continue

            score = trial.score.ToDict() if trial.score is not None else None
            covered = _Covered(score, settings["minimum_coverage_per_window"])
            eligible[identifier] = {"status": trial.status, "covered": covered}
            if covered:
                expected = CompileScenario(_Candidate(replace(spec, seed=seed), changes)).fingerprint
                if expected != trial.plan_fingerprint:
                    raise RuntimeError(f"trial {identifier} at seed {seed} differs from its declared controls")
                losses[identifier].append(score["objective"])

        records.append({"seed": seed, "trace": run.ToDict(), "eligibility": eligible})

    minimum_count = len(records) if settings["require_all_seeds"] else 1
    objectives = {name: mean(values) if len(values) >= minimum_count else None for name, values in losses.items()}
    incumbent = 0
    baseline = objectives["baseline"]
    if baseline is not None:
        for index, identifier in enumerate(identifiers[1:], start=1):
            objective = objectives[identifier]
            best = objectives[identifiers[incumbent]]
            if objective is not None and baseline - objective >= settings["minimum_improvement"] and best - objective > settings["tie_tolerance"]:
                incumbent = index

    selected = replace(_Candidate(spec, proposals[incumbent]), seed=protocol["execution"]["selected_plan_seed"])
    return selected, {"id": identifiers[incumbent], "plan_fingerprint": CompileScenario(selected).fingerprint,
                      "mean_objective": objectives, "records": records}


def _Runtime() -> dict:
    """Record dependencies that participate in generation or scoring."""

    return {"python": python_version, **{name: version(name) for name in ("pricegenerator", "numpy", "pandas", "fuzzyroutines")}}


def Freeze(protocol: dict, protocol_bytes: bytes, destination: Path) -> None:
    """Write portable selected inputs and a full trace before opening the holdout."""

    destination.mkdir(parents=True, exist_ok=True)
    selection_path = destination / "selection.json"
    selected_path = destination / "selected.json"
    protocol_copy = destination / _PROTOCOL_PATH.name
    if any(path.exists() for path in (selection_path, selected_path, protocol_copy)):
        raise FileExistsError("selection evidence already exists")

    started = perf_counter()
    selected, selection = Select(protocol)
    selection_seconds = perf_counter() - started
    alternate = {**protocol, "evaluation": {**protocol["evaluation"], "seeds": protocol["evaluation"]["unused_isolation_seeds"]}}
    repeated, isolation = Select(alternate)
    if selected != repeated or selection != isolation:
        raise RuntimeError("selection changed when unused held-out inputs changed")

    _, peak = tracemalloc.get_traced_memory()
    _WriteJSON(selected_path, selected.ToDict())
    with protocol_copy.open("xb") as output:
        output.write(protocol_bytes)
    record = {"kind": "fuzzy_wave_selection", "version": 1, "protocol_sha256": sha256(protocol_bytes).hexdigest(),
              "selected_sha256": sha256(selected_path.read_bytes()).hexdigest(), "selection": selection,
              "held_out_seed_substitution_unchanged": True, "runtime": _Runtime(),
              "elapsed_seconds": selection_seconds, "selection_and_isolation_seconds": perf_counter() - started,
              "python_peak_allocated_bytes": peak}
    _WriteJSON(selection_path, record)


def _Drawdown(closes: np.ndarray) -> float:
    """Measure losses from running close peaks in fraction units."""

    return float(np.max(1 - closes / np.maximum.accumulate(closes)))


def PathMetrics(spec: ScenarioSpec, candles: pd.DataFrame) -> dict:
    """Calculate price and volume behavior independently of fuzzy inference."""

    closes = np.r_[spec.initial_price, candles["close"].to_numpy(dtype=float)]
    phases = []
    previous_volume = None
    for start, end in spec.PhaseIntervals():
        path = closes[start:end + 1]
        returns = np.diff(np.log(path))
        volume = float(candles["volume"].iloc[start:end].mean())
        phases.append({"log_return": float(np.log(path[-1] / path[0])), "drawdown": _Drawdown(path),
                       "realized_volatility": float(np.linalg.norm(returns)), "mean_volume": volume,
                       "volume_ratio": volume / previous_volume if previous_volume else None})
        previous_volume = volume

    before_recovery = closes[:spec.PhaseIntervals()[-1][0] + 1]
    peak_index = np.argmax(before_recovery)
    peak = float(before_recovery[peak_index])
    trough = float(np.min(before_recovery[peak_index:]))
    return {"phases": phases, "drawdown": _Drawdown(closes),
            "recovery_fraction": float((closes[-1] - trough) / (peak - trough)) if peak > trough else None,
            "direction_success": phases[2]["log_return"] < 0 < phases[4]["log_return"]}


def _Observe(spec: ScenarioSpec, targets: PhaseTargets, chunk_size: int, coverage: float) -> dict:
    """Retain metric availability separately from fuzzy scoring availability."""

    started = perf_counter()
    plan = CompileScenario(spec)
    record = {"plan_fingerprint": plan.fingerprint, "data_fingerprint": None, "paths": None, "score": None}
    try:
        data = pd.concat(GenerateChunks(plan, chunk_size=chunk_size), ignore_index=True)
        record["data_fingerprint"] = Fingerprint(data)
        record["paths"] = PathMetrics(spec, data)
        score = ScoreScenario(spec, data, targets).ToDict()
        record["score"] = score
        record["status"] = "assessed" if _Covered(score, coverage) else "unassessable"
    except (ValueError, RuntimeError, ArithmeticError, ImportError) as error:
        record.update(status="failed", reason=f"{type(error).__name__}: {error}")

    record["elapsed_seconds"] = perf_counter() - started
    return record


def _Delta(baseline: float | None, selected: float | None) -> float | None:
    """Preserve unavailable matched measurements."""

    return selected - baseline if baseline is not None and selected is not None else None


def _Differences(baseline: dict, selected: dict, phase_count: int) -> dict:
    """Align fuzzy and independent comparisons on the same pair and phase."""

    paths_a = baseline["paths"] or {}
    paths_b = selected["paths"] or {}
    score_a = baseline["score"] or {}
    score_b = selected["score"] or {}
    metrics = {name: _Delta(paths_a.get(name), paths_b.get(name)) for name in ("drawdown", "recovery_fraction", "direction_success")}
    metrics["fuzzy_objective"] = _Delta(score_a.get("objective"), score_b.get("objective"))
    phases = []
    for phase in range(phase_count):
        phase_a = paths_a["phases"][phase] if paths_a else {}
        phase_b = paths_b["phases"][phase] if paths_b else {}
        entry = {name: _Delta(phase_a.get(name), phase_b.get(name)) for name in (
            "log_return", "drawdown", "realized_volatility", "mean_volume", "volume_ratio",
        )}
        entry["fuzzy_objective"] = _Delta(score_a["phases"][phase]["objective"] if score_a else None,
                                         score_b["phases"][phase]["objective"] if score_b else None)
        phases.append(entry)

    return {**metrics, "phases": phases}


def _Summarize(values: list[float | None], rules: dict) -> dict:
    """Distinguish empirical path dispersion from paired-mean uncertainty."""

    observed = np.asarray([value for value in values if value is not None], dtype=float)
    result = {"count": len(observed), "unavailable": len(values) - len(observed), "mean": None,
              "path_quantiles_5_50_95": None, "paired_mean_interval_95": None}
    if len(observed):
        rng = np.random.Generator(np.random.PCG64(rules["bootstrap_seed"]))
        samples = rng.integers(len(observed), size=(rules["bootstrap_replicates"], len(observed)))
        method = rules["quantile_method"]
        result.update(mean=float(observed.mean()), path_quantiles_5_50_95=np.quantile(observed, (.05, .5, .95), method=method).tolist())
        if len(observed) > 1:
            result["paired_mean_interval_95"] = np.quantile(observed[samples].mean(axis=1), (.025, .975), method=method).tolist()

    return result


def _StressChecks(spec: ScenarioSpec, selected: ScenarioSpec, targets: PhaseTargets, execution: dict, rules: dict) -> dict:
    """Compare unreachable bands and two shocks that may be indistinguishable to the scorer."""

    impossible = replace(targets, windows=(PhaseTarget(**rules["unattainable_target"]),))
    saturation = rules["saturation"]
    saturation_target = replace(targets, windows=(PhaseTarget(**saturation["target"]),))
    results = []
    for seed in rules["seeds"]:
        baseline = replace(spec, seed=seed)
        candidate = replace(selected, seed=seed)
        args = execution["chunk_size"], rules["minimum_coverage_per_window"]
        limit = {"baseline": _Observe(baseline, impossible, *args), "selected": _Observe(candidate, impossible, *args)}
        shocks = {}
        for label in ("lower_shock", "higher_shock"):
            events = tuple(EventSpec(kind, saturation["start_bar"], value, bars=saturation["event_bars"])
                           for kind, value in saturation[label].items())
            shocks[label] = _Observe(replace(baseline, events=events), saturation_target, *args)

        low, high = (shocks[key] for key in ("lower_shock", "higher_shock"))
        saturation_proof = {"equal_at_ceiling": None, "higher_to_lower_volume_ratio": None,
                            "higher_to_lower_realized_volatility": None, "material_difference": None}
        if low["status"] == high["status"] == "assessed":
            phase = saturation["target"]["phase"]
            stress_low, stress_high = (entry["score"]["phases"][phase]["windows"][0]["observed"] for entry in (low, high))
            ceiling = saturation["target"]["maximum"]
            tolerance = saturation["equal_score_tolerance"]
            volume_ratio = high["paths"]["phases"][phase]["volume_ratio"] / low["paths"]["phases"][phase]["volume_ratio"]
            volatility_ratio = high["paths"]["phases"][phase]["realized_volatility"] / low["paths"]["phases"][phase]["realized_volatility"]
            saturation_proof = {"equal_at_ceiling": max(abs(stress_low - ceiling), abs(stress_high - ceiling), abs(stress_high - stress_low)) <= tolerance,
                                "higher_to_lower_volume_ratio": volume_ratio, "higher_to_lower_realized_volatility": volatility_ratio,
                                "material_difference": volume_ratio >= saturation["material_volume_ratio"] and
                                volatility_ratio >= saturation["material_realized_volatility_ratio"]}

        results.append({"seed": seed, "unattainable": limit, "saturation": shocks, "saturation_comparison": saturation_proof})

    return {"records": results}


def Evaluate(protocol: dict, protocol_bytes: bytes, destination: Path) -> None:
    """Verify the frozen choice, then generate the previously unseen matched paths."""

    started = perf_counter()
    report_path = destination / "holdout.json"
    replay_path = destination / "selected.csv"
    manifest_path = destination / "selected-manifest.json"
    if any(path.exists() for path in (report_path, replay_path, manifest_path)):
        raise FileExistsError("holdout evidence already exists")

    frozen = json.loads((destination / "selection.json").read_bytes())
    selected_bytes = (destination / "selected.json").read_bytes()
    if (frozen["kind"], frozen["version"]) != ("fuzzy_wave_selection", 1) or not frozen["held_out_seed_substitution_unchanged"]:
        raise ValueError("a frozen selection and successful isolation check are required")
    if sha256(protocol_bytes).hexdigest() != frozen["protocol_sha256"] or sha256(selected_bytes).hexdigest() != frozen["selected_sha256"]:
        raise ValueError("protocol or frozen portable scenario changed")

    selected = ScenarioSpec.FromDict(json.loads(selected_bytes))
    plan = CompileScenario(selected)
    if plan.fingerprint != frozen["selection"]["plan_fingerprint"] or _Runtime() != frozen["runtime"]:
        raise ValueError("frozen plan identity or runtime changed")

    baseline = ScenarioSpec.FromDict(protocol["baseline"])
    targets = PhaseTargets.FromDict(protocol["targets"])
    execution, rules = protocol["execution"], protocol["evaluation"]
    args = targets, execution["chunk_size"], rules["minimum_coverage_per_window"]
    records = []
    for seed in rules["seeds"]:
        original = _Observe(replace(baseline, seed=seed), *args)
        candidate = _Observe(replace(selected, seed=seed), *args)
        differences = _Differences(original, candidate, len(baseline.phases))
        better = differences["fuzzy_objective"] is not None and differences["fuzzy_objective"] <= -rules["individual_fuzzy_improvement_flag"]
        flags = []
        if better and differences["drawdown"] is not None and differences["drawdown"] >= rules["individual_drawdown_increase_flag"]:
            flags.append("drawdown_increased")
        if better and differences["recovery_fraction"] is not None and differences["recovery_fraction"] <= -rules["individual_recovery_decrease_flag"]:
            flags.append("recovery_decreased")
        records.append({"seed": seed, "baseline": original, "selected": candidate, "differences": differences, "conflicts": flags})

    deltas = [entry["differences"] for entry in records]
    paired = {key: _Summarize([delta[key] for delta in deltas], rules) for key in deltas[0] if key != "phases"}
    paired["phases"] = [{key: _Summarize([delta["phases"][index][key] for delta in deltas], rules)
                         for key in phase} for index, phase in enumerate(deltas[0]["phases"])]
    coverage = sum(row["baseline"]["status"] == row["selected"]["status"] == "assessed" for row in records)
    directions = sum(entry["selected"]["paths"]["direction_success"] for entry in records if entry["selected"]["paths"] is not None)
    fuzzy, drawdown, recovery = (paired[key] for key in ("fuzzy_objective", "drawdown", "recovery_fraction"))
    interval = fuzzy["paired_mean_interval_95"]
    gates = {"coverage": coverage >= rules["minimum_paired_paths"],
             "fuzzy_improvement": fuzzy["mean"] is not None and fuzzy["mean"] <= -rules["minimum_mean_fuzzy_improvement"],
             "fuzzy_interval": not rules["require_95_percent_fuzzy_upper_bound_below_zero"] or (interval is not None and interval[1] < 0),
             "drawdown": drawdown["count"] >= rules["minimum_paired_paths"] and drawdown["mean"] <= rules["maximum_mean_drawdown_increase"],
             "recovery": recovery["count"] >= rules["minimum_paired_paths"] and recovery["mean"] >= -rules["maximum_mean_recovery_decrease"],
             "direction": directions / len(records) >= rules["minimum_direction_success_fraction"]}
    stress = _StressChecks(baseline, selected, targets, execution, rules)
    _, peak = tracemalloc.get_traced_memory()
    result = {"kind": "fuzzy_wave_holdout", "version": 1, "runtime": _Runtime(), "protocol_sha256": frozen["protocol_sha256"],
              "candidate": frozen["selection"]["id"], "plan_fingerprint": plan.fingerprint, "records": records,
              "fully_assessed_pairs": coverage, "direction_successes": directions, "differences": paired, "stress_checks": stress,
              "gates": gates, "decision": "isolated_followup" if all(gates.values()) else "defer", "tuning_controls_exposed": False,
              "elapsed_seconds": perf_counter() - started, "python_peak_allocated_bytes": peak}
    _WriteJSON(report_path, result)
    manifest = ExportScenario(plan, replay_path, chunk_size=execution["chunk_size"])
    _WriteJSON(manifest_path, manifest)


def Main() -> None:
    """Select or evaluate using an externally located immutable evidence directory."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "evaluate"))
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    protocol_bytes = _PROTOCOL_PATH.read_bytes()
    protocol = ReadProtocol(protocol_bytes)
    tracemalloc.start()
    action = Freeze if args.stage == "freeze" else Evaluate
    action(protocol, protocol_bytes, args.destination)


if __name__ == "__main__":
    Main()
