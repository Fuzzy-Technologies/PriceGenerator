"""Format prepared similarity evidence for the terminal Workbench."""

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

        lines.append(f"{metric_id} · tolerance {selected.tolerance:.4g} {selected.reference.unit}")

        for run in report.evaluation.runs:
            if run.method != method:
                continue

            comparison = next(item for item in run.metrics if item.reference.id == metric_id)
            value = comparison.candidate.value
            estimate = "unavailable" if value is None else f"{value:.4g}"
            reason = run.failure or comparison.decision.reason
            line = f"Seed {run.seed} · {comparison.decision.status} · estimate {estimate}"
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
