"""Open a saved similarity report in the offline terminal Workbench."""

import argparse
import asyncio
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
import sys
from textwrap import wrap

from pricegenerator.scenarios.similarity_report import SimilarityReport


def SimilaritySummary(report: SimilarityReport, *, method: str = "fitted", columns: int = 80,
                      metric_id: str | None = None) -> tuple[str, ...]:
    """Summarize one comparison method in plain text without recomputing metrics."""

    if type(columns) is not int or columns < 24:
        raise ValueError("columns must be an integer of at least 24")

    metrics = [metric for metric in report.metrics if metric.method == method]

    if not metrics:
        raise ValueError("unknown similarity-report method")

    passing = sum(metric.decision.status == "pass" for metric in metrics)
    failing = sum(metric.decision.status == "fail" for metric in metrics)
    unavailable = len(metrics) - passing - failing
    seeds = ", ".join(map(str, report.evaluation.protocol.seeds))
    lines = [
        f"{method} · {passing} pass · {failing} fail · {unavailable} unassessed",
        f"Seeds: {seeds}",
    ]
    if metric_id is not None:
        selected = next((metric for metric in metrics if metric.reference.id == metric_id), None)

        if selected is None:
            raise ValueError("unknown similarity-report metric")

        reference = selected.reference
        estimate = "unavailable" if reference.value is None else f"{reference.value:.4g}"
        decision = selected.decision
        lines.extend((
            f"{metric_id} · {decision.status}",
            f"Reference {estimate} · n={reference.count} · tolerance {selected.tolerance:.4g} {reference.unit}"
            f" · minimum n={selected.minimum_count}",
            f"Paths · {decision.pass_count}/{decision.seed_count} pass · {decision.evaluated_count} evaluated",
        ))

        if reference.reason:
            lines.append(f"Reference · {reference.reason}")

        if decision.reason:
            lines.append(decision.reason)

        levels = selected.candidate_quantiles.levels
        estimates = selected.candidate_quantiles.values

        if estimates:
            quantiles = ", ".join(f"p{level * 100:g} {value:.4g}" for level, value in zip(levels, estimates, strict=True))
            lines.append(f"Path dispersion · {quantiles} {reference.unit}")

        for run in report.evaluation.runs:
            if run.method != method:
                continue

            comparison = next(item for item in run.metrics if item.reference.id == metric_id)
            value = comparison.candidate.value
            estimate = "unavailable" if value is None else f"{value:.4g}"
            reason = run.failure or comparison.decision.reason
            candidate_reason = comparison.candidate.reason

            if candidate_reason is not None and candidate_reason != reason:
                reason = f"{reason} · {candidate_reason}" if reason else candidate_reason

            error = comparison.decision.error
            difference = f" · error {error:.4g}" if error is not None else ""
            line = f"Seed {run.seed} · {comparison.decision.status} · estimate {estimate} · n={comparison.candidate.count}{difference}"
            lines.append(f"{line} · {reason}" if reason else line)

        return tuple(line for paragraph in lines for line in wrap(paragraph, width=columns))

    notices = [next((metric for metric in metrics if metric.decision.status == status), None)
               for status in ("fail", "not-evaluated")]

    for metric in notices:
        if metric is None:
            continue

        status = metric.decision.status
        name = metric.reference.id
        tolerance = f"{metric.tolerance:.4g} {metric.reference.unit}"

        if metric.error_quantiles.count:
            middle = metric.error_quantiles.levels.index(.5)
            message = f"p50 error {metric.error_quantiles.values[middle]:.4g}, tolerance {tolerance}"

        else:
            reason = metric.reasons[0].reason if metric.reasons else metric.decision.reason
            message = f"{reason or 'metric unavailable'}, tolerance {tolerance}"

        lines.append(f"{name} · {status} · {message}")

    return tuple(line for paragraph in lines for line in wrap(paragraph, width=columns))


def Main() -> None:
    """Load one local report and start its read-only viewer."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="Path to a scenario similarity JSON report.")
    arguments = parser.parse_args()

    if find_spec("textual") is None:
        parser.error("Install the optional workbench with pip install 'pricegenerator[terminal]'.")

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("The similarity viewer needs an interactive terminal.")

    from pricegenerator.scenarios.similarity_report import LoadSimilarityJSON
    from pricegenerator.workbench.__main__ import _Offline
    from pricegenerator.workbench.similarity_viewer import SimilarityViewer

    try:
        report = LoadSimilarityJSON(arguments.report)

    except (OSError, ValueError) as error:
        parser.error(str(error))

    # Initialize the platform wakeup socket before enabling the offline guard.
    with closing(asyncio.SelectorEventLoop()) as loop:
        sys.addaudithook(_Offline)

        try:
            loop.run_until_complete(SimilarityViewer(report).run_async())

        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())


if __name__ == "__main__":
    Main()
