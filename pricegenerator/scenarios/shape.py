"""Extract editable, continuous log-price phases from observed candle closes."""

from dataclasses import dataclass
from itertools import pairwise
import math
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.scenarios.spec import PhaseSpec


_MAX_OBSERVATIONS = 1_000_000
_MAX_CANDIDATE_INTERVALS = 2_048


@dataclass(frozen=True, slots=True, kw_only=True)
class ShapeOptions:
    """Set the split penalty, minimum phase length and bounded candidate grid.

    Granularity is a log-price displacement. Each extra split costs
    minimum_bars times granularity squared in squared log-price residuals.
    Sideways is a directional label using the absolute log slope per bar.
    """

    granularity: float = .0035
    minimum_bars: int = 5
    sideways_log_per_bar: float = .0005
    candidate_intervals: int = 512

    def __post_init__(self) -> None:
        """Reject ambiguous numeric settings and unbounded search sizes."""

        for name, value in (("granularity", self.granularity), ("sideways_log_per_bar", self.sideways_log_per_bar)):
            if type(value) not in (int, float) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be a finite log-price value in [0, 1]")

        if type(self.minimum_bars) is not int or not 1 <= self.minimum_bars <= _MAX_OBSERVATIONS:
            raise ValueError(f"minimum_bars must be an integer in [1, {_MAX_OBSERVATIONS}]")

        if type(self.candidate_intervals) is not int or not 2 <= self.candidate_intervals <= _MAX_CANDIDATE_INTERVALS:
            raise ValueError(f"candidate_intervals must be an integer in [2, {_MAX_CANDIDATE_INTERVALS}]")


@dataclass(frozen=True, slots=True)
class DetectedPhase:
    """Describe one half-open phase and its endpoint-anchored shape error."""

    start_bar: int
    end_bar: int
    target_fraction: float
    log_slope_per_bar: float
    direction: Literal["up", "down", "sideways"]
    log_price_rmse: float


@dataclass(frozen=True, slots=True)
class ShapeFit:
    """Keep the descriptive shape and a same-count equal-window baseline."""

    initial_price: float
    boundaries: tuple[int, ...]
    phases: tuple[DetectedPhase, ...]
    options: ShapeOptions
    candidate_stride: int | None
    log_price_rmse: float
    equal_window_boundaries: tuple[int, ...]
    equal_window_log_price_rmse: float

    def ToPhaseSpecs(self) -> tuple[PhaseSpec, ...]:
        """Convert observed relative endpoints into editable deterministic targets."""

        return tuple(PhaseSpec(phase.end_bar - phase.start_bar, target_fraction=phase.target_fraction) for phase in self.phases)


@dataclass(frozen=True, slots=True)
class TurnAgreement:
    """Count unmatched turns and retain each matched boundary error in bars."""

    absolute_errors: tuple[int, ...]
    missed_turns: int
    extra_splits: int


def _PricePath(frame: pd.DataFrame, options: ShapeOptions) -> tuple[np.ndarray, np.ndarray]:
    """Build normalized log coordinates at the first open and successive closes."""

    if not isinstance(options, ShapeOptions):
        raise TypeError("options must be ShapeOptions")

    if (not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique
            or not {"open", "close"}.issubset(frame.columns)):
        raise ValueError("shape fitting requires unique open and close columns")

    if not options.minimum_bars <= len(frame) <= _MAX_OBSERVATIONS:
        raise ValueError(f"shape fitting requires between {options.minimum_bars} and {_MAX_OBSERVATIONS} candles")

    columns = frame[["open", "close"]]

    if any(dtype.kind not in "iuf" for dtype in columns.dtypes):
        raise ValueError("opening and closing prices must be real numeric values")

    prices = columns.to_numpy(dtype=np.float64, na_value=np.nan)

    if not np.isfinite(prices).all() or np.any(prices <= 0):
        raise ValueError("opening and closing prices must be finite and strictly positive")

    path = np.concatenate((prices[:1, 0], prices[:, 1]))
    initial = path[0]
    delta = path - initial
    nearby = np.abs(delta) <= initial / 2
    levels = np.log(path) - np.log(initial)
    levels[nearby] = np.log1p(delta[nearby] / initial)

    return path, levels


def _GridBoundaries(levels: np.ndarray, options: ShapeOptions) -> tuple[tuple[int, ...], int]:
    """Minimize residual energy plus the split penalty over an ordinal grid.

    Prefix moments give each line's residual cost in constant time. There is
    one linear pass over price levels and a quadratic pass only over the capped
    candidate grid. Numerical ties favor fewer phases and the earliest prior
    boundary, in that order.
    """

    length = len(levels) - 1
    stride = (length + options.candidate_intervals - 1) // options.candidate_intervals
    edges = np.append(np.arange(0, length, stride, dtype=np.int64), length)
    ordinals = np.arange(1, length + 1, dtype=np.float64)

    # Removing a common linear trend preserves residuals and reduces cancellation.
    detrended = levels[1:] - levels[-1] * (ordinals / length)
    anchors = np.concatenate(([0.0], detrended[edges[1:] - 1]))
    moments = tuple(
        np.concatenate(([0.0], np.cumsum(np.add.reduceat(values, edges[:-1]))))
        for values in (detrended, detrended * detrended, ordinals * detrended)
    )
    sums, squares, weighted = moments
    size = len(edges)
    costs = np.full(size, math.inf)
    previous = np.full(size, -1, dtype=np.int64)
    phases = np.zeros(size, dtype=np.int64)
    penalty = options.minimum_bars * options.granularity ** 2
    costs[0] = 0

    for end in range(1, size):
        spans = edges[end] - edges[:end]
        eligible = np.flatnonzero((spans >= options.minimum_bars) & np.isfinite(costs[:end]))

        if not len(eligible):
            continue

        width = spans[eligible].astype(np.float64)
        starts = edges[eligible]
        opening = anchors[eligible]
        slope = (anchors[end] - opening) / width
        first = width * (width + 1) / 2
        second = first * (2 * width + 1) / 3

        observed_sum = sums[end] - sums[eligible]
        observed_weighted = weighted[end] - weighted[eligible] - starts * observed_sum
        fitted_squares = width * opening ** 2 + 2 * opening * slope * first + slope ** 2 * second
        residual = squares[end] - squares[eligible] + fitted_squares - 2 * (opening * observed_sum + slope * observed_weighted)
        scores = costs[eligible] + np.maximum(residual, 0) + (eligible != 0) * penalty
        least_cost = float(scores.min())
        ties = np.flatnonzero(np.isclose(scores, least_cost, rtol=1e-12, atol=1e-14))
        tie_counts = phases[eligible[ties]]
        nearest = int(ties[int(np.argmin(tie_counts))])
        selected = int(eligible[nearest])
        costs[end] = scores[nearest]
        phases[end] = phases[selected] + 1
        previous[end] = selected

    cursor = size - 1
    boundaries = [length]

    while cursor:
        cursor = int(previous[cursor])
        boundaries.append(int(edges[cursor]))

    return tuple(reversed(boundaries)), stride


def _Residual(levels: np.ndarray, start: int, stop: int) -> float:
    """Recompute a selected line's squared error directly on its observed bars."""

    count = stop - start
    progress = np.arange(1, count + 1, dtype=np.float64) / count
    fitted = levels[start] + (levels[stop] - levels[start]) * progress
    difference = levels[start + 1:stop + 1] - fitted

    return float(np.dot(difference, difference))


def _BuildFit(path: np.ndarray, levels: np.ndarray, boundaries: tuple[int, ...], options: ShapeOptions,
              stride: int | None) -> ShapeFit:
    """Resolve relative endpoint targets and compare shape on equal-count windows."""

    phases = []
    errors = []

    for start, stop in pairwise(boundaries):
        opening, closing = float(path[start]), float(path[stop])
        target = (closing - opening) / opening

        if not math.isfinite(target) or target <= -1:
            raise ValueError(f"phase [{start}, {stop}) has a price ratio outside the target fraction domain")

        slope = float(levels[stop] - levels[start]) / (stop - start)
        direction = "sideways" if abs(slope) <= options.sideways_log_per_bar else ("up" if slope > 0 else "down")
        error = _Residual(levels, start, stop)
        errors.append(error)
        phases.append(DetectedPhase(start, stop, target, slope, direction, math.sqrt(error / (stop - start))))

    count = len(phases)
    length = len(path) - 1
    equal = tuple(index * length // count for index in range(count + 1))
    equal_error = math.fsum(_Residual(levels, start, stop) for start, stop in pairwise(equal))

    return ShapeFit(
        float(path[0]), boundaries, tuple(phases), options, stride,
        math.sqrt(math.fsum(errors) / length), equal, math.sqrt(equal_error / length),
    )


def DetectPhases(frame: pd.DataFrame, *, options: ShapeOptions = ShapeOptions()) -> ShapeFit:
    """Find penalized phases on the provided training bars, without modifying them."""

    path, levels = _PricePath(frame, options)
    boundaries, stride = _GridBoundaries(levels, options)

    return _BuildFit(path, levels, boundaries, options, stride)


def RefitPhases(frame: pd.DataFrame, boundaries: tuple[int, ...], *, options: ShapeOptions = ShapeOptions()) -> ShapeFit:
    """Recompute targets and diagnostics for user-edited half-open boundaries."""

    path, levels = _PricePath(frame, options)

    if (not isinstance(boundaries, tuple) or len(boundaries) < 2 or any(type(bar) is not int for bar in boundaries)
            or boundaries[0] != 0 or boundaries[-1] != len(frame)
            or any(stop - start < options.minimum_bars for start, stop in pairwise(boundaries))):
        raise ValueError("boundaries must cover all bars in increasing order and respect minimum_bars")

    return _BuildFit(path, levels, boundaries, options, None)


def CompareTurns(estimated: tuple[int, ...], expected: tuple[int, ...], *, tolerance_bars: int = 0) -> TurnAgreement:
    """Pair sorted internal boundaries earliest first within the declared tolerance."""

    if type(tolerance_bars) is not int or tolerance_bars < 0:
        raise ValueError("tolerance_bars must be a nonnegative integer")

    for turns in (estimated, expected):
        if (not isinstance(turns, tuple) or any(type(bar) is not int or bar < 1 for bar in turns)
                or any(right <= left for left, right in pairwise(turns))):
            raise ValueError("turns must be strictly increasing positive integer boundaries")

    fit_index, reference_index = 0, 0
    errors = []

    while fit_index < len(estimated) and reference_index < len(expected):
        delta = estimated[fit_index] - expected[reference_index]

        if abs(delta) <= tolerance_bars:
            errors.append(abs(delta))
            fit_index += 1
            reference_index += 1

        elif delta < 0:
            fit_index += 1

        else:
            reference_index += 1

    return TurnAgreement(tuple(errors), len(expected) - len(errors), len(estimated) - len(errors))
