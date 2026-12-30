"""Build one versioned report from completed evaluation and training evidence."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

import numpy as np

from pricegenerator._version import __version__
from pricegenerator.scenario import Environment
from pricegenerator.scenarios.evaluation_protocol import EnsembleDecision
from pricegenerator.scenarios.market_metrics import Measurement, ShapeEvaluation, StatisticalEvaluation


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
            "library_version": __version__,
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
