"""Compare independently generated paths while keeping descriptive shape separate."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from hashlib import sha256
import json
import math
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.analysis import _Correlation, _LongestRun
from pricegenerator.market_data import OHLCV_COLUMNS, ValidateOHLCV
from pricegenerator.monte_carlo import DerivePathSeed
from pricegenerator.scenarios import CompileScenario, ScenarioSpec
from pricegenerator.scenarios.blocks import BindSessionBlocks, GenerateBlockChunks
from pricegenerator.scenarios.evaluation_protocol import (
    CheckHoldout, DecideEnsemble, DecideMetric, EnsembleDecision, EvaluationProtocol,
    FreezeTraining, FrozenTraining, MetricDecision,
)
from pricegenerator.scenarios.fit import FitScenario
from pricegenerator.scenarios.history import ConstantVolume, ReferenceHistory
from pricegenerator.scenarios.profile import _Fingerprint, _LogRatio
from pricegenerator.scenarios.shape import CompareTurns, ShapeFit, TurnAgreement
from pricegenerator.scenarios.clock import CalendarFingerprint, ClockSpec, ScenarioClock
from pricegenerator.streaming import GenerateChunks


_FIT_POLICY = "Conditional baseline that holds the final training phase fixed across evaluation. No forecast claim."
_SHUFFLE_PATH_INDEX = 1


@dataclass(frozen=True, slots=True)
class Measurement:
    """One numerical statistic or an explicit reason it is undefined."""

    id: str
    unit: str
    count: int
    value: float | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MetricComparison:
    """Preserve both measurements and their preregistered decision."""

    reference: Measurement
    candidate: Measurement
    decision: MetricDecision


@dataclass(frozen=True, slots=True)
class SeedResult:
    """Retain the complete outcome of one method and seed."""

    method: str
    seed: int
    path_fingerprint: str | None
    failure: str | None
    metrics: tuple[MetricComparison, ...]


@dataclass(frozen=True, slots=True)
class EnsembleMetric:
    """Aggregate one metric over the declared seeds for a single method."""

    method: str
    metric_id: str
    decision: EnsembleDecision


@dataclass(frozen=True, slots=True)
class PreparedEvaluation:
    """Keep the original training snapshot and the frozen fitted specification."""

    protocol: EvaluationProtocol
    frozen: FrozenTraining
    training: ReferenceHistory = field(repr=False)
    fitted: ScenarioSpec
    fitted_configuration_fingerprint: str
    volume_policy: ConstantVolume | None
    _inputs_fingerprint: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class StatisticalEvaluation:
    """Collect versioned held-out evidence without substituting a selected path."""

    protocol: EvaluationProtocol
    protocol_fingerprint: str
    training_source_sha256: str
    holdout_source_sha256: str
    fitted_configuration_fingerprint: str
    calendar_fingerprint: str
    initial_price: float
    training_rows: int
    holdout_rows: int
    reference: tuple[Measurement, ...]
    runs: tuple[SeedResult, ...]
    ensemble: tuple[EnsembleMetric, ...]
    fit_policy: str = field(default=_FIT_POLICY, init=False)
    schema_version: Literal[1] = field(default=1, init=False)

    def ToDict(self) -> dict:
        """Return detached statistical observations and decisions."""

        return asdict(self)


@dataclass(frozen=True, slots=True)
class ShapeEvaluation:
    """Keep in-sample descriptive errors out of held-out ensemble evidence."""

    measurements: tuple[Measurement, ...]
    decisions: tuple[MetricDecision, ...]
    turns: TurnAgreement | None
    scope: Literal["descriptive_fit_window"] = field(default="descriptive_fit_window", init=False)


def _Candles(frame: pd.DataFrame) -> pd.DataFrame:
    """Validate positive OHLC with optional observed volume."""

    if not isinstance(frame, pd.DataFrame):
        raise TypeError("expected an OHLC or OHLCV DataFrame")

    has_volume = "volume" in frame
    canonical = ValidateOHLCV(frame if has_volume else frame.assign(volume=0.0))

    if canonical.empty or canonical[["open", "high", "low", "close"]].le(0).any().any():
        raise ValueError("metric measurement requires observed candles with positive prices")

    return canonical if has_volume else canonical.drop(columns="volume")


def MeasureStatistics(frame: pd.DataFrame, protocol: EvaluationProtocol) -> tuple[Measurement, ...]:
    """Measure only declared statistical rules on the supplied path's session ordinals."""

    data = _Candles(frame)
    opening, high, low, closing = data[["open", "high", "low", "close"]].to_numpy().T
    body = _LogRatio(closing, opening)
    peaks = np.maximum.accumulate(closing)
    available = len(data)
    activity = _Correlation(data["volume"].to_numpy()[1:], np.abs(_LogRatio(closing[1:], closing[:-1]))) if "volume" in data else None
    candle_values = {
        "body_log_std": float(np.std(body, ddof=0)),
        "range_log_mean": float(np.mean(_LogRatio(high, low))),
        "upper_wick_log_mean": float(np.mean(_LogRatio(high, np.maximum(opening, closing)))),
        "lower_wick_log_mean": float(np.mean(_LogRatio(np.minimum(opening, closing), low))),
        "drawdown_depth": float(np.max(1 - closing / peaks)),
        "drawdown_duration": float(_LongestRun(closing < peaks)),
    }
    moves = {
        horizon: _LogRatio(closing[horizon:], closing[:-horizon])
        for horizon in {rule.horizon for rule in protocol.metrics if rule.group == "statistical" and rule.horizon is not None} | {1}
    }
    absolute = np.abs(moves[1])
    results = []

    for rule in protocol.metrics:
        if rule.group != "statistical":
            continue

        reason = None
        count = available

        if rule.id in candle_values:
            value = candle_values[rule.id]

        elif rule.id.startswith("close_move_") and rule.horizon is not None and rule.quantile is not None:
            returns = moves[rule.horizon]
            count = len(returns)
            value = float(np.quantile(returns, rule.quantile, method=protocol.quantile_method)) if count else None
            reason = None if count else "no within-path moves at this horizon"

        elif rule.id.startswith("abs_return_lag_") and rule.lag is not None:
            first, second = absolute[:-rule.lag], absolute[rule.lag:]
            count = len(first)
            estimate = _Correlation(first, second)
            value, reason = estimate.value, estimate.reason

        elif rule.id == "volume_abs_return_correlation":
            if not rule.requires_volume:
                raise ValueError("the activity rule must require comparable volume")

            count = available - 1 if activity is not None else 0
            value, reason = (activity.value, activity.reason) if activity is not None else (None, "volume was not observed")

        else:
            raise ValueError(f"unimplemented statistical rule: {rule.id}")

        results.append(Measurement(rule.id, rule.unit, count, value, reason))

    return tuple(results)


def CompareStatistics(protocol: EvaluationProtocol, reference: tuple[Measurement, ...],
                      candidate: tuple[Measurement, ...], *, comparable_volume: bool) -> tuple[MetricComparison, ...]:
    """Apply the shared error rule without turning undefined measures into passes."""

    rules = (rule for rule in protocol.metrics if rule.group == "statistical")
    compared = []

    for rule, observed, sampled in zip(rules, reference, candidate, strict=True):
        if rule.id != observed.id or rule.id != sampled.id or observed.unit != sampled.unit or observed.unit != rule.unit:
            raise ValueError("metric identifiers and units must match the preregistered protocol")

        count = min(observed.count, sampled.count)
        reason = None

        if rule.requires_volume and not comparable_volume:
            reason = "observed and generated volume units are unavailable or incomparable"

        elif observed.value is None or sampled.value is None:
            reason = sampled.reason if sampled.value is None else observed.reason

        error = abs(observed.value - sampled.value) if observed.value is not None and sampled.value is not None and reason is None else None
        decision = DecideMetric(rule, error, count, reason=reason)
        compared.append(MetricComparison(observed, sampled, decision))

    return tuple(compared)


def EvaluateShape(fit: ShapeFit, protocol: EvaluationProtocol, *,
                  expected_turns: tuple[int, ...] | None = None) -> ShapeEvaluation:
    """Assess a descriptive fit and optional known turn labels, separately from forecasting baselines."""

    length = fit.boundaries[-1]
    turns = None

    if expected_turns is not None:
        turns = CompareTurns(fit.boundaries[1:-1], expected_turns, tolerance_bars=5)

        if expected_turns and expected_turns[-1] >= length:
            raise ValueError("reference turns must fall inside the descriptive fit window")

    measurements, decisions = [], []

    for rule in protocol.metrics:
        if rule.group != "shape":
            continue

        reason = None

        if rule.id == "shape_log_close_rmse":
            value, count = fit.log_price_rmse, length

        elif rule.id not in {"shape_missed_turns", "shape_excess_phases"}:
            raise ValueError(f"unimplemented shape rule: {rule.id}")

        elif turns is None:
            value, count, reason = None, 0, "reference turns were not supplied"

        elif rule.id == "shape_missed_turns":
            value, count = float(turns.missed_turns), len(expected_turns)

        else:
            count = len(expected_turns) + 1
            value = float(max(0, len(fit.phases) - count))

        measurements.append(Measurement(rule.id, rule.unit, count, value, reason))
        decisions.append(DecideMetric(rule, value, count, reason=reason))

    return ShapeEvaluation(tuple(measurements), tuple(decisions), turns)


def ShufflePath(frame: pd.DataFrame, initial_price: float, *, seed: int,
                timeframe_seconds: int | None = None) -> pd.DataFrame:
    """Permute joint innovations on the original schedule, stratifying when cadence is supplied."""

    source = _Candles(frame)

    if type(initial_price) not in (int, float) or not 0 < initial_price < math.inf:
        raise ValueError("shuffle origin must be a positive finite price")

    prices = source[list(OHLCV_COLUMNS[1:5])].to_numpy()
    predecessor = np.concatenate(([initial_price], prices[:-1, 3]))
    weights = np.column_stack([_LogRatio(prices[:, index], predecessor) for index in range(4)])
    rng = np.random.Generator(np.random.PCG64(DerivePathSeed(seed, _SHUFFLE_PATH_INDEX)))
    if timeframe_seconds is None:
        order = rng.permutation(len(source))

    else:
        if type(timeframe_seconds) is not int or timeframe_seconds < 1:
            raise ValueError("shuffle timeframe must be a positive whole number of seconds")

        cadence = timeframe_seconds * 1_000_000_000
        times = source["datetime"].array.asi8
        closed = np.fromiter(
            (int(later) - int(earlier) != cadence for earlier, later in zip(times[:-1], times[1:])),
            dtype=bool, count=len(source) - 1,
        )
        order = np.arange(len(source))
        transitions = order[1:]

        for matches in (~closed, closed):
            group = transitions[matches]
            order[group] = rng.permutation(group)

    selected = weights[order]
    opening = math.log(initial_price) + np.concatenate(([0.0], np.cumsum(selected[:-1, 3])))

    with np.errstate(over="ignore", under="ignore"):
        rebuilt = np.exp(opening[:, None] + selected)

    path = pd.DataFrame(rebuilt, columns=OHLCV_COLUMNS[1:5])
    path.insert(0, "datetime", source["datetime"])

    if "volume" in source:
        path["volume"] = source["volume"].to_numpy()[order]

    return _Candles(path)


def _ReferenceSnapshot(history: ReferenceHistory) -> ReferenceHistory:
    """Detach observed rows and verify that they match their declared calendar."""

    if not isinstance(history, ReferenceHistory):
        raise TypeError("evaluation requires a validated ReferenceHistory")

    frame = _Candles(history.Frame())
    if (history.calendar_fingerprint != CalendarFingerprint(history.clock)
            or history.volume_available != ("volume" in frame.columns)):
        raise ValueError("reference calendar or observed volume no longer matches its provenance")

    ScenarioClock(history.clock, len(frame)).CheckTimestamps(pd.DatetimeIndex(frame["datetime"]))

    return replace(history, _frame=frame)


def _ConfigurationFingerprint(specification: ScenarioSpec) -> str:
    """Identify the full fitted generation configuration independently of an evaluation path."""

    encoded = json.dumps(specification.ToDict(), ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)

    return sha256(encoded.encode("ascii")).hexdigest()


def _InputsFingerprint(frozen: FrozenTraining, training: ReferenceHistory, fitted_fingerprint: str,
                       volume_policy: ConstantVolume | None) -> str:
    """Bind the actual training values and every control used to generate baselines."""

    inputs = {"frozen": asdict(frozen), "observed_training": _Fingerprint(training.Frame(), training.volume_available),
              "training_calendar": training.calendar_fingerprint, "fitted_configuration": fitted_fingerprint,
              "volume_policy": None if volume_policy is None else asdict(volume_policy)}
    encoded = json.dumps(inputs, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)

    return sha256(b"pricegenerator-prepared-evaluation-v1\n" + encoded.encode("ascii")).hexdigest()


def PrepareEvaluation(protocol: EvaluationProtocol, training: ReferenceHistory, *,
                      volume_policy: ConstantVolume | None = None) -> PreparedEvaluation:
    """Freeze and fit a training snapshot before any evaluation series is supplied."""

    training = _ReferenceSnapshot(training)
    frozen = FreezeTraining(protocol, training)

    if volume_policy is not None:
        if type(volume_policy) is not ConstantVolume:
            raise TypeError("volume_policy requires a constant simulated volume with units")

        if training.volume_available:
            raise ValueError("a simulated volume policy cannot replace observed training volume")

    fitted = FitScenario(training, mode="statistical", seed=0).spec

    if not isinstance(fitted, ScenarioSpec):
        raise TypeError("statistical fitting did not produce a scenario specification")

    fingerprint = _ConfigurationFingerprint(fitted)
    inputs = _InputsFingerprint(frozen, training, fingerprint, volume_policy)

    return PreparedEvaluation(protocol, frozen, training, fitted, fingerprint, volume_policy, inputs)


def _FittedPath(prepared: PreparedEvaluation, seed: int, clock: ClockSpec, length: int) -> pd.DataFrame:
    """Run the last-phase conditional baseline on the frozen evaluation schedule."""

    phase = replace(prepared.fitted.phases[-1], bars=length)
    specification = replace(prepared.fitted, phases=(phase,), seed=seed, initial_price=prepared.frozen.initial_price,
                            clock=clock, horizon=length)

    return pd.concat(GenerateChunks(CompileScenario(specification)), ignore_index=True)


def _Blocks(prepared: PreparedEvaluation, seed: int, clock: ClockSpec, length: int, block_size: int) -> pd.DataFrame:
    """Sample a training-only baseline at one predeclared block length."""

    plan = BindSessionBlocks(prepared.training, seed=seed, clock=clock, horizon=length, block_length=block_size,
                             initial_price=prepared.frozen.initial_price, volume_policy=prepared.volume_policy)

    return pd.concat(GenerateBlockChunks(plan, prepared.training), ignore_index=True)


def _FailedRun(method: str, seed: int, protocol: EvaluationProtocol, reference: tuple[Measurement, ...], reason: str) -> SeedResult:
    """Keep a failed run and its unavailable observations in the declared ensemble."""

    candidate = tuple(Measurement(metric.id, metric.unit, 0, None, reason) for metric in reference)

    return SeedResult(method, seed, None, reason, CompareStatistics(protocol, reference, candidate, comparable_volume=True))


def _Run(method: str, seed: int, protocol: EvaluationProtocol, reference: tuple[Measurement, ...],
         timestamps: pd.Series, comparable_volume: bool, generate: Callable[[], pd.DataFrame]) -> tuple[SeedResult, pd.DataFrame | None]:
    """Run one conditional or control path and check every observed timestamp."""

    try:
        path = generate()

        if not path["datetime"].equals(timestamps):
            raise ValueError("generated timestamps differ from the evaluation session ordinals")

        candidate = MeasureStatistics(path, protocol)
        metrics = CompareStatistics(protocol, reference, candidate, comparable_volume=comparable_volume)
        fingerprint = _Fingerprint(path, "volume" in path)

    except (ValueError, ArithmeticError, RuntimeError) as error:
        return _FailedRun(method, seed, protocol, reference, str(error)), None

    return SeedResult(method, seed, fingerprint, None, metrics), path


def EvaluateHoldout(prepared: PreparedEvaluation, holdout: ReferenceHistory) -> StatisticalEvaluation:
    """Run every declared seed on one schedule using independent training-based inputs."""

    if type(prepared) is not PreparedEvaluation or type(prepared.fitted) is not ScenarioSpec:
        raise TypeError("evaluation requires a frozen training fit from PrepareEvaluation")

    protocol = prepared.protocol
    if protocol.Fingerprint() != prepared.frozen.protocol_fingerprint:
        raise ValueError("the evaluation protocol changed after training was frozen")

    training = _ReferenceSnapshot(prepared.training)
    frozen = FreezeTraining(protocol, training)
    fingerprint = _ConfigurationFingerprint(prepared.fitted)
    if fingerprint != prepared.fitted_configuration_fingerprint:
        raise ValueError("the fitted configuration changed after training was frozen")

    if frozen != prepared.frozen or _InputsFingerprint(frozen, training, fingerprint, prepared.volume_policy) != prepared._inputs_fingerprint:
        raise ValueError("the training snapshot or evaluation settings changed after training was frozen")

    prepared = replace(prepared, training=training)
    holdout = _ReferenceSnapshot(holdout)
    data = CheckHoldout(protocol, prepared.frozen, holdout)
    timestamps = data["datetime"]
    length, clock = len(data), holdout.clock
    initial = prepared.frozen.initial_price
    reference = MeasureStatistics(data, protocol)
    units = prepared.training.description.volume_unit
    compare_volume = units not in (None, "source-volume") and units == holdout.description.volume_unit
    flat = pd.DataFrame(dict(datetime=timestamps, open=initial, high=initial, low=initial, close=initial))
    block_sizes = protocol.block_sizes
    longest_method = f"contiguous_training/{max(block_sizes)}"
    methods = ("fitted", "flat", "iid_training", *(f"contiguous_training/{size}" for size in block_sizes), "shuffle_control")
    by_method = {method: [] for method in methods}

    for seed in protocol.seeds:
        generators = (
            ("fitted", partial(_FittedPath, prepared, seed, clock, length)),
            ("flat", lambda: flat),
            ("iid_training", partial(_Blocks, prepared, seed, clock, length, 1)),
            *((f"contiguous_training/{size}", partial(_Blocks, prepared, seed, clock, length, size)) for size in block_sizes),
        )
        shuffle_source = None

        for method, generator in generators:
            result, path = _Run(method, seed, protocol, reference, timestamps, compare_volume and method != "flat", generator)
            by_method[method].append(result)

            if method == longest_method:
                shuffle_source = path

        if shuffle_source is None:
            result = _FailedRun("shuffle_control", seed, protocol, reference, "longest-block source path failed")

        else:
            result, _ = _Run("shuffle_control", seed, protocol, reference, timestamps, compare_volume,
                             partial(ShufflePath, shuffle_source, initial, seed=seed, timeframe_seconds=protocol.timeframe_seconds))

        by_method["shuffle_control"].append(result)

    ensemble = tuple(
        EnsembleMetric(method, observed.id, DecideEnsemble(protocol, {run.seed: run.metrics[index].decision for run in runs}))
        for method, runs in by_method.items() for index, observed in enumerate(reference)
    )

    return StatisticalEvaluation(
        protocol, prepared.frozen.protocol_fingerprint, prepared.frozen.training_source_sha256, holdout.source_sha256,
        prepared.fitted_configuration_fingerprint, holdout.calendar_fingerprint, initial, prepared.frozen.training_rows,
        length, reference, tuple(run for runs in by_method.values() for run in runs), ensemble,
    )
