"""Fit supported stochastic wave controls on fixed training phase boundaries."""

from dataclasses import asdict, dataclass, field
from itertools import pairwise
import math
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.scenarios.history import ReferenceHistory
from pricegenerator.scenarios.profile import _Fingerprint, _LogRatio
from pricegenerator.scenarios.spec import DEFAULT_WAVE_PARAMETERS, PhaseSpec, WaveParameters


_LOG_UNIT = "natural log price ratio"
_METRICS = (
    ("body_drift", _LOG_UNIT, "Arithmetic mean of log(close / open)."),
    ("body_volatility", _LOG_UNIT, "Population standard deviation of log(close / open)."),
    ("gap_probability", "events per observed gap", "Ordinary open-to-previous-close absolute log gaps exceeding event_log_floor."),
    ("gap_rms", _LOG_UNIT, "Square root of mean squared ordinary event gaps, around zero."),
    ("scheduled_gap_probability", "events per scheduled gap", "Closure-opening absolute log gaps exceeding event_log_floor."),
    ("scheduled_gap_rms", _LOG_UNIT, "Square root of mean squared closure-opening event gaps, around zero."),
    ("wick_probability", "events per wick side", "Upper and lower wick log lengths exceeding event_log_floor, with two sides per candle."),
    ("wick_rms", _LOG_UNIT, "Square root of mean squared event wick lengths for the common half-normal scale."),
    ("volume_log_base", "natural log recorded volume", "OLS intercept of log volume on the capped absolute body log return in volatility units."),
    ("volume_return_coupling", "log volume per activity unit", "OLS slope of log volume on capped absolute body log return in volatility units."),
    ("volume_persistence", "dimensionless", "Lag-one AR slope on log-volume regression residuals within uninterrupted runs."),
    ("volume_log_sigma", "natural log recorded volume", "Residual innovation RMS divided by sqrt(1 - persistence squared), with persistence in [0, 1)."),
)
_CONTROL_SPECS = (
    ("drift_log_return_per_bar", "body_drift", 0.0, None),
    ("volatility_log_return_per_bar", "body_volatility", DEFAULT_WAVE_PARAMETERS.volatility_log_return_per_bar, 2.0),
    ("gap_probability", "gap_probability", DEFAULT_WAVE_PARAMETERS.gap_probability, 1.0),
    ("gap_log_return_std", "gap_rms", DEFAULT_WAVE_PARAMETERS.gap_log_return_std, 2.0),
    ("wick_probability", "wick_probability", DEFAULT_WAVE_PARAMETERS.wick_probability, 1.0),
    ("wick_log_return_scale", "wick_rms", DEFAULT_WAVE_PARAMETERS.wick_log_return_scale, 2.0),
    ("volume_base", "volume_log_base", DEFAULT_WAVE_PARAMETERS.volume_base, None),
    ("volume_return_coupling", "volume_return_coupling", 0.0, 10.0),
    ("volume_persistence", "volume_persistence", DEFAULT_WAVE_PARAMETERS.volume_persistence, 1.0),
    ("volume_log_sigma", "volume_log_sigma", DEFAULT_WAVE_PARAMETERS.volume_log_sigma, 2.0),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PhaseFitOptions:
    """Declare estimator floors, event threshold and independent resampling controls."""

    minimum_observations: int = 12
    event_log_floor: float = 1e-10
    bootstrap_replicates: int = 96
    bootstrap_block_bars: int = 8
    bootstrap_seed: int = 0

    def __post_init__(self) -> None:
        """Reject ambiguous inputs before allocating a resampling workload."""

        if type(self.minimum_observations) is not int or self.minimum_observations < 2:
            raise ValueError("minimum_observations must be an integer of at least two")

        if type(self.event_log_floor) not in (int, float) or not 0 <= self.event_log_floor < 1:
            raise ValueError("event_log_floor must be a finite log-price displacement in [0, 1)")

        count = self.bootstrap_replicates

        if type(count) is not int or (count != 0 and not 16 <= count <= 256):
            raise ValueError("bootstrap_replicates must be zero or an integer in [16, 256]")

        if type(self.bootstrap_block_bars) is not int or self.bootstrap_block_bars < 2:
            raise ValueError("bootstrap_block_bars must be an integer of at least two")

        if type(self.bootstrap_seed) is not int or self.bootstrap_seed < 0:
            raise ValueError("bootstrap_seed must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class PhaseEstimate:
    """Retain a descriptive estimate, its used samples and conditional interval."""

    name: str
    unit: str
    definition: str
    count: int
    value: float | None
    reason: str | None
    interval_95: tuple[float, float] | None
    interval_replicates: int
    interval_reason: str | None


@dataclass(frozen=True, slots=True)
class ControlDecision:
    """Identify a supported fitted control or its labeled fixed fallback."""

    name: str
    value: float
    source: Literal["fitted", "fixed"]
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PhaseStatistics:
    """Bind immutable estimates and model controls to one half-open phase."""

    start_bar: int
    end_bar: int
    estimates: tuple[PhaseEstimate, ...]
    controls: tuple[ControlDecision, ...]
    specification: PhaseSpec


@dataclass(frozen=True, slots=True)
class PhaseStatisticsFit:
    """Keep empirical evidence separate from the generated scenario configuration."""

    initial_price: float
    training_fingerprint: str
    volume_unit: str | None
    phases: tuple[PhaseStatistics, ...]
    options: PhaseFitOptions
    schema_version: Literal[1] = field(default=1, init=False)
    uncertainty_method: str = field(
        default="95% PCG64 circular moving-block percentile intervals conditional on the supplied phase boundaries",
        init=False,
    )

    def ToPhaseSpecs(self) -> tuple[PhaseSpec, ...]:
        """Return supported stochastic phase specifications in the original order."""

        return tuple(phase.specification for phase in self.phases)

    def ToDict(self) -> dict:
        """Return detached JSON-compatible diagnostics and model-control provenance."""

        return asdict(self)


@dataclass(frozen=True, slots=True)
class _Point:
    """Carry one statistic and its effective observation count."""

    value: float | None
    count: int
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _PhaseData:
    """Hold aligned local candles and their actual predecessor relationships."""

    body: np.ndarray
    ordinary_gap: np.ndarray
    scheduled_gap: np.ndarray
    wicks: np.ndarray
    consecutive: np.ndarray
    log_volume: np.ndarray | None
    volume_reason: str | None


def _EventMoments(values: np.ndarray, threshold: float, missing: str) -> tuple[_Point, _Point]:
    """Estimate event frequency and conditional root mean squared magnitude."""

    observed = values[np.isfinite(values)]

    if not len(observed):
        absent = _Point(None, 0, missing)

        return absent, absent

    events = observed[np.abs(observed) > threshold]
    rate = _Point(len(events) / len(observed), len(observed))
    scale = _Point(float(np.sqrt(np.mean(events ** 2))), len(events)) if len(events) else _Point(None, 0, "no observed events")

    return rate, scale


def _VolumePoints(data: _PhaseData, index: np.ndarray, body_sigma: float) -> tuple[_Point, _Point, _Point, _Point]:
    """Estimate supported activity moments while preserving actual lag pairs."""

    if data.log_volume is None:
        unavailable = _Point(None, 0, data.volume_reason)

        return unavailable, unavailable, unavailable, unavailable

    activity = np.minimum(np.abs(data.body), 10 * body_sigma) / body_sigma if body_sigma else np.zeros_like(data.body)
    current_volume = data.log_volume[index]
    current_activity = activity[index]
    count = len(index)
    mean_volume = float(current_volume[0] if np.ptp(current_volume) == 0 else np.mean(current_volume))
    mean_activity = float(current_activity[0] if np.ptp(current_activity) == 0 else np.mean(current_activity))
    centered = current_activity - mean_activity
    activity_energy = float(np.sum(centered ** 2))

    if activity_energy == 0 and mean_activity:
        unavailable = _Point(None, count, "constant nonzero body activity does not identify separate volume base and coupling")

        return unavailable, unavailable, unavailable, unavailable

    slope = float(np.sum(centered * (current_volume - mean_volume)) / activity_energy) if activity_energy else 0.0
    base = _Point(mean_volume - slope * mean_activity, count)
    coupling = _Point(slope, count) if activity_energy else _Point(None, count, "body activity is zero")
    ordered = index[data.consecutive[index]]
    pair_count = len(ordered)

    if pair_count < 2:
        unavailable = _Point(None, pair_count, "requires at least two genuine within-phase lag pairs")

        return base, coupling, unavailable, unavailable

    residuals = data.log_volume - base.value - slope * activity
    previous, current = residuals[ordered - 1], residuals[ordered]
    previous_energy = float(np.sum(previous ** 2))

    if previous_energy == 0 or np.ptp(data.log_volume) == 0:
        unavailable = _Point(None, pair_count, "constant residual activity does not identify persistence or innovation variance")

        return base, coupling, unavailable, unavailable

    persistence = float(np.sum(previous * current) / previous_energy)

    if not 0 <= persistence < 1:
        return (base, coupling, _Point(persistence, pair_count),
                _Point(None, pair_count, "stationary scale requires persistence in [0, 1)"))

    innovation = current - persistence * previous
    scale = float(np.sqrt(np.mean(innovation ** 2) / (1 - persistence ** 2)))

    return base, coupling, _Point(persistence, pair_count), _Point(scale, pair_count)


def _Points(data: _PhaseData, index: np.ndarray, threshold: float) -> dict[str, _Point]:
    """Calculate all observations under one fixed phase and sampled bar index."""

    body = data.body[index]
    volatility = float(np.std(body, ddof=0))
    ordinary = _EventMoments(data.ordinary_gap[index], threshold, "no ordinary gaps in this phase")
    scheduled = _EventMoments(data.scheduled_gap[index], threshold, "no scheduled closure in this phase")
    wick = _EventMoments(data.wicks[index], threshold, "no observed wick sides")
    volume = _VolumePoints(data, index, volatility)
    values = (_Point(float(np.mean(body)), len(body)), _Point(volatility, len(body)), *ordinary, *scheduled, *wick, *volume)

    return {entry[0]: point for entry, point in zip(_METRICS, values, strict=True)}


def _Uncertainty(data: _PhaseData, start: int, options: PhaseFitOptions,
                 points: dict[str, _Point]) -> tuple[dict[str, list[float]], str | None]:
    """Resample circular blocks of bars, preserving original within-phase lag pairs."""

    eligible = {name: [] for name, point in points.items()
                if point.value is not None and point.count >= options.minimum_observations}
    count = len(data.body)
    width = options.bootstrap_block_bars
    replicates = options.bootstrap_replicates

    if not replicates:
        return eligible, "resampling disabled"

    if not eligible:
        return eligible, "no statistic meets the observation floor"

    if count < 2 * width:
        return eligible, "phase contains fewer than two resampling blocks"

    generator = np.random.Generator(np.random.PCG64(np.random.SeedSequence((options.bootstrap_seed, start))))
    blocks = (count + width - 1) // width
    offsets = np.arange(width)

    for _ in range(replicates):
        origins = generator.integers(0, count, size=blocks)
        index = ((origins[:, None] + offsets) % count).ravel()[:count]
        sample = _Points(data, index, options.event_log_floor)

        for name, values in eligible.items():
            value = sample[name].value

            if value is not None and sample[name].count >= options.minimum_observations and math.isfinite(value):
                values.append(value)

    return eligible, None


def _Intervals(points: dict[str, _Point], samples: dict[str, list[float]], unavailable: str | None,
               options: PhaseFitOptions) -> tuple[PhaseEstimate, ...]:
    """Use linear percentile intervals only when enough resamples are informative."""

    estimates = []

    for name, unit, definition in _METRICS:
        point = points[name]
        values = samples.get(name, [])
        interval = None
        interval_reason = unavailable

        if point.value is None:
            interval_reason = point.reason

        elif point.count < options.minimum_observations:
            interval_reason = "below the declared observation floor"

        elif interval_reason is None:
            if len(values) * 4 < options.bootstrap_replicates * 3:
                interval_reason = "fewer than three quarters of resamples had a defined statistic"

            else:
                low, high = map(float, np.quantile(values, (.025, .975), method="linear"))

                if low == high:
                    interval_reason = "resampled statistic is constant"

                else:
                    interval = (low, high)

        estimates.append(PhaseEstimate(name, unit, definition, point.count, point.value, point.reason,
                                       interval, len(values), interval_reason))

    return tuple(estimates)


def _Controls(points: dict[str, _Point], options: PhaseFitOptions) -> tuple[ControlDecision, ...]:
    """Map only supported parameters and identify every fixed fallback."""

    result = []
    gamma = points["volume_return_coupling"]
    incompatible_coupling = gamma.value is not None and not 0 <= gamma.value <= 10
    body_sigma = points["body_volatility"].value

    for control, statistic, fallback, upper in _CONTROL_SPECS:
        point = points[statistic]
        value, reason = point.value, point.reason

        if value is not None and point.count < options.minimum_observations:
            reason = "below the declared observation floor"

        elif value is not None and (not math.isfinite(value) or (upper is not None and not 0 <= value <= upper)
                                    or (control == "volume_persistence" and value == 1)):
            reason = "estimate outside the identifiable waves_v1 control domain"

        elif value is not None and incompatible_coupling and control.startswith("volume_"):
            reason = "activity regression coupling falls outside the waves_v1 domain"

        elif value is not None and control.startswith("volume_") and body_sigma is not None and body_sigma > 2:
            reason = "body-volatility normalization falls outside the waves_v1 domain"

        if control == "volume_base" and value is not None and reason is None:
            try:
                value = math.exp(value)

            except OverflowError:
                reason = "volume intercept cannot be represented as a positive finite volume"

            if value <= 0:
                reason = "volume intercept cannot be represented as a positive finite volume"

        if control == "volume_log_sigma" and reason and reason.startswith("constant residual activity"):
            fallback = 0.0

        decision = (ControlDecision(control, fallback, "fixed", reason)
                    if reason is not None or value is None else ControlDecision(control, value, "fitted"))
        result.append(decision)

    return tuple(result)


def _Observations(frame: pd.DataFrame, timeframe_seconds: int) -> tuple[np.ndarray, ...]:
    """Extract aligned body, wick and predecessor observations from training only."""

    opening, high, low, closing = frame[["open", "high", "low", "close"]].to_numpy().T
    instants = frame["datetime"].array.asi8
    cadence = timeframe_seconds * 1_000_000_000
    consecutive = np.fromiter(
        (int(right) - int(left) == cadence for left, right in pairwise(instants)), dtype=bool, count=len(frame) - 1,
    )
    consecutive = np.concatenate(([False], consecutive))
    gaps = np.concatenate(([math.nan], _LogRatio(opening[1:], closing[:-1])))
    body = _LogRatio(closing, opening)
    wicks = np.column_stack((_LogRatio(high, np.maximum(opening, closing)),
                             _LogRatio(np.minimum(opening, closing), low)))

    return body, np.where(consecutive, gaps, math.nan), np.where(consecutive, math.nan, gaps), wicks, consecutive


def FitPhaseStatistics(history: ReferenceHistory, boundaries: tuple[int, ...], *,
                       options: PhaseFitOptions = PhaseFitOptions()) -> PhaseStatisticsFit:
    """Measure fixed phase ranges in an explicitly preselected training history."""

    if not isinstance(history, ReferenceHistory) or not isinstance(options, PhaseFitOptions):
        raise TypeError("expected a training ReferenceHistory and PhaseFitOptions")

    frame = history.Frame()

    if (not isinstance(boundaries, tuple) or len(boundaries) < 2 or any(type(bar) is not int for bar in boundaries)
            or boundaries[0] != 0 or boundaries[-1] != len(frame)
            or any(stop <= start for start, stop in pairwise(boundaries))):
        raise ValueError("boundaries must cover the selected training observations in strictly increasing order")

    body, ordinary, scheduled, wicks, consecutive = _Observations(frame, history.clock.timeframe_seconds)
    volume = frame["volume"].to_numpy() if history.volume_available else None
    phases = []

    for start, stop in pairwise(boundaries):
        selection = slice(start, stop)
        paired = consecutive[selection].copy()
        paired[0] = False
        local_volume = None if volume is None else volume[selection]
        reason = "volume was not observed" if local_volume is None else None

        if local_volume is not None and np.any(local_volume == 0):
            local_volume, reason = None, "zero volume is observed but unsupported by the positive activity model"

        data = _PhaseData(body[selection], ordinary[selection], scheduled[selection], wicks[selection], paired,
                          None if local_volume is None else np.log(local_volume), reason)
        points = _Points(data, np.arange(stop - start), options.event_log_floor)
        samples, unavailable = _Uncertainty(data, start, options, points)
        estimates = _Intervals(points, samples, unavailable, options)
        controls = _Controls(points, options)
        values = {control.name: control.value for control in controls}
        drift = values.pop("drift_log_return_per_bar")
        spec = PhaseSpec(stop - start, drift_log_return_per_bar=drift, waves=WaveParameters(**values))
        phases.append(PhaseStatistics(start, stop, estimates, controls, spec))

    return PhaseStatisticsFit(
        float(frame["open"].iloc[0]), _Fingerprint(frame, history.volume_available), history.description.volume_unit,
        tuple(phases), options,
    )
