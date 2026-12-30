"""Render prepared similarity evidence as a self-contained offline report."""

from html import escape
import json
from pathlib import Path

from pricegenerator.rendering.adapters import FromDataFrame
from pricegenerator.rendering.interactive import RenderInteractive
from pricegenerator.rendering.spec import ChartSpec
from pricegenerator.scenarios.history import ReferenceHistory
from pricegenerator.scenarios.similarity_report import SeedQuantiles, SimilarityReport, _WriteReportText


def HoldoutChartSpec(report: SimilarityReport, holdout: ReferenceHistory) -> ChartSpec | None:
    """Attach the verified observed OHLCV window as optional price context."""

    evaluation = report.evaluation

    if holdout.source_sha256 != evaluation.holdout_source_sha256 or holdout.calendar_fingerprint != evaluation.calendar_fingerprint:
        raise ValueError("chart observations must identify the evaluated reference window")

    if not holdout.volume_available:
        return None

    summary = (
        f"Observed evaluation candles: {evaluation.holdout_rows}",
        f"Protocol digest: {evaluation.protocol_fingerprint}",
        f"Independent path origin: {evaluation.initial_price:.6g}",
    )

    return FromDataFrame(holdout.Frame(), title="Observed evaluation candles", summary=summary)


def _Value(value: float | None) -> str:
    """Display an unavailable measurement explicitly."""

    return "Unavailable" if value is None else format(value, ".6g")


def _QuantileText(quantiles: SeedQuantiles) -> str:
    """Format the stored dispersion and keep its effective count visible."""

    if not quantiles.count:
        return "Unavailable"

    pairs = ", ".join(f"p{level * 100:g} {_Value(value)}" for level, value in zip(quantiles.levels, quantiles.values, strict=True))

    return f"{pairs} (n={quantiles.count})"


def _MetricRows(report: SimilarityReport) -> str:
    """Draw a correctly scaled pass-count bar and the stored metric evidence."""

    rows = []

    for metric in report.metrics:
        decision = metric.decision
        reasons = [f"{item.reason} ({item.seeds})" for item in metric.reasons]

        if decision.reason:
            reasons.insert(0, decision.reason)

        count = f"{decision.pass_count}/{decision.seed_count} pass, {decision.evaluated_count} evaluated"
        meter = f'<meter min="0" max="{decision.seed_count}" value="{decision.pass_count}" aria-label="{escape(count)}"></meter>'
        rows.append(
            f'<tr><th scope="row">{escape(metric.method)}<small>{escape(metric.reference.id)}</small></th>'
            f"<td>{escape(metric.reference.unit)}<small>Reference {_Value(metric.reference.value)} (n={metric.reference.count})</small></td>"
            f"<td>{_QuantileText(metric.candidate_quantiles)}</td><td>{_QuantileText(metric.error_quantiles)}</td>"
            f"<td>{metric.tolerance:.6g}<small>Minimum n={metric.minimum_count}</small></td>"
            f'<td><strong class="{escape(decision.status)}">{escape(decision.status)}</strong>{meter}<small>{escape(count)}</small></td>'
            f'<td>{escape(" · ".join(reasons)) or "—"}</td></tr>'
        )

    return "\n".join(rows)


def _SeedRows(report: SimilarityReport) -> str:
    """Expose the actual estimates and decisions for every declared run."""

    rows = []

    for run in report.evaluation.runs:
        for comparison in run.metrics:
            candidate = comparison.candidate
            decision = comparison.decision
            reason = run.failure or decision.reason or "—"
            rows.append(
                f'<tr><th scope="row">{escape(run.method)}<small>Seed {run.seed}</small></th>'
                f"<td>{escape(candidate.id)}<small>{escape(candidate.unit)}</small></td>"
                f"<td>{_Value(candidate.value)}<small>n={candidate.count}</small></td>"
                f"<td>{_Value(decision.error)}</td><td>{decision.tolerance:.6g}</td>"
                f'<td class="{escape(decision.status)}">{escape(decision.status)}</td><td>{escape(reason)}</td></tr>'
            )

    return "\n".join(rows)


def _Shape(report: SimilarityReport) -> str:
    """Show in-sample shape evidence outside the held-out results table."""

    if report.descriptive_shape is None:
        return ""

    rows = "".join(
        f"<li>{escape(measurement.id)}: {_Value(measurement.value)} {escape(measurement.unit)} "
        f"(n={measurement.count}, {escape(decision.status)})"
        + (f" — {escape(decision.reason)}" if decision.reason else "") + "</li>"
        for measurement, decision in zip(report.descriptive_shape.measurements, report.descriptive_shape.decisions, strict=True)
    )

    return f'<section><h2>Descriptive shape</h2><p>Fit-window observations.</p><ul>{rows}</ul></section>'


def RenderSimilarityHTML(report: SimilarityReport, *, holdout: ReferenceHistory | None = None) -> str:
    """Render the offline metric chart, seed details and optional observed price context."""

    evaluation = report.evaluation
    limits = "".join(f"<li>{escape(limit)}</li>" for limit in report.limitations)
    seeds = ", ".join(map(str, evaluation.protocol.seeds))
    observation_chart = ""
    training = report.TrainingUncertainty()
    training_section = ""

    if holdout is not None:
        spec = HoldoutChartSpec(report, holdout)

        if spec is not None:
            content = escape(RenderInteractive(spec), quote=True)
            observation_chart = ('<details><summary>Observed evaluation candles</summary>'
                                 f'<iframe title="Observed evaluation candlesticks" sandbox="allow-scripts" srcdoc="{content}"></iframe></details>')

        else:
            observation_chart = "<p>The evaluation source contains price bars with unobserved activity.</p>"

    if training is not None:
        details = escape(json.dumps(training, ensure_ascii=False, allow_nan=False, indent=2))
        training_section = f"<details><summary>Training estimation uncertainty</summary><pre>{details}</pre></details>"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scenario similarity report</title>
<style>
:root {{color-scheme:light dark;font:1rem/1.45 system-ui,sans-serif}}
body {{max-width:95rem;margin:auto;padding:1.2rem}}
.overflow {{overflow:auto}}
table {{border-collapse:collapse;width:100%;font-size:.875rem}}
caption {{text-align:left;padding:.6rem 0}}
td, th {{text-align:left;vertical-align:top;padding:.45rem;border-bottom:1px solid #8887}}
small, meter {{display:block}}
.pass {{color:light-dark(#116347,#75dbac)}}
.fail {{color:light-dark(#982f32,#ff9894)}}
.not-evaluated {{color:light-dark(#535b66,#b9c3cf)}}
details {{margin:1rem 0}}
iframe {{width:100%;height:55rem;border:0}}
pre {{max-height:24rem;overflow:auto}}
</style>
</head>
<body>
<main>
<h1>Scenario similarity report</h1>
<p>{evaluation.training_rows:,} training bars · {evaluation.holdout_rows:,} evaluation bars ·
Independent origin {_Value(evaluation.initial_price)}</p>
<p>Declared seeds: {escape(seeds)}</p>
<p>{escape(evaluation.fit_policy)}</p>
<section>
<h2>Held-out metric decisions</h2>
<div class="overflow"><table>
<caption>Bars show passing seeds out of all declared seeds for each method and metric.</caption>
<thead><tr><th scope="col">Method and metric</th><th scope="col">Units and reference</th>
<th scope="col">Seed estimates</th><th scope="col">Seed errors</th><th scope="col">Tolerance</th>
<th scope="col">Decision</th><th scope="col">Reasons</th></tr></thead>
<tbody>{_MetricRows(report)}</tbody>
</table></div>
<details><summary>All seeded results ({len(evaluation.runs)})</summary>
<div class="overflow"><table>
<thead><tr><th scope="col">Method and seed</th><th scope="col">Metric</th><th scope="col">Estimate</th>
<th scope="col">Error</th><th scope="col">Tolerance</th><th scope="col">Decision</th><th scope="col">Reason</th></tr></thead>
<tbody>{_SeedRows(report)}</tbody>
</table></div></details>
</section>
{observation_chart}
{_Shape(report)}
{training_section}
<section><h2>Evidence limits</h2><ul>{limits}</ul></section>
</main>
</body>
</html>
"""


def SaveSimilarityHTML(report: SimilarityReport, path: str | Path, *, holdout: ReferenceHistory | None = None) -> Path:
    """Save an offline comparison and optional chart without opening a viewer."""

    return _WriteReportText(path, RenderSimilarityHTML(report, holdout=holdout))
