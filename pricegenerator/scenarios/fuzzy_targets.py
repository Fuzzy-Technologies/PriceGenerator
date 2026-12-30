"""Score explicit phase windows with the two supported market fuzzy profiles."""

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import math
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.fuzzy_diagnostics import (
    DEFAULT_OBSERVATION_WINDOW, DEFAULT_REFERENCE_WINDOW, PROFILE_ID,
    DirectionalPressure, MarketStress, _BackendVersion, _WindowMeans,
)
from pricegenerator.market_data import ValidateOHLCV
from pricegenerator.scenarios.spec import ScenarioSpec, _Finite, _Integer, _UTCInstant


type Metric = Literal["stress", "pressure"]
type Operation = Literal["mean_band", "prevalence", "duration", "ordered_transition"]
type Role = Literal["calm", "rising_stress", "sell_off", "consolidation", "recovery"]
type Status = Literal["met", "missed", "unassessable"]

_SCORE_BOUNDS = {"stress": (0.0, 1.0), "pressure": (-1.0, 1.0)}
_REACHABLE_BANDS = (("stress", 0.25, 0.75), ("pressure", -0.75, 0.75))
_TEMPORAL_DEPENDENCIES = {"prevalence": "FuzzyRoutines #550", "duration": "FuzzyRoutines #551",
                          "ordered_transition": "FuzzyRoutines #551"}


@dataclass(frozen=True, slots=True)
class PhaseTarget:
    """Define a unitless profile band on a half-open interval within a phase.

    The phase and both offsets are zero-based. The offsets count scheduled
    bars from that phase's start. The minimum eligible count defaults to the
    duration of the entire window. A tolerance expands both band boundaries.
    """

    phase: int
    start_bar: int
    end_bar: int
    metric: Metric
    minimum: float
    maximum: float
    tolerance: float = field(default=0.0, kw_only=True)
    weight: float = field(default=1.0, kw_only=True)
    minimum_eligible: int | None = field(default=None, kw_only=True)
    operation: Operation = field(default="mean_band", kw_only=True)
    role: Role | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        """Check explicit units, finite controls and scheduled bar bounds."""

        _Integer(self.phase, "target phase", 0)
        _Integer(self.start_bar, "target start_bar", 0)
        _Integer(self.end_bar, "target end_bar", self.start_bar + 1)

        if self.metric not in ("stress", "pressure"):
            raise ValueError("target metric must be 'stress' or 'pressure'")

        if self.operation not in ("mean_band", "prevalence", "duration", "ordered_transition"):
            raise ValueError("unsupported target operation")

        if self.role not in (None, "calm", "rising_stress", "sell_off", "consolidation", "recovery"):
            raise ValueError("unsupported target phase role")

        low, high = _SCORE_BOUNDS[self.metric]
        minimum = _Finite(self.minimum, "target minimum")
        maximum = _Finite(self.maximum, "target maximum")
        tolerance = _Finite(self.tolerance, "target tolerance")
        weight = _Finite(self.weight, "target weight")

        if not low <= minimum <= maximum <= high or not 0 <= tolerance <= high - low:
            raise ValueError(f"target band and tolerance must fit the {self.metric} score units [{low:g}, {high:g}]")

        if weight <= 0:
            raise ValueError("target weight must be positive")

        duration = self.end_bar - self.start_bar
        eligible = duration if self.minimum_eligible is None else self.minimum_eligible
        _Integer(eligible, "minimum_eligible", 1, duration)
        object.__setattr__(self, "minimum", minimum)
        object.__setattr__(self, "maximum", maximum)
        object.__setattr__(self, "tolerance", tolerance)
        object.__setattr__(self, "weight", weight)
        object.__setattr__(self, "minimum_eligible", eligible)


@dataclass(frozen=True, slots=True)
class PhaseTargets:
    """Store scorer settings independently of executable scenario inputs."""

    windows: tuple[PhaseTarget, ...]
    observation_window: int = field(default=DEFAULT_OBSERVATION_WINDOW, kw_only=True)
    reference_window: int = field(default=DEFAULT_REFERENCE_WINDOW, kw_only=True)
    kind: Literal["fuzzy_phase_targets"] = field(default="fuzzy_phase_targets", kw_only=True)
    version: Literal[1] = field(default=1, kw_only=True)

    def __post_init__(self) -> None:
        """Reject conflicting or double-counted windows before scoring."""

        if self.kind != "fuzzy_phase_targets" or type(self.version) is not int or self.version != 1:
            raise ValueError("unsupported fuzzy targets kind or version")

        _Integer(self.observation_window, "observation_window", 1)
        _Integer(self.reference_window, "reference_window", 1)

        if not isinstance(self.windows, tuple) or not self.windows or any(type(window) is not PhaseTarget for window in self.windows):
            raise ValueError("fuzzy targets require a nonempty tuple of PhaseTarget values")

        if len(set(self.windows)) != len(self.windows):
            raise ValueError("fuzzy targets cannot repeat a window")

        stops = {}
        roles = {}

        for window in sorted(self.windows, key=lambda value: value.start_bar):
            key = (window.phase, window.metric, window.operation)

            if window.start_bar < stops.get(key, 0):
                raise ValueError("target windows overlap in the same phase, metric and operation")

            if window.role is not None and roles.setdefault(window.phase, window.role) != window.role:
                raise ValueError("target windows assign conflicting roles to the same phase")

            stops[key] = window.end_bar

    def ToDict(self) -> dict:
        """Return a detached standard JSON view of the target declaration."""

        result = asdict(self)
        result["windows"] = list(result["windows"])

        return result

    def ValidateAgainst(self, spec: ScenarioSpec) -> None:
        """Verify target phase and window bounds without generating candle data."""

        for window in self.windows:
            if window.phase >= len(spec.phases) or window.end_bar > spec.phases[window.phase].bars:
                raise ValueError("target window falls outside its declared scenario phase")

    @classmethod
    def FromDict(cls, values: Mapping) -> "PhaseTargets":
        """Load complete JSON target declarations with explicit kind and version."""

        required = {"kind", "version", "windows"}

        if not isinstance(values, Mapping) or not required <= values.keys():
            raise ValueError("fuzzy targets require kind, version and windows")

        fields = dict(values)
        windows = fields.pop("windows")

        if not isinstance(windows, (list, tuple)) or any(not isinstance(window, Mapping) for window in windows):
            raise ValueError("fuzzy target windows must be an array of objects")

        try:
            return cls(tuple(PhaseTarget(**window) for window in windows), **fields)

        except TypeError as error:
            raise ValueError("unsupported or incomplete fuzzy target fields") from error


@dataclass(frozen=True, slots=True)
class WindowScore:
    """Retain the band result and eligible or excluded count for every ordinal."""

    target: PhaseTarget
    start_bar: int
    end_bar: int
    eligible_bars: int
    warmup_bars: int
    zero_baseline_bars: int
    nonfinite_bars: int
    missing_bars: int
    unclosed_bars: int
    coverage: float
    status: Status
    observed: float | None
    residual: float | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class PhaseScore:
    """Report original phase boundaries and per-target results for that phase."""

    phase: int
    start_bar: int
    end_bar: int
    windows: tuple[WindowScore, ...]
    objective: float | None


@dataclass(frozen=True, slots=True)
class ScenarioScore:
    """Record native profiles, window identity and coverage alongside the objective."""

    phases: tuple[PhaseScore, ...]
    objective: float | None
    assessed_windows: int
    total_windows: int
    profile_versions: tuple[str, str]
    reachable_bands: tuple[tuple[str, float, float], ...]
    fuzzyroutines_version: str
    observation_window: int
    reference_window: int
    completed_bars: int
    observed_bars: int
    as_of: str | None
    version: Literal[1] = 1

    def ToDict(self) -> dict:
        """Return a detached report compatible with ordinary JSON serialization."""

        return asdict(self)


def _Objective(windows: tuple[WindowScore, ...]) -> float | None:
    """Average weighted band distance only when every requested window is assessable."""

    if not windows or any(window.residual is None for window in windows):
        return None

    largest_weight = max(window.target.weight for window in windows)
    weights = tuple(window.target.weight / largest_weight for window in windows)

    return math.fsum(abs(window.residual) * weight for window, weight in zip(windows, weights, strict=True)) / math.fsum(weights)


def _ZeroStressBaselines(frame: pd.DataFrame, observation: int, reference: int) -> np.ndarray:
    """Explain zero baselines using the stable profile's exact reference windows."""

    result = np.zeros(len(frame), dtype=bool)
    warmup = observation + reference - 1

    if warmup < len(frame):
        with np.errstate(over="ignore"):
            ranges = np.subtract(frame["high"].to_numpy(), frame["low"].to_numpy(), dtype=np.float64)

        ranges[np.isinf(ranges)] = np.nan
        volume = frame["volume"].to_numpy(dtype=np.float64)
        result[warmup:] = (_WindowMeans(ranges[:-observation], reference) == 0) | (
            _WindowMeans(volume[:-observation], reference) == 0
        )

    return result


def _ScoreWindow(target: PhaseTarget, start: int, scores: np.ndarray, zero_baselines: np.ndarray,
                 completed: int, warmup: int) -> WindowScore:
    """Measure eligible values without treating warm-up or absent bars as successes."""

    end = start + target.end_bar
    start += target.start_bar
    closed_end = min(end, completed)
    observed_end = min(closed_end, len(scores))
    warmup_count = max(0, min(warmup, observed_end) - start)
    unclosed = end - max(start, closed_end)
    missing = max(0, closed_end - max(start, observed_end))
    tail_start = max(start, warmup)
    tail = scores[tail_start:observed_end]
    eligible = tail[np.isfinite(tail)]
    count = len(eligible)
    zero_count = int(np.count_nonzero(zero_baselines[tail_start:observed_end]))
    nonfinite = len(tail) - count - zero_count
    observed = residual = reason = None
    status = "unassessable"

    if target.operation in _TEMPORAL_DEPENDENCIES:
        reason = f"unsupported until {_TEMPORAL_DEPENDENCIES[target.operation]} is available"

    elif unclosed:
        reason = "target window has unclosed bars"

    elif missing:
        reason = "target window has missing scheduled candles"

    elif count < target.minimum_eligible:
        reason = "target window has insufficient eligible readings"

    else:
        observed = float(np.mean(eligible))
        floor = target.minimum - target.tolerance
        ceiling = target.maximum + target.tolerance
        residual = observed - min(max(observed, floor), ceiling)
        status = "met" if residual == 0 else "missed"

    return WindowScore(target, start, end, count, warmup_count, zero_count, nonfinite, missing, unclosed,
                       count / (end - start), status, observed, residual, reason)


def ScoreScenario(spec: ScenarioSpec, data: pd.DataFrame, targets: PhaseTargets, *,
                  as_of: datetime | None = None) -> ScenarioScore:
    """Score a canonical scenario prefix without mutating its data or configuration.

    Candle timestamps are bar starts. With an explicit cutoff, a candle is
    closed when its start plus one timeframe is at or before that cutoff. With
    no cutoff, the caller declares the supplied prefix closed. The supported
    profiles retain earlier closed bars as context across phase boundaries and
    scheduled closures. Only samples inside each target window contribute to
    its mean. A missing interior candle fails scheduled-clock validation.
    """

    from pricegenerator.scenarios.clock import ScenarioClock

    if type(spec) is not ScenarioSpec or type(targets) is not PhaseTargets:
        raise TypeError("ScoreScenario requires a ScenarioSpec and PhaseTargets")

    targets.ValidateAgainst(spec)
    intervals = spec.PhaseIntervals()
    clock = ScenarioClock(spec.clock, spec.horizon)
    canonical = ValidateOHLCV(data)
    clock.CheckTimestamps(pd.DatetimeIndex(canonical["datetime"]))
    cutoff = None if as_of is None else _UTCInstant(as_of, "as_of")
    completed = len(canonical)

    if cutoff is not None:
        duration = timedelta(seconds=spec.clock.timeframe_seconds)
        completed = bisect_right(range(spec.horizon), cutoff, key=lambda index: clock.Instant(index) + duration)

    closed = canonical.iloc[:completed]
    observation, reference = targets.observation_window, targets.reference_window
    backend = _BackendVersion()
    series = {}
    zero_baselines = {}
    metrics = {target.metric for target in targets.windows}

    if "stress" in metrics:
        result = MarketStress(closed, observation_window=observation, reference_window=reference)
        series["stress"] = result["score"].to_numpy()
        zero_baselines["stress"] = _ZeroStressBaselines(closed, observation, reference)

    if "pressure" in metrics:
        result = DirectionalPressure(closed, observation_window=observation)
        series["pressure"] = result["score"].to_numpy()
        zero_baselines["pressure"] = np.zeros(len(closed), dtype=bool)

    warmup = {"stress": observation + reference - 1, "pressure": observation}
    groups = [[] for _ in intervals]

    for target in targets.windows:
        start, _ = intervals[target.phase]
        groups[target.phase].append(_ScoreWindow(target, start, series[target.metric], zero_baselines[target.metric],
                                                 completed, warmup[target.metric]))

    phases = tuple(PhaseScore(index, start, end, tuple(group), _Objective(tuple(group)))
                   for index, ((start, end), group) in enumerate(zip(intervals, groups, strict=True)))
    windows = tuple(window for group in groups for window in group)

    return ScenarioScore(phases, _Objective(windows), sum(window.residual is not None for window in windows), len(windows),
                         (PROFILE_ID, "directional-pressure-v1"), _REACHABLE_BANDS, backend, observation, reference,
                         completed, len(closed), cutoff.isoformat() if cutoff is not None else None)
