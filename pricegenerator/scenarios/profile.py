"""Measure candle and session statistics on an isolated chronological training prefix."""

from dataclasses import asdict, dataclass, field
from fractions import Fraction
from hashlib import sha256
from itertools import pairwise
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.analysis import Estimate, _Correlation
from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios.history import ReferenceDescription, ReferenceHistory


_LOG_RETURN_UNIT = "natural log price ratio"
_NANOSECONDS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True, slots=True)
class MomentSummary:
    """Describe finite observations using arithmetic population moments."""

    count: int
    unit: str | None
    mean: float | None
    population_stddev: float | None
    nonzero_count: int
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PairedDependence:
    """Record a dimensionless Pearson correlation and its exact pair count."""

    count: int
    estimate: Estimate
    unit: Literal["dimensionless"] = field(default="dimensionless", init=False)


@dataclass(frozen=True, slots=True)
class TrainingProfile:
    """Keep empirical training evidence separate from simulation configuration."""

    description: ReferenceDescription
    training_count: int
    holdout_count: int
    training_start: str
    training_end: str
    training_fingerprint: str
    timeframe_seconds: int
    clock_kind: Literal["regular", "session"]
    close_log_return: MomentSummary
    body_log_return: MomentSummary
    range_log_ratio: MomentSummary
    upper_wick_log_ratio: MomentSummary
    lower_wick_log_ratio: MomentSummary
    within_window_gap_log_return: MomentSummary
    scheduled_opening_gap_log_return: MomentSummary
    volume: MomentSummary
    consecutive_body_correlation: PairedDependence
    consecutive_volume_correlation: PairedDependence
    volume_abs_body_correlation: PairedDependence
    schema_version: Literal[1] = field(default=1, init=False)

    def ToDict(self) -> dict:
        """Return JSON-compatible observations, estimator counts and source conventions."""

        return asdict(self)


def _Moments(values: np.ndarray, unit: str | None, empty_reason: str) -> MomentSummary:
    """Use scaled binary64 population moments for the complete observed sample."""

    count = len(values)

    if not count:
        return MomentSummary(0, unit, None, None, 0, empty_reason)

    scale = float(np.max(np.abs(values))) or 1.0
    scaled = values / scale

    return MomentSummary(
        count, unit, float(np.mean(scaled)) * scale, float(np.std(scaled, ddof=0)) * scale,
        int(np.count_nonzero(values)),
    )


def _LogRatio(numerator: np.ndarray, denominator: np.ndarray) -> np.ndarray:
    """Preserve small moves without overflowing the ratio at a wide price scale."""

    difference = numerator - denominator
    # Halving an odd subnormal price can round up. Compare the distance without halving.
    distance = np.abs(difference)
    nearby = (distance <= numerator) & (distance <= denominator - distance)

    with np.errstate(over="ignore", under="ignore"):
        ratio = numerator / denominator

    extreme = ~np.isfinite(ratio) | (ratio < np.finfo(float).tiny)
    result = np.empty_like(difference, dtype=float)
    ordinary = ~(nearby | extreme)
    result[ordinary] = np.log(ratio[ordinary])

    if np.any(extreme):
        # The exponent difference is exact even when the price ratio is out of range.
        top, top_power = np.frexp(numerator[extreme])
        bottom, bottom_power = np.frexp(denominator[extreme])
        mantissa, adjustment = np.frexp(top / bottom)
        result[extreme] = np.log(mantissa) + (top_power - bottom_power + adjustment) * np.log(2.0)

    result[nearby] = np.log1p(difference[nearby] / denominator[nearby])

    return result


def _Dependence(first: np.ndarray, second: np.ndarray) -> PairedDependence:
    """Retain the number of pairs even when Pearson correlation is undefined."""

    return PairedDependence(len(first), _Correlation(first, second))


def _Fingerprint(frame: pd.DataFrame, observed_volume: bool) -> str:
    """Fingerprint exactly observed values in the training window."""

    if observed_volume:
        return Fingerprint(frame)

    digest = sha256(b"pricegenerator-ohlc-training-fingerprint-v1\n")
    instants = frame["datetime"].array.asi8.astype("<i8", copy=False)
    prices = frame[["open", "high", "low", "close"]].to_numpy(dtype="<f8")

    # The timestamp and price blocks each have a fixed number of bytes per row.
    digest.update(instants.tobytes())
    digest.update(prices.tobytes(order="C"))

    return digest.hexdigest()


def FitTrainingProfile(history: ReferenceHistory, *, holdout_fraction: float = .25) -> TrainingProfile:
    """Measure only the first floor(n * (1 - holdout_fraction)) observations.

    Candle bodies use open-to-close log ratios. An opening gap compares the
    open with the previous close. Scheduled opening gaps follow a clock
    discontinuity, including intraday closures. Lag-one statistics use
    consecutive scheduled bars without crossing a closure.
    """

    if not isinstance(history, ReferenceHistory):
        raise TypeError("history must be a validated ReferenceHistory")

    if (isinstance(holdout_fraction, bool) or not isinstance(holdout_fraction, (int, float))
            or not 0 < holdout_fraction < 1):
        raise ValueError("holdout_fraction must be strictly between zero and one")

    frame = history.Frame()
    # Interpret the supplied decimal fraction exactly at integer split boundaries.
    training_count = len(frame) * (1 - Fraction(str(holdout_fraction))) // 1
    holdout_count = len(frame) - training_count

    if training_count < 2 or holdout_count < 1:
        raise ValueError("the chronological split requires two training candles and one held-out candle")

    return _FitWindow(history, frame.iloc[:training_count], holdout_count)


def ProfileTrainingWindow(history: ReferenceHistory) -> TrainingProfile:
    """Measure an already separated training input without opening a holdout file."""

    if not isinstance(history, ReferenceHistory):
        raise TypeError("history must be a validated ReferenceHistory")

    frame = history.Frame()

    if len(frame) < 2:
        raise ValueError("the training window requires at least two training candles")

    return _FitWindow(history, frame, 0)


def _FitWindow(history: ReferenceHistory, training: pd.DataFrame, holdout_count: int) -> TrainingProfile:
    """Calculate all observations from the selected rows alone."""

    training_count = len(training)
    instants = training["datetime"]
    opening, high, low, closing = training[["open", "high", "low", "close"]].to_numpy().T

    bar_ns = history.clock.timeframe_seconds * _NANOSECONDS_PER_SECOND
    consecutive = np.fromiter(
        (int(later) - int(earlier) == bar_ns for earlier, later in pairwise(instants.array.asi8)),
        dtype=bool, count=training_count - 1,
    )
    bodies = _LogRatio(closing, opening)
    gaps = _LogRatio(opening[1:], closing[:-1])
    description = history.description
    volume = training["volume"].to_numpy() if history.volume_available else np.empty(0)
    no_volume = PairedDependence(0, Estimate(None, "volume was not observed"))

    if history.volume_available:
        volume_lag = _Dependence(volume[:-1][consecutive], volume[1:][consecutive])
        volume_body = _Dependence(volume, np.abs(bodies))

    else:
        volume_lag, volume_body = no_volume, no_volume

    return TrainingProfile(
        description=description,
        training_count=training_count,
        holdout_count=holdout_count,
        training_start=instants.iloc[0].isoformat(),
        training_end=instants.iloc[-1].isoformat(),
        training_fingerprint=_Fingerprint(training, history.volume_available),
        timeframe_seconds=history.clock.timeframe_seconds,
        clock_kind=history.clock.kind,
        close_log_return=_Moments(_LogRatio(closing[1:], closing[:-1]), _LOG_RETURN_UNIT, "no adjacent observed closes"),
        body_log_return=_Moments(bodies, _LOG_RETURN_UNIT, "no observed candle bodies"),
        range_log_ratio=_Moments(_LogRatio(high, low), _LOG_RETURN_UNIT, "no observed ranges"),
        upper_wick_log_ratio=_Moments(_LogRatio(high, np.maximum(opening, closing)), _LOG_RETURN_UNIT, "no observed upper wicks"),
        lower_wick_log_ratio=_Moments(_LogRatio(np.minimum(opening, closing), low), _LOG_RETURN_UNIT, "no observed lower wicks"),
        within_window_gap_log_return=_Moments(gaps[consecutive], _LOG_RETURN_UNIT, "no consecutive bars without a closure"),
        scheduled_opening_gap_log_return=_Moments(gaps[~consecutive], _LOG_RETURN_UNIT, "no scheduled closure in training"),
        volume=_Moments(volume, description.volume_unit, "volume was not observed"),
        consecutive_body_correlation=_Dependence(bodies[:-1][consecutive], bodies[1:][consecutive]),
        consecutive_volume_correlation=volume_lag,
        volume_abs_body_correlation=volume_body,
    )
