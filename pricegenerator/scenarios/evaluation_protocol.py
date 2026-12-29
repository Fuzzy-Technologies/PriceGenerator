"""Freeze chronological evaluation rules before any held-out prices are opened."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from hashlib import sha256
import json
import math
from typing import Literal

import pandas as pd

from pricegenerator.scenarios.history import ReferenceDescription, ReferenceHistory


@dataclass(frozen=True, slots=True)
class DateWindow:
    """Identify a half-open range of UTC calendar dates."""

    start: str
    stop: str

    def __post_init__(self) -> None:
        """Require canonical ISO dates and a nonempty window."""

        if not isinstance(self.start, str) or not isinstance(self.stop, str):
            raise ValueError("window dates must be ISO strings")

        parsed = tuple(date.fromisoformat(value) for value in (self.start, self.stop))

        if parsed[0] >= parsed[1] or tuple(value.isoformat() for value in parsed) != (self.start, self.stop):
            raise ValueError("window requires canonical dates with start before stop")


@dataclass(frozen=True, slots=True)
class Baseline:
    """Declare one comparison or negative control and the only inputs it may read."""

    id: str
    input_scope: str
    definition: str


BASELINES = (
    Baseline("flat", "training only", "Use the last training close for every OHLC value. Volume is unavailable."),
    Baseline("iid_training", "training only", "Sample complete training candle innovations with replacement, one per bar."),
    Baseline("contiguous_training", "training only", "Sample complete contiguous training innovation blocks with replacement using each declared block size."),
    Baseline("shuffle_control", "one generated path", "Seeded permutation without replacement of joint candle innovations before rebuilding the path. Use only as a statistical dependence control."),
)


@dataclass(frozen=True, slots=True)
class MetricRule:
    """Fix the metric formula inputs, minimum observations and decision threshold."""

    id: str
    group: Literal["shape", "statistical"]
    unit: str
    minimum_count: int
    tolerance: float
    definition: str
    horizon: int | None = None
    quantile: float | None = None
    lag: int | None = None
    requires_volume: bool = False

    def __post_init__(self) -> None:
        """Reject undefined thresholds and inconsistent metric settings."""

        if (any(not isinstance(value, str) or not value.strip() for value in (self.id, self.unit, self.definition))
                or self.group not in ("shape", "statistical")):
            raise ValueError("a metric requires a name, group, unit and definition")

        if type(self.minimum_count) is not int or self.minimum_count < 1:
            raise ValueError("metric minimum_count must be a positive integer")

        if type(self.tolerance) not in (int, float) or not 0 <= self.tolerance < math.inf:
            raise ValueError("metric tolerance must be finite and nonnegative")

        for value in (self.horizon, self.lag):
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError("metric horizons and lags must be positive integers")

        if type(self.requires_volume) is not bool:
            raise ValueError("requires_volume must be boolean")

        if self.quantile is not None and (type(self.quantile) not in (int, float) or not 0 < self.quantile < 1):
            raise ValueError("metric quantile must lie strictly between zero and one")


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationProtocol:
    """Freeze an independent holdout design and a separate descriptive shape check."""

    training: DateWindow
    holdout: DateWindow
    timeframe_seconds: int
    calendar_mode: Literal["utc-daily", "declared-sessions"]
    minimum_training_rows: int
    minimum_holdout_rows: int
    seeds: tuple[int, ...]
    block_sizes: tuple[int, ...]
    minimum_evaluable_seeds: int
    minimum_pass_fraction: float
    metrics: tuple[MetricRule, ...]
    schema_version: Literal[1] = field(default=1, init=False)
    baselines: tuple[Baseline, ...] = field(default=BASELINES, init=False)
    initialization: Literal["last_training_close"] = field(default="last_training_close", init=False)
    statistical_scope: Literal["independent_holdout"] = field(default="independent_holdout", init=False)
    shape_scope: Literal["descriptive_fit_window"] = field(default="descriptive_fit_window", init=False)
    path_quantiles: tuple[float, ...] = field(default=(.05, .5, .95), init=False)
    quantile_method: Literal["linear"] = field(default="linear", init=False)

    def __post_init__(self) -> None:
        """Fail on overlapping windows, underpowered declarations or mutable plan inputs."""

        if not isinstance(self.training, DateWindow) or not isinstance(self.holdout, DateWindow):
            raise ValueError("training and holdout require explicit date windows")

        if self.training.stop > self.holdout.start:
            raise ValueError("training must stop before any holdout observation")

        if type(self.timeframe_seconds) is not int or self.timeframe_seconds < 1:
            raise ValueError("timeframe_seconds must be a positive integer")

        if self.calendar_mode not in ("utc-daily", "declared-sessions"):
            raise ValueError("calendar_mode must declare UTC daily or scheduled sessions")

        if self.calendar_mode == "utc-daily" and self.timeframe_seconds != 86400:
            raise ValueError("the UTC daily calendar requires 86400-second candles")

        if any(type(floor) is not int or floor < 2 for floor in (self.minimum_training_rows, self.minimum_holdout_rows)):
            raise ValueError("training and holdout floors must be at least two rows")

        if self.calendar_mode == "utc-daily":
            for window, floor in ((self.training, self.minimum_training_rows), (self.holdout, self.minimum_holdout_rows)):
                if floor > (date.fromisoformat(window.stop) - date.fromisoformat(window.start)).days:
                    raise ValueError("a minimum row count exceeds the complete UTC daily window")

        if not isinstance(self.seeds, tuple) or not self.seeds or any(type(seed) is not int or seed < 0 for seed in self.seeds):
            raise ValueError("seeds must be a nonempty tuple of nonnegative integers")

        if len(set(self.seeds)) != len(self.seeds):
            raise ValueError("evaluation seeds must be distinct")

        if not isinstance(self.block_sizes, tuple) or not self.block_sizes or any(
            type(size) is not int or not 1 <= size < self.minimum_training_rows for size in self.block_sizes
        ):
            raise ValueError("block sizes must fit the training innovations after the first candle")

        if len(set(self.block_sizes)) != len(self.block_sizes):
            raise ValueError("block sizes must be distinct")

        if type(self.minimum_evaluable_seeds) is not int or not 1 <= self.minimum_evaluable_seeds <= len(self.seeds):
            raise ValueError("minimum_evaluable_seeds must fit the declared seed set")

        if type(self.minimum_pass_fraction) not in (int, float) or not 0 < self.minimum_pass_fraction <= 1:
            raise ValueError("minimum_pass_fraction must lie in (0, 1]")

        if not isinstance(self.metrics, tuple) or any(not isinstance(metric, MetricRule) for metric in self.metrics):
            raise ValueError("metrics must be a tuple of declared MetricRule values")

        if {metric.group for metric in self.metrics} != {"shape", "statistical"}:
            raise ValueError("both descriptive shape and independent statistical metrics are required")

        if len({metric.id for metric in self.metrics}) != len(self.metrics):
            raise ValueError("metric IDs must be distinct")

    @classmethod
    def FromJSON(cls, source: str) -> "EvaluationProtocol":
        """Read a protocol snapshot without accepting omitted or rewritten frozen rules."""

        def UniqueObject(pairs):
            """Reject duplicate keys at every nesting level."""

            mapping = dict(pairs)

            if len(mapping) != len(pairs):
                raise ValueError("duplicate key in evaluation protocol")

            return mapping

        data = json.loads(source, object_pairs_hook=UniqueObject)

        if not isinstance(data, dict):
            raise ValueError("evaluation protocol must be a JSON object")

        try:
            values = {item.name: data[item.name] for item in fields(cls) if item.init}
            values["training"] = DateWindow(**values["training"])
            values["holdout"] = DateWindow(**values["holdout"])
            values["seeds"] = tuple(values["seeds"])
            values["block_sizes"] = tuple(values["block_sizes"])
            values["metrics"] = tuple(MetricRule(**metric) for metric in values["metrics"])
            protocol = cls(**values)

        except (TypeError, KeyError) as error:
            raise ValueError("invalid or incomplete evaluation protocol structure") from error

        if protocol.ToJSON() != json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False):
            raise ValueError("evaluation protocol contains unknown or altered frozen rules")

        return protocol

    def ToDict(self) -> dict:
        """Return a detached machine-readable protocol and its frozen constants."""

        return asdict(self)

    def ToJSON(self) -> str:
        """Serialize the exact revision of the protocol in canonical JSON."""

        return json.dumps(self.ToDict(), ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def Fingerprint(self) -> str:
        """Identify every preregistered rule by its canonical serialized bytes."""

        return sha256(self.ToJSON().encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class FrozenTraining:
    """Identify the exact training data and the only permitted path origin."""

    protocol_fingerprint: str
    training_source_sha256: str
    training_rows: int
    initial_price: float
    description: ReferenceDescription


@dataclass(frozen=True, slots=True)
class MetricDecision:
    """Carry one declared threshold, scoreable observation count and disposition."""

    status: Literal["pass", "fail", "not-evaluated"]
    count: int
    tolerance: float
    error: float | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class EnsembleDecision:
    """Summarize one statistical metric over every preregistered seed."""

    status: Literal["pass", "fail", "not-evaluated"]
    seed_count: int
    evaluated_count: int
    pass_count: int
    reason: str | None = None


def _CheckWindow(protocol: EvaluationProtocol, history: ReferenceHistory, window: DateWindow, floor: int) -> pd.DataFrame:
    """Verify a supplied window by calendar and count without sampling outside it."""

    if history.clock.timeframe_seconds != protocol.timeframe_seconds:
        raise ValueError("reference cadence does not match the preregistered protocol")

    expected_clock = "regular" if protocol.calendar_mode == "utc-daily" else "session"

    if history.clock.kind != expected_clock:
        raise ValueError("reference clock does not match the preregistered calendar mode")

    frame = history.Frame()
    start, stop = pd.Timestamp(window.start, tz="UTC"), pd.Timestamp(window.stop, tz="UTC")
    first, last = frame["datetime"].iloc[[0, -1]]

    if first < start or last >= stop:
        raise ValueError("reference contains bars outside the preregistered window")

    if len(frame) < floor:
        raise ValueError(f"window requires at least {floor} observed rows")

    if protocol.calendar_mode == "utc-daily" and (first != start or last != stop - pd.Timedelta(days=1)):
        raise ValueError("UTC daily evaluation requires complete midnight-to-midnight windows")

    return frame


def FreezeTraining(protocol: EvaluationProtocol, history: ReferenceHistory) -> FrozenTraining:
    """Use only the last close of the declared training input as the path origin."""

    frame = _CheckWindow(protocol, history, protocol.training, protocol.minimum_training_rows)

    return FrozenTraining(
        protocol.Fingerprint(), history.source_sha256, len(frame), float(frame["close"].iloc[-1]), history.description,
    )


def CheckHoldout(protocol: EvaluationProtocol, frozen: FrozenTraining, history: ReferenceHistory) -> pd.DataFrame:
    """Check comparability and release held-out observations only after training is frozen."""

    if frozen.protocol_fingerprint != protocol.Fingerprint():
        raise ValueError("the evaluation protocol changed after training was frozen")

    reference = history.description
    training = frozen.description

    if (reference.instrument, reference.price_unit, reference.adjustment, reference.timestamp_meaning) != (
        training.instrument, training.price_unit, training.adjustment, training.timestamp_meaning,
    ):
        raise ValueError("training and holdout price conventions must match")

    return _CheckWindow(protocol, history, protocol.holdout, protocol.minimum_holdout_rows)


def DecideMetric(rule: MetricRule, error: float | None, count: int, *, reason: str | None = None) -> MetricDecision:
    """Apply the declared floor and inclusive bound to one nonnegative metric error."""

    if type(count) is not int or count < 0:
        raise ValueError("metric observation count must be a nonnegative integer")

    if count < rule.minimum_count:
        return MetricDecision("not-evaluated", count, rule.tolerance, None, reason or "below the declared sample floor")

    if error is None:
        return MetricDecision("not-evaluated", count, rule.tolerance, None, reason or "metric is undefined")

    if reason is not None or type(error) not in (int, float) or not 0 <= error < math.inf:
        raise ValueError("a metric error must be finite and nonnegative and have no evaluation blocker")

    status = "pass" if error <= rule.tolerance else "fail"

    return MetricDecision(status, count, rule.tolerance, error)


def DecideEnsemble(protocol: EvaluationProtocol, outcomes: Mapping[int, MetricDecision]) -> EnsembleDecision:
    """Use all declared seeds as the denominator, retaining unavailable runs."""

    if set(outcomes) != set(protocol.seeds) or any(type(seed) is not int for seed in outcomes):
        raise ValueError("ensemble decisions must account for every declared seed exactly once")

    counts = tuple(decision.status for decision in outcomes.values())
    evaluated = counts.count("pass") + counts.count("fail")
    passed = counts.count("pass")
    total = len(protocol.seeds)

    if evaluated < protocol.minimum_evaluable_seeds:
        return EnsembleDecision("not-evaluated", total, evaluated, passed, "below the declared evaluable-seed floor")

    status = "pass" if passed / total >= protocol.minimum_pass_fraction else "fail"

    return EnsembleDecision(status, total, evaluated, passed)


def FiveYearDailyProtocol() -> EvaluationProtocol:
    """Preregister an educational daily example without reading a historical holdout."""

    shape = (
        MetricRule("shape_log_close_rmse", "shape", "log price ratio", 60, .10,
                   "Root mean square of paired log-close differences on the descriptive fit window."),
        MetricRule("shape_missed_turns", "shape", "turn count", 2, 1,
                   "Unmatched reference slope-sign changes. Treat absolute slopes through 0.001 log price per bar as sideways and match changes within five bars, earliest first."),
        MetricRule("shape_excess_phases", "shape", "phase count", 1, 2,
                   "Positive part of fitted phase count minus declared reference phase count on the descriptive fit window."),
    )
    moves = tuple(
        MetricRule(f"close_move_{horizon}_p{percentile:02}", "statistical", "log price ratio", 120, tolerance,
                   "Absolute difference of linear quantiles of log(close[t] / close[t-horizon]) within each evaluation path.",
                   horizon=horizon, quantile=percentile / 100)
        for horizon, tolerance in ((1, .01), (5, .03), (20, .06), (60, .10))
        for percentile in (5, 50, 95)
    )
    persistence = tuple(
        MetricRule(f"abs_return_lag_{lag}", "statistical", "Pearson correlation", 100, .20,
                   "Absolute difference in Pearson correlation of abs one-bar log returns with their lagged values on paired evaluation-session ordinals.",
                   lag=lag)
        for lag in (1, 5, 20)
    )
    candles = tuple(
        MetricRule(name, "statistical", "log price ratio", 120, .01, definition)
        for name, definition in (
            ("body_log_std", "Absolute difference in population standard deviation of log(close / open)."),
            ("range_log_mean", "Absolute difference in arithmetic mean of log(high / low)."),
            ("upper_wick_log_mean", "Absolute difference in arithmetic mean of log(high / max(open, close))."),
            ("lower_wick_log_mean", "Absolute difference in arithmetic mean of log(min(open, close) / low)."),
        )
    )
    path = (
        MetricRule("drawdown_depth", "statistical", "loss fraction", 120, .10,
                   "Absolute difference of maximum 1 - close / running peak close, using only evaluation closes."),
        MetricRule("drawdown_duration", "statistical", "session count", 120, 30,
                   "Absolute difference in longest consecutive evaluation bars below their running peak close."),
        MetricRule("volume_abs_return_correlation", "statistical", "Pearson correlation", 120, .20,
                   "Absolute difference in Pearson correlation of volume[t] with abs(log(close[t] / close[t-1])) inside evaluation.",
                   requires_volume=True),
    )

    return EvaluationProtocol(
        training=DateWindow("2020-01-01", "2024-01-01"), holdout=DateWindow("2024-01-01", "2025-01-01"),
        timeframe_seconds=86400, calendar_mode="utc-daily", seeds=(0, 7, 42, 101, 2026, 4099, 65537, 1234567),
        block_sizes=(5, 20, 60), minimum_training_rows=1000, minimum_holdout_rows=240,
        minimum_evaluable_seeds=6, minimum_pass_fraction=.75, metrics=(*shape, *moves, *persistence, *candles, *path),
    )
