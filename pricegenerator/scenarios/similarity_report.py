"""Build one versioned report from completed evaluation and training evidence."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

import numpy as np

from pricegenerator._version import __version__
from pricegenerator.scenario import Environment
from pricegenerator.scenarios.evaluation_protocol import DecideEnsemble, DecideMetric, EnsembleDecision, EvaluationProtocol
from pricegenerator.scenarios.market_metrics import (
    CompareStatistics, EnsembleMetric, Measurement, SeedResult, ShapeEvaluation, StatisticalEvaluation,
)
from pricegenerator.scenarios.shape import TurnAgreement


LIMITATIONS = (
    "Statistical decisions apply to the designated evaluation window and declared per-metric tolerances.",
    "Seed quantiles describe dispersion across generated paths.",
    "Training estimation intervals are separate and conditional on selected phase boundaries.",
    "Missing or incomparable activity remains unassessed.",
)


@dataclass(frozen=True, slots=True)
class SeedQuantiles:
    """Summarize defined values across the declared seed set."""

    count: int
    levels: tuple[float, ...]
    values: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ReasonCount:
    """Keep distinct reasons and the number of seeds each affects."""

    reason: str
    seeds: int


@dataclass(frozen=True, slots=True)
class SimilarityMetric:
    """Project one frozen evaluation rule into a method-level report row."""

    method: str
    reference: Measurement
    tolerance: float
    minimum_count: int
    decision: EnsembleDecision
    candidate_quantiles: SeedQuantiles
    error_quantiles: SeedQuantiles
    reasons: tuple[ReasonCount, ...]


@dataclass(frozen=True, slots=True)
class SimilarityReport:
    """Keep held-out seed outcomes, descriptive shape and training intervals separate."""

    evaluation: StatisticalEvaluation
    metrics: tuple[SimilarityMetric, ...]
    descriptive_shape: ShapeEvaluation | None
    environment: tuple[tuple[str, str], ...]
    _training_uncertainty_json: str | None = field(repr=False)
    library_version: str = __version__
    schema_version: Literal[1] = field(default=1, init=False)
    limitations: tuple[str, ...] = field(default=LIMITATIONS, init=False)

    def TrainingUncertainty(self) -> dict | None:
        """Return detached training-only intervals when provenance was supplied."""

        return None if self._training_uncertainty_json is None else json.loads(self._training_uncertainty_json)

    def ToDict(self) -> dict:
        """Serialize every declared seed result and report-level view in one format."""

        return {
            "kind": "scenario_similarity",
            "schema_version": self.schema_version,
            "library_version": self.library_version,
            "environment": dict(self.environment),
            "heldout_evaluation": self.evaluation.ToDict(),
            "seed_dispersion": [asdict(metric) for metric in self.metrics],
            "descriptive_shape": None if self.descriptive_shape is None else asdict(self.descriptive_shape),
            "training_estimation_uncertainty": self.TrainingUncertainty(),
            "limitations": self.limitations,
        }


def _Quantiles(values: list[float], levels: tuple[float, ...], method: str) -> SeedQuantiles:
    """Summarize only defined samples and disclose the count used."""

    quantiles = tuple(map(float, np.quantile(values, levels, method=method))) if values else ()

    return SeedQuantiles(len(values), levels, quantiles)


def BuildSimilarityReport(
    evaluation: StatisticalEvaluation, *, shape: ShapeEvaluation | None = None,
    training_diagnostics: Mapping | None = None,
) -> SimilarityReport:
    """Assemble views directly from observed metric results without recalculating a path."""

    protocol = evaluation.protocol

    if shape is not None and (
        not isinstance(shape, ShapeEvaluation)
        or len(shape.measurements) != len(shape.decisions)
        or tuple(metric.id for metric in shape.measurements) != tuple(
            rule.id for rule in protocol.metrics if rule.group == "shape"
        )
    ):
        raise ValueError("descriptive shape must match the preregistered shape rules")

    rules = {rule.id: rule for rule in protocol.metrics if rule.group == "statistical"}
    runs_by_method = {}

    for run in evaluation.runs:
        runs = runs_by_method.setdefault(run.method, {})

        if run.seed in runs or tuple(metric.reference.id for metric in run.metrics) != tuple(rules):
            raise ValueError("duplicate seed result or inconsistent metric order")

        runs[run.seed] = run

    if not runs_by_method or any(set(runs) != set(protocol.seeds) for runs in runs_by_method.values()):
        raise ValueError("every method must report all preregistered seeds")

    aggregate = {(metric.method, metric.metric_id): metric.decision for metric in evaluation.ensemble}

    if len(aggregate) != len(evaluation.ensemble) or set(aggregate) != {
        (method, metric) for method in runs_by_method for metric in rules
    } or tuple(measured.id for measured in evaluation.reference) != tuple(rules):
        raise ValueError("ensemble decisions and reference metrics must match the reported methods")

    metrics = []

    for method, runs in runs_by_method.items():
        for index, observed in enumerate(evaluation.reference):
            comparisons = [runs[seed].metrics[index] for seed in protocol.seeds]
            rule = rules[observed.id]

            if any(comparison.reference != observed or comparison.candidate.id != rule.id
                   or comparison.decision.tolerance != rule.tolerance for comparison in comparisons):
                raise ValueError("seed comparisons must retain the shared reference and tolerance")

            values = [metric.candidate.value for metric in comparisons if metric.candidate.value is not None]
            errors = [metric.decision.error for metric in comparisons if metric.decision.error is not None]
            reasons = Counter(
                reason for seed, comparison in zip(protocol.seeds, comparisons, strict=True)
                if (reason := runs[seed].failure or comparison.decision.reason) is not None
            )
            metrics.append(SimilarityMetric(
                method, observed, rule.tolerance, rule.minimum_count, aggregate[method, observed.id],
                _Quantiles(values, protocol.path_quantiles, protocol.quantile_method),
                _Quantiles(errors, protocol.path_quantiles, protocol.quantile_method),
                tuple(ReasonCount(reason, count) for reason, count in sorted(reasons.items())),
            ))

    uncertainty = None

    if training_diagnostics is not None:
        if (training_diagnostics.get("mode") != "statistical"
                or training_diagnostics.get("source_sha256") != evaluation.training_source_sha256
                or training_diagnostics.get("observations") != evaluation.training_rows
                or not isinstance(training_diagnostics.get("statistics"), Mapping)):
            raise ValueError("training uncertainty must identify the frozen training fit")

        uncertainty = json.dumps(training_diagnostics["statistics"], allow_nan=False, sort_keys=True)

    return SimilarityReport(evaluation, tuple(metrics), shape, tuple(sorted(Environment().items())), uncertainty)


def _WriteReportText(path: str | Path, text: str) -> Path:
    """Replace a local report only after the complete UTF-8 snapshot is staged."""

    destination = Path(path)
    temporary = None

    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
                                prefix=f".{destination.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)

        os.replace(temporary, destination)

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    return destination


def SaveSimilarityJSON(report: SimilarityReport, path: str | Path) -> Path:
    """Save the complete report as strict, standalone JSON."""

    text = json.dumps(report.ToDict(), ensure_ascii=False, allow_nan=False, indent=2)

    return _WriteReportText(path, text + "\n")


def _UniqueObject(pairs: list) -> dict:
    """Reject duplicate fields, including inside the saved per-seed observations."""

    values = dict(pairs)

    if len(values) != len(pairs):
        raise ValueError("duplicate key in similarity report")

    return values


def _Measurement(values: dict) -> Measurement:
    """Validate a saved scalar without replacing absent data with a number."""

    item = Measurement(**values)

    if type(item.count) is not int or item.count < 0:
        raise ValueError("invalid measurement count")

    if item.value is not None and (type(item.value) not in (int, float) or not math.isfinite(item.value)):
        raise ValueError("invalid measurement value")

    if item.reason is not None and not isinstance(item.reason, str):
        raise ValueError("invalid measurement reason")

    return item


def _RestoreEvaluation(saved: dict) -> StatisticalEvaluation:
    """Check all declared seed observations against their recorded decision rules."""

    protocol = EvaluationProtocol.FromJSON(json.dumps(saved["protocol"], allow_nan=False))
    reference = tuple(_Measurement(value) for value in saved["reference"])
    runs = []
    grouped = {}

    for outcome in saved["runs"]:
        method, seed = outcome["method"], outcome["seed"]

        if not isinstance(method, str) or not method.strip() or type(seed) is not int:
            raise ValueError("invalid method or seed in similarity report")

        failure, path = outcome["failure"], outcome["path_fingerprint"]

        if (failure is None) != isinstance(path, str) or (failure is not None and (not isinstance(failure, str) or path is not None)):
            raise ValueError("a failed seed must be identified separately from a completed path")

        candidate = tuple(_Measurement(row["candidate"]) for row in outcome["metrics"])

        if failure is not None and any(item.value is not None or item.count for item in candidate):
            raise ValueError("a failed seed cannot supply measurements")

        comparable = not any(row["decision"]["reason"] == "observed and generated volume units are unavailable or incomparable"
                             for row in outcome["metrics"])
        metrics = CompareStatistics(protocol, reference, candidate, comparable_volume=comparable)
        run = SeedResult(method, seed, path, failure, metrics)
        runs.append(run)
        grouped.setdefault(method, []).append(run)

    ensemble = tuple(
        EnsembleMetric(method, observed.id, DecideEnsemble(protocol, {run.seed: run.metrics[index].decision for run in group}))
        for method, group in grouped.items() for index, observed in enumerate(reference)
    )

    if any(type(saved[key]) is not int or saved[key] <= 0 for key in ("training_rows", "holdout_rows")):
        raise ValueError("invalid history length in similarity report")

    if type(saved["initial_price"]) not in (float, int) or not 0 < saved["initial_price"] < math.inf:
        raise ValueError("invalid initial price in similarity report")

    fingerprints = tuple(saved[key] for key in ("training_source_sha256", "holdout_source_sha256",
                                                "fitted_configuration_fingerprint", "calendar_fingerprint"))

    if not all(isinstance(value, str) and value for value in fingerprints):
        raise ValueError("missing similarity provenance")

    return StatisticalEvaluation(protocol, protocol.Fingerprint(), *fingerprints, saved["initial_price"],
                                 saved["training_rows"], saved["holdout_rows"], reference, tuple(runs), ensemble)


def _RestoreShape(saved: dict, protocol: EvaluationProtocol) -> ShapeEvaluation:
    """Keep the original descriptive fit separate from statistical evidence."""

    values = tuple(_Measurement(row) for row in saved["measurements"])
    rules = (rule for rule in protocol.metrics if rule.group == "shape")
    decisions = tuple(DecideMetric(rule, item.value, item.count, reason=item.reason)
                      for rule, item in zip(rules, values, strict=True))
    turns = saved["turns"]

    if turns is not None:
        turns = TurnAgreement(tuple(turns["absolute_errors"]), turns["missed_turns"], turns["extra_splits"])

        if any(type(value) is not int or value < 0 for value in (*turns.absolute_errors, turns.missed_turns, turns.extra_splits)):
            raise ValueError("invalid turn counts in similarity report")

    return ShapeEvaluation(values, decisions, turns)


def LoadSimilarityJSON(path: str | Path) -> SimilarityReport:
    """Read an offline report and verify its summaries without regenerating market paths.

    The saved observations are evidence supplied by the file. Internal
    consistency checks cannot establish the authenticity of those inputs.
    """

    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_UniqueObject)
        evaluation = _RestoreEvaluation(payload["heldout_evaluation"])
        shape = payload["descriptive_shape"]
        uncertainty = payload["training_estimation_uncertainty"]
        environment, version = payload["environment"], payload["library_version"]

        if not isinstance(environment, dict) or not all(isinstance(value, str) for value in environment.values()):
            raise ValueError("invalid saved environment")

        if not isinstance(version, str) or not version or (uncertainty is not None and not isinstance(uncertainty, dict)):
            raise ValueError("invalid provenance in similarity report")

        report = BuildSimilarityReport(evaluation, shape=None if shape is None else _RestoreShape(shape, evaluation.protocol))
        report = replace(report, environment=tuple(sorted(environment.items())), library_version=version,
                         _training_uncertainty_json=None if uncertainty is None else json.dumps(uncertainty, sort_keys=True))
        canonical = json.dumps(report.ToDict(), allow_nan=False, sort_keys=True)

        if canonical != json.dumps(payload, allow_nan=False, sort_keys=True):
            raise ValueError("inconsistent similarity report, decisions or seed summaries")

    except (AttributeError, IndexError, KeyError, TypeError, ArithmeticError, RecursionError) as error:
        raise ValueError("invalid similarity report structure") from error

    return report
