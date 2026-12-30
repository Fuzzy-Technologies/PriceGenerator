"""Check one reporting model across JSON, offline charts and terminal summaries."""

from dataclasses import replace
from hashlib import sha256
import asyncio
import json

import pytest

from pricegenerator.rendering.similarity import HoldoutChartSpec, SaveSimilarityHTML
from pricegenerator.scenarios.evaluation_protocol import DateWindow, DecideEnsemble, DecideMetric, FiveYearDailyProtocol
from pricegenerator.scenarios.history import ReadPriceHistory, ReadReference
from pricegenerator.scenarios.market_metrics import (
    CompareStatistics, EnsembleMetric, Measurement, SeedResult, ShapeEvaluation, StatisticalEvaluation,
)
from pricegenerator.scenarios.shape import TurnAgreement
from pricegenerator.scenarios.similarity_report import BuildSimilarityReport, LoadSimilarityJSON, SaveSimilarityJSON
from pricegenerator.workbench.similarity import SimilaritySummary


def _Holdout(path, volume=True):
    """Provide a tiny observed window distinct from all generated pathways."""

    column = ",volume" if volume else ""
    rows = (f"2024-01-0{day}T00:00:00Z,{day+9},{day+11},{day+8},{day+10}"
            + (f",{day+2}" if volume else "") for day in range(1, 7))
    path.write_text(
        f"datetime,open,high,low,close{column}\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )

    return (ReadReference if volume else ReadPriceHistory)(path)


def _Evidence(history):
    """Set up hand-calculated seed dispositions independently of rendering."""

    base = FiveYearDailyProtocol()
    shape, move, volume = base.metrics[0], base.metrics[3], base.metrics[-1]
    protocol = replace(base, seeds=(0, 7, 42), minimum_evaluable_seeds=2,
                       holdout=DateWindow("2024-01-01", "2024-01-07"), minimum_holdout_rows=6,
                       metrics=(shape, replace(move, tolerance=.2, minimum_count=2), replace(volume, minimum_count=2)))
    reference = (Measurement(move.id, move.unit, 5, .7), Measurement(volume.id, volume.unit, 0, None, "volume unobserved"))
    runs = []

    for seed, value in ((0, .65), (7, .91), (42, None)):
        reason = "broken <seed> output" if seed == 42 else None
        candidate = (
            Measurement(move.id, move.unit, 0 if reason else 5, value, reason),
            Measurement(volume.id, volume.unit, 0, None, reason or "volume unobserved"),
        )
        measurements = CompareStatistics(protocol, reference, candidate, comparable_volume=False)
        runs.append(SeedResult("fitted", seed, None if reason else sha256(str(seed).encode()).hexdigest(), reason, measurements))

    methods = ("fitted", "flat", "iid_training", *(f"contiguous_training/{size}" for size in protocol.block_sizes), "shuffle_control")
    ensemble = tuple(EnsembleMetric(method, metric.id, DecideEnsemble(
        protocol, {run.seed: run.metrics[index].decision for run in runs},
    )) for method in methods for index, metric in enumerate(reference))
    paths = tuple(replace(run, method=method) for method in methods for run in runs)

    return StatisticalEvaluation(
        protocol, protocol.Fingerprint(), sha256(b"training-file").hexdigest(), history.source_sha256,
        sha256(b"fitted-configuration").hexdigest(), history.calendar_fingerprint, 9.0, 1461, 6, reference, paths, ensemble,
    )


def _Diagnostics(evaluation):
    """Supply a bounded training interval independent of the holdout outcomes."""

    return {"mode": "statistical", "source_sha256": evaluation.training_source_sha256,
            "observations": evaluation.training_rows, "statistics": {
                "schema_version": 1, "training_fingerprint": sha256(b"training-candles").hexdigest(),
                "options": {}, "phases": [{"start_bar": 0, "end_bar": evaluation.training_rows,
                                          "estimates": [{"count": 100, "value": 0, "interval_95": [-.01, .01],
                                                         "interval_reason": None, "interval_replicates": 96}]}],
            }}


def test_OneJSONReportKeepsAllSeedsAndPreservesUncertaintyScope(tmp_path):
    """Verify path quantiles, unavailable counts, failure reasons and separate training intervals."""

    evaluation = _Evidence(_Holdout(tmp_path / "holdout.csv"))
    diagnostics = _Diagnostics(evaluation)
    uncertainty = diagnostics["statistics"]
    shape = ShapeEvaluation(
        (Measurement("shape_log_close_rmse", "log price ratio", 200, .016),),
        (DecideMetric(evaluation.protocol.metrics[0], .016, 200),), None,
    )
    report = BuildSimilarityReport(evaluation, shape=shape, training_diagnostics=diagnostics)
    path = SaveSimilarityJSON(report, tmp_path / "report.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    move, volume = report.metrics[:2]

    assert payload["kind"] == "scenario_similarity" and payload["schema_version"] == 1
    assert [run["seed"] for run in payload["heldout_evaluation"]["runs"]] == [0, 7, 42] * 7
    assert payload["heldout_evaluation"]["runs"][2]["failure"] == "broken <seed> output"
    assert move.candidate_quantiles.count == 2 and move.candidate_quantiles.values == pytest.approx((.663, .78, .897))
    assert move.error_quantiles.values == pytest.approx((.058, .13, .202))
    assert move.decision.status == "fail" and move.decision.pass_count == 1 and move.decision.seed_count == 3
    assert volume.decision.status == "not-evaluated" and volume.error_quantiles.values == ()
    assert payload["descriptive_shape"]["scope"] == "descriptive_fit_window"
    assert payload["training_estimation_uncertainty"] == uncertainty
    uncertainty["phases"][0]["estimates"][0]["interval_95"][0] = 9
    assert report.TrainingUncertainty()["phases"][0]["estimates"][0]["interval_95"][0] == -.01
    rendered = SaveSimilarityHTML(report, tmp_path / "with-training.html").read_text(encoding="utf-8")
    assert "<h2>Descriptive shape</h2>" in rendered
    assert "<summary>Training estimation uncertainty</summary>" in rendered
    assert "-0.01" in rendered


def test_ReportRequiresEverySeedAndMatchingTrainingEvidence(tmp_path):
    """Reject partial ensembles and uncertainty from a different reference."""

    evaluation = _Evidence(_Holdout(tmp_path / "holdout.csv"))

    with pytest.raises(ValueError, match="all preregistered seeds"):
        BuildSimilarityReport(replace(evaluation, runs=evaluation.runs[:-1]))

    with pytest.raises(ValueError, match="frozen training fit"):
        BuildSimilarityReport(evaluation, training_diagnostics={"mode": "statistical", "source_sha256": "other"})


def test_OfflineChartUsesObservedCandlesAndEscapesAllSeedEvidence(tmp_path):
    """Render a genuine ChartSpec plus metric bars, preserving the failed run."""

    source = _Holdout(tmp_path / "observed.csv")
    report = BuildSimilarityReport(_Evidence(source))
    spec = HoldoutChartSpec(report, source)
    html = SaveSimilarityHTML(report, tmp_path / "report.html", holdout=source).read_text(encoding="utf-8")

    assert tuple(candle.close for candle in spec.candles) == (11, 12, 13, 14, 15, 16)
    assert tuple(candle.volume for candle in spec.candles) == (3, 4, 5, 6, 7, 8)
    assert "<meter" in html and "1/3 pass, 2 evaluated" in html
    assert "Seed 42" in html and "broken &lt;seed&gt; output" in html and "broken <seed> output" not in html
    assert "PriceGeneratorView.Mount" in html and 'sandbox="allow-scripts"' in html
    assert "p50 0.78" in html and "Minimum n=2" in html

    another = _Holdout(tmp_path / "no-volume.csv", volume=False)

    with pytest.raises(ValueError, match="evaluated reference window"):
        HoldoutChartSpec(report, another)


def test_PriceOnlyReportStillChartsDecisionsAndSummarizesWorkbench(tmp_path):
    """Render method evidence without creating a zero-volume OHLCV chart."""

    history = _Holdout(tmp_path / "price-only.csv", volume=False)
    report = BuildSimilarityReport(_Evidence(history))
    assert HoldoutChartSpec(report, history) is None
    html = SaveSimilarityHTML(report, tmp_path / "price-only.html", holdout=history).read_text(encoding="utf-8")
    summary = SimilaritySummary(report, columns=64)
    text = "\n".join(summary)

    assert "<meter" in html and "unobserved activity" in html and "<iframe" not in html
    assert all(len(line) <= 64 for line in summary) and len(summary) <= 9
    assert "0 pass" in text and "1 fail" in text and "1 unassessed" in text
    assert "Seeds: 0, 7, 42" in text
    assert "p50 error 0.13" in text and "tolerance 0.2" in text
    assert "volume_abs_return_correlation" in text

    metric = report.metrics[0].reference.id
    details = "\n".join(SimilaritySummary(report, columns=64, metric_id=metric))
    assert "Seed 0 · pass · estimate 0.65" in details
    assert "Seed 7 · fail · estimate 0.91" in details
    assert "Seed 42 · not-evaluated" in details and "broken <seed> output" in " ".join(details.split())


def test_KeyboardViewerKeepsEverySeedAndItsDisposition(tmp_path, monkeypatch):
    """Browse methods and recorded seed evidence at both terminal sizes."""

    pytest.importorskip("textual")
    from textual.containers import VerticalScroll
    from textual.widgets import DataTable, Static

    from pricegenerator.workbench.similarity_viewer import SimilarityViewer

    monkeypatch.setenv("NO_COLOR", "1")
    evaluation = _Evidence(_Holdout(tmp_path / "observed.csv"))
    report = BuildSimilarityReport(evaluation)
    snapshot = report.ToDict()

    async def Drive() -> None:
        """Use only the viewer's public keyboard bindings."""

        app = SimilarityViewer(report)

        async with app.run_test(size=(80, 24)) as pilot:
            table = app.query_one(DataTable)
            method = app.query_one("#similarity-method", Static)
            assert app.focused is table and table.row_count == 2
            assert "Method 1/7 · fitted" in method.content.plain
            assert table.get_cell_at((0, 1)) == "fail"
            assert table.get_cell_at((1, 1)) == "unassessed"
            await pilot.press("right", "right", "right", "right", "right", "right", "enter")
            details = app.screen.query_one("#similarity-detail-text", Static).content.plain
            assert "Method 7/7 · shuffle_control" in method.content.plain
            assert "tolerance 0.2" in details and "Path dispersion · p5 0.663, p50 0.78, p95 0.897" in details
            assert "Seed 0 · pass · estimate 0.65" in details and "Seed 7 · fail · estimate 0.91" in details
            assert "Seed 42 · not-evaluated" in details and "broken <seed> output" in " ".join(details.split())
            assert isinstance(app.focused, VerticalScroll)
            await pilot.resize_terminal(120, 32)
            assert details == app.screen.query_one("#similarity-detail-text", Static).content.plain
            await pilot.press("escape", "down", "enter")
            details = app.screen.query_one("#similarity-detail-text", Static).content.plain
            assert "volume_abs_return_correlation · not-evaluated" in details
            assert "estimate unavailable" in details
            assert "volume unobserved" in details
            await pilot.press("escape", "i")
            info = app.screen.query_one("#similarity-detail-text", Static).content.plain
            assert "Seeds: 0, 7, 42" in info and "Training estimation uncertainty · Unavailable" in info
            assert "Seed quantiles describe dispersion across generated paths." in info
            await pilot.press("escape", "left", "q")
            assert not app.is_running

    asyncio.run(Drive())
    assert report.ToDict() == snapshot


def test_ReopenSavedReportWithoutRecomputingPaths(tmp_path):
    """Retain the original environment, failed seed, shape and training provenance."""

    evidence = _Evidence(_Holdout(tmp_path / "holdout.csv"))
    rule = evidence.protocol.metrics[0]
    shape = ShapeEvaluation((Measurement(rule.id, rule.unit, 200, .016),), (DecideMetric(rule, .016, 200),),
                            TurnAgreement((0, 3), 1, 0))
    report = BuildSimilarityReport(evidence, shape=shape, training_diagnostics=_Diagnostics(evidence))
    original = replace(report, library_version="2.4.dev99", environment=(("Python", "3.14.11"),))
    path = SaveSimilarityJSON(original, tmp_path / "report.json")
    assert LoadSimilarityJSON(path) == original
    path.unlink()
    assert original.evaluation.runs[-1].failure == "broken <seed> output"


@pytest.mark.parametrize(("damage", "message"), [
    ("missing_baseline", "every preregistered evaluation method"),
    ("short_holdout", "preregistered row floor"),
    ("incomplete_daily_window", "complete UTC daily window"),
    ("source_digest", "canonical SHA-256 fingerprints"),
    ("path_digest", "canonical SHA-256 path fingerprint"),
    ("uncertainty_count", "invalid training uncertainty observation or resample count"),
    ("uncertainty_interval", "invalid training uncertainty interval"),
])
def test_ReopenRejectsIncompleteBaselinesAndInvalidProvenance(damage, message, tmp_path):
    """Reject removals and revisions that leave the per-seed summaries self-consistent."""

    evaluation = _Evidence(_Holdout(tmp_path / "history.csv"))
    report = BuildSimilarityReport(evaluation, training_diagnostics=_Diagnostics(evaluation))
    path = SaveSimilarityJSON(report, tmp_path / "report.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    heldout = payload["heldout_evaluation"]
    estimate = payload["training_estimation_uncertainty"]["phases"][0]["estimates"][0]

    match damage:
        case "missing_baseline":
            for record, field in ((heldout, "runs"), (heldout, "ensemble"), (payload, "seed_dispersion")):
                record[field] = [row for row in record[field] if row["method"] != "shuffle_control"]
        case "short_holdout":
            heldout["holdout_rows"] = 2
        case "incomplete_daily_window":
            heldout["training_rows"] -= 1
        case "source_digest":
            heldout["training_source_sha256"] = "training-file"
        case "path_digest":
            heldout["runs"][0]["path_fingerprint"] = "generated-path"
        case "uncertainty_count":
            estimate["interval_replicates"] = -1
        case "uncertainty_interval":
            estimate["interval_95"].reverse()

    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        LoadSimilarityJSON(path)


@pytest.mark.parametrize("damage", ["unknown", "duplicate", "omission", "status", "estimate", "unit", "seed", "count", "version"])
def test_ReopenRejectsInconsistentEvidence(damage, tmp_path):
    """A stable-looking top line cannot replace the underlying seed evidence."""

    report = BuildSimilarityReport(_Evidence(_Holdout(tmp_path / "history.csv")))
    path = SaveSimilarityJSON(report, tmp_path / "report.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    runs = payload["heldout_evaluation"]["runs"]

    match damage:
        case "unknown":
            payload["extra"] = None
        case "omission":
            del runs[-1]
        case "status":
            payload["seed_dispersion"][0]["decision"]["status"] = "pass"
        case "estimate":
            runs[0]["metrics"][0]["candidate"]["value"] += .2
        case "unit":
            runs[0]["metrics"][0]["candidate"]["unit"] = "other"
        case "seed":
            runs[0]["seed"] = False
        case "count":
            runs[0]["metrics"][0]["candidate"]["count"] = -1
        case "version":
            payload["schema_version"] = True

    source = json.dumps(payload)

    if damage == "duplicate":
        source = '{"kind":"scenario_similarity",' + source[1:]

    path.write_text(source, encoding="utf-8")

    with pytest.raises(ValueError):
        LoadSimilarityJSON(path)
