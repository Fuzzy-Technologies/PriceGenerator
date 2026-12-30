"""Verify held-out baselines, shape metrics and a meaningful shuffle control."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import math
from statistics import quantiles

import numpy as np
import pandas as pd
import pytest

from pricegenerator import Generate, GenerationConfig
from pricegenerator.io import WriteCSV
from pricegenerator.scenarios import SessionClockSpec, SessionWindow, market_metrics
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.evaluation_protocol import DateWindow, FiveYearDailyProtocol
from pricegenerator.scenarios.history import ConstantVolume, ReadPriceHistory, ReadReference, ReferenceDescription
from pricegenerator.scenarios.market_metrics import (
    CompareStatistics, EvaluateHoldout, EvaluateShape, MeasureStatistics, PrepareEvaluation, ShufflePath,
)
from pricegenerator.scenarios.shape import DetectPhases, ShapeOptions


def _Candles(closes, *, initial=100.0):
    """Build hand-checkable geometry from a sequence of positive closes."""

    closing = np.asarray(closes, dtype=float)
    opening = np.concatenate(([initial], closing[:-1]))

    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=len(closing), freq="D", tz="UTC"),
        "open": opening, "high": np.maximum(opening, closing) * 1.04,
        "low": np.minimum(opening, closing) * .96, "close": closing,
        "volume": np.arange(len(closing), dtype=float) + 10,
    })


def _Synthetic(path, window, seed, initial):
    """Write a synthetic daily file with exactly the declared UTC dates."""

    start = datetime.fromisoformat(window.start).replace(tzinfo=timezone.utc)
    stop = datetime.fromisoformat(window.stop).replace(tzinfo=timezone.utc)
    frame = Generate(GenerationConfig(
        seed=seed, horizon=(stop - start).days, start=start, timeframe_seconds=86400, initial_price=initial,
    ))
    WriteCSV(frame, path)
    description = ReferenceDescription(instrument="SYNTHETIC", price_unit="test-price", volume_unit="trades")

    return ReadReference(path, description=description)


def test_MultiHorizonTailMeasuresAndGeometryHaveIndependentOracles():
    """Compare every declared return horizon and both wick quantities against hand calculations."""

    closes = [100 * math.exp((bar % 9) / 100 + bar / 1000) for bar in range(165)]
    protocol = FiveYearDailyProtocol()
    measured = {metric.id: metric for metric in MeasureStatistics(_Candles(closes), protocol)}

    for horizon in (1, 5, 20, 60):
        returns = [math.log(closes[bar] / closes[bar - horizon]) for bar in range(horizon, len(closes))]
        oracle = quantiles(returns, n=100, method="inclusive")

        for percentile in (5, 50, 95):
            result = measured[f"close_move_{horizon}_p{percentile:02}"]
            assert result.count == len(returns)
            assert result.value == pytest.approx(oracle[percentile - 1], abs=1e-14)

    assert measured["upper_wick_log_mean"].value == pytest.approx(math.log(1.04))
    assert measured["lower_wick_log_mean"].value == pytest.approx(-math.log(.96))
    assert measured["volume_abs_return_correlation"].count == 164

    drawdown = {metric.id: metric for metric in MeasureStatistics(_Candles([100, 110, 88, 85, 110, 121]), protocol)}
    assert drawdown["drawdown_depth"].value == pytest.approx(1 - 85 / 110)
    assert drawdown["drawdown_duration"].value == 2
    assert drawdown["close_move_20_p05"].value is None and drawdown["close_move_20_p05"].count == 0


@pytest.mark.parametrize("unit", ("us", "ns"))
def test_ShuffledJointObservationsDestroyClusteredVolatilityButKeepMarginals(unit):
    """Exercise an order-breaking control on deliberate absolute-return clusters."""

    sizes = np.repeat([.002, .05, .002, .05], 60)
    steps = sizes * np.resize([1.0, -1.0], len(sizes))
    source = _Candles(100 * np.exp(np.cumsum(steps)))
    timestamps = pd.date_range("2026-01-01", periods=len(source), freq="D", tz="UTC", unit=unit)
    source["datetime"] = timestamps + pd.Timedelta(1, unit=unit)
    expected = source["datetime"].dt.as_unit("ns")
    protocol = FiveYearDailyProtocol()
    shuffled = ShufflePath(source, 100, seed=7)
    reference = MeasureStatistics(source, protocol)
    control = MeasureStatistics(shuffled, protocol)
    compared = {item.reference.id: item for item in CompareStatistics(protocol, reference, control, comparable_volume=True)}

    pd.testing.assert_series_equal(shuffled["datetime"], expected, check_exact=True)
    assert sorted(shuffled["volume"]) == sorted(source["volume"])
    assert compared["body_log_std"].decision.status == "pass"
    assert compared["body_log_std"].decision.error < 1e-12
    assert compared["range_log_mean"].decision.error < 1e-12
    assert compared["close_move_1_p95"].decision.status == "pass"
    assert compared["abs_return_lag_1"].reference.value > .95
    assert abs(compared["abs_return_lag_1"].candidate.value) < .20
    assert compared["abs_return_lag_1"].decision.status == "fail"


def test_ScheduledShuffleRetainsTheOriginalClosureClassOfEachInnovation():
    """Randomize order without moving an observed closure opening into an ordinary bar."""

    source = _Candles([100, 101, 102, 110, 108, 111])
    source["datetime"] = pd.to_datetime([
        "2026-01-05T09:00:00Z", "2026-01-05T10:00:00Z", "2026-01-05T11:00:00Z",
        "2026-01-07T09:00:00Z", "2026-01-07T10:00:00Z", "2026-01-07T11:00:00Z",
    ], utc=True).as_unit("ns")
    sampled = ShufflePath(source, 100, seed=7, timeframe_seconds=3600)

    assert sampled["datetime"].equals(source["datetime"])
    assert sampled["volume"].iloc[0] == source["volume"].iloc[0]
    assert sampled["volume"].iloc[3] == source["volume"].iloc[3]
    assert sorted(sampled["volume"].iloc[[1, 2, 4, 5]]) == sorted(source["volume"].iloc[[1, 2, 4, 5]])


def test_FittedIidAndBlockPathsStayIndependentOfHoldoutValues(tmp_path):
    """Freeze all inputs before opening synthetic holdouts with different price paths."""

    protocol = replace(
        FiveYearDailyProtocol(), training=DateWindow("2023-08-01", "2024-01-01"),
        holdout=DateWindow("2024-01-01", "2024-07-01"), minimum_training_rows=120, minimum_holdout_rows=120,
        seeds=(0, 7), minimum_evaluable_seeds=2,
    )
    training = _Synthetic(tmp_path / "training.csv", protocol.training, 91, 100)
    prepared = PrepareEvaluation(protocol, training)
    first = _Synthetic(tmp_path / "holdout-a.csv", protocol.holdout, 9, 400)
    second = _Synthetic(tmp_path / "holdout-b.csv", protocol.holdout, 18, 800)
    reports = EvaluateHoldout(prepared, first), EvaluateHoldout(prepared, second)
    methods = {
        "fitted", "flat", "iid_training", "contiguous_training/5", "contiguous_training/20",
        "contiguous_training/60", "shuffle_control",
    }

    assert all(report.initial_price == training.Frame()["close"].iloc[-1] for report in reports)
    assert reports[0].initial_price != first.Frame()["open"].iloc[0]
    assert reports[0].reference != reports[1].reference and reports[0].holdout_source_sha256 != reports[1].holdout_source_sha256

    first_paths, second_paths = (
        {(run.method, run.seed): run.path_fingerprint for run in report.runs} for report in reports
    )

    assert set(first_paths) == {(method, seed) for method in methods for seed in protocol.seeds}
    assert first_paths == second_paths and all(first_paths.values()), [run.failure for run in reports[0].runs]
    assert all("shape_" not in metric.id for metric in reports[0].reference)
    assert len(reports[0].ensemble) == len(methods) * len(reports[0].reference)
    assert json.loads(json.dumps(reports[0].ToDict(), allow_nan=False))["schema_version"] == 1

    flat_volume = next(result for result in reports[0].ensemble
                       if result.method == "flat" and result.metric_id == "volume_abs_return_correlation")
    assert flat_volume.decision.status == "not-evaluated"
    fitted_volume = next(result for result in reports[0].ensemble
                         if result.method == "fitted" and result.metric_id == "volume_abs_return_correlation")
    assert fitted_volume.decision.status in {"pass", "fail"}


def test_EvaluationRechecksTheFrozenInputsBeforeOpeningHoldout(tmp_path, monkeypatch):
    """Reject replaced plans, origins and training candles before measuring the holdout."""

    protocol = replace(
        FiveYearDailyProtocol(), training=DateWindow("2023-08-01", "2024-01-01"),
        holdout=DateWindow("2024-01-01", "2024-07-01"), minimum_training_rows=120, minimum_holdout_rows=120,
        seeds=(0,), minimum_evaluable_seeds=1,
    )
    training = _Synthetic(tmp_path / "training.csv", protocol.training, 91, 100)
    prepared = PrepareEvaluation(protocol, training)
    original_rows = prepared.training.Frame()
    training._frame.loc[0, ["open", "high", "low", "close"]] *= 1.05
    pd.testing.assert_frame_equal(prepared.training.Frame(), original_rows)

    def FailIfOpened(*_, **__):
        """Detect any attempted holdout access through the evaluation gate."""

        pytest.fail("invalid preparation reached holdout validation")

    monkeypatch.setattr(market_metrics, "CheckHoldout", FailIfOpened)
    last_phase = replace(prepared.fitted.phases[-1], drift_log_return_per_bar=.02)
    different_plan = replace(prepared.fitted, phases=(*prepared.fitted.phases[:-1], last_phase))
    with pytest.raises(ValueError, match="fitted configuration changed"):
        EvaluateHoldout(replace(prepared, fitted=different_plan), None)

    with pytest.raises(ValueError, match="training snapshot or evaluation settings changed"):
        EvaluateHoldout(replace(prepared, fitted=different_plan,
                                fitted_configuration_fingerprint=market_metrics._ConfigurationFingerprint(different_plan)), None)

    with pytest.raises(ValueError, match="training snapshot or evaluation settings changed"):
        EvaluateHoldout(replace(prepared, frozen=replace(prepared.frozen, initial_price=1)), None)

    with pytest.raises(ValueError, match="training snapshot or evaluation settings changed"):
        EvaluateHoldout(replace(prepared, volume_policy=ConstantVolume(1, "simulated trades")), None)

    with pytest.raises(ValueError, match="evaluation protocol changed"):
        EvaluateHoldout(replace(prepared, protocol=replace(protocol, seeds=(7,))), None)

    prepared.training._frame.loc[0, ["open", "high", "low", "close"]] *= 1.01
    with pytest.raises(ValueError, match="training snapshot or evaluation settings changed"):
        EvaluateHoldout(prepared, None)


def test_SameSessionCalendarAndMissingActivityHaveExplicitOutcomes(tmp_path):
    """Keep empirical path failures and align an irregular schedule without filling closures."""

    protocol = replace(
        FiveYearDailyProtocol(), training=DateWindow("2026-01-01", "2026-01-08"),
        holdout=DateWindow("2026-01-08", "2026-01-15"), calendar_mode="declared-sessions",
        timeframe_seconds=3600, minimum_training_rows=12, minimum_holdout_rows=12,
        seeds=(0,), minimum_evaluable_seeds=1, block_sizes=(2, 3),
    )

    def History(path, days, price):
        """Write a price-only history with a genuine irregular session calendar."""

        clock = SessionClockSpec(tuple(
            SessionWindow(datetime(2026, 1, day, 9, tzinfo=timezone.utc),
                          datetime(2026, 1, day, 15, tzinfo=timezone.utc))
            for day in days
        ))
        times = ScenarioClock(clock, 12).Range(0, 12)
        lines = ["datetime,open,high,low,close"]
        lines.extend(f"{when.isoformat()},{price},{price + 2},{price - 1},{price + 1}" for when in times)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return ReadPriceHistory(path, clock=clock)

    training = History(tmp_path / "training.csv", (5, 7), 100)
    prepared = PrepareEvaluation(protocol, training)
    holdout = History(tmp_path / "holdout.csv", (9, 12), 120)
    report = EvaluateHoldout(prepared, holdout)
    runs = {run.method: run for run in report.runs}
    volume = next(metric for metric in report.reference if metric.id == "volume_abs_return_correlation")

    assert report.calendar_fingerprint == holdout.calendar_fingerprint
    assert report.holdout_rows == 12 and runs["fitted"].failure is None and runs["flat"].failure is None
    assert "explicit simulated volume" in runs["iid_training"].failure
    assert "source path failed" in runs["shuffle_control"].failure
    assert volume.count == 0 and volume.reason == "volume was not observed"
    assert all(item.decision.status == "not-evaluated" for item in report.ensemble
               if item.metric_id == "volume_abs_return_correlation")

    with_activity = PrepareEvaluation(protocol, training, volume_policy=ConstantVolume(0, "simulated trades"))
    complete = EvaluateHoldout(with_activity, holdout)

    assert all(run.path_fingerprint for run in complete.runs), [run.failure for run in complete.runs]
    assert all(item.decision.status == "not-evaluated" for item in complete.ensemble
               if item.metric_id == "volume_abs_return_correlation")


def test_ShapeScoringUsesDeclaredTurnLabelsAndStaysDescriptive():
    """Keep a deterministic reconstruction and its turn errors out of held-out scores."""

    lengths = (24, 28, 22)
    log_steps = np.repeat([.005, -.004, 0], lengths)
    frame = _Candles(100 * np.exp(np.cumsum(log_steps)))
    fit = DetectPhases(frame, options=ShapeOptions(granularity=.001))
    result = EvaluateShape(fit, FiveYearDailyProtocol(), expected_turns=(24, 52))
    unlabelled = EvaluateShape(fit, FiveYearDailyProtocol())
    metrics = {item.id: item for item in result.measurements}

    assert fit.boundaries == (0, 24, 52, 74)
    assert result.scope == "descriptive_fit_window" and result.turns.absolute_errors == (0, 0)
    assert metrics["shape_log_close_rmse"].value < 1e-14
    assert metrics["shape_missed_turns"].value == metrics["shape_excess_phases"].value == 0
    assert {decision.status for decision in result.decisions} == {"pass"}
    assert unlabelled.turns is None and unlabelled.decisions[1].status == "not-evaluated"
