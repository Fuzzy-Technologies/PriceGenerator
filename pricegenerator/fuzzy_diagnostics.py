"""Evaluate experimental market diagnostics with optional Mamdani inference."""

from dataclasses import asdict, dataclass
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
import math
from numbers import Real
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd


PROFILE_ID = "relative-market-stress-v1"
FUZZYROUTINES_VERSION = "2.1.0"
DEFAULT_OBSERVATION_WINDOW = 10
DEFAULT_REFERENCE_WINDOW = 50
_RATIO_MAXIMUM = 2.0
_ORDINARY_LIMIT = 1.0
_STRESS_CENTERS = {"calm": 0.25, "watch": 0.5, "stress": 0.75}
_TRIANGLE_HALF_WIDTH = 0.25
_RULES = (
    ("both-ordinary", "ordinary", "ordinary", "calm"),
    ("activity-elevated", "ordinary", "elevated", "watch"),
    ("volatility-elevated", "elevated", "ordinary", "watch"),
    ("both-elevated", "elevated", "elevated", "stress"),
)
_PRESSURE_TERMS = ("bearish", "neutral", "bullish")
_PRESSURE_CENTERS = {"bears": -0.75, "weak-bears": -0.35, "neutral": 0.0, "weak-bulls": 0.35, "bulls": 0.75}
_PRESSURE_RULES = tuple(
    (f"{path}-path-{body}-body", path, body, consequent)
    for path, row in zip(_PRESSURE_TERMS, (
        ("bears", "weak-bears", "neutral"),
        ("weak-bears", "neutral", "weak-bulls"),
        ("neutral", "weak-bulls", "bulls"),
    ), strict=True)
    for body, consequent in zip(_PRESSURE_TERMS, row, strict=True)
)


@dataclass(frozen=True)
class RegimeTermGrade:
    """Record an input term, its evaluated coordinate and its membership degree."""

    variable: str
    term: str
    coordinate: float
    grade: float


@dataclass(frozen=True)
class RegimeRuleFiring:
    """Record one rule and its scalar activation in declaration order."""

    name: str
    consequent: str
    antecedent_grade: float
    weight: float
    firing_strength: float


@dataclass(frozen=True)
class RegimeDiagnostic:
    """Retain a descriptive score, its input evidence and the evaluated rules."""

    profile_id: str
    fuzzyroutines_version: str
    method: str
    volatility_ratio: float
    activity_ratio: float
    score: float
    input_grades: tuple[RegimeTermGrade, ...]
    rules: tuple[RegimeRuleFiring, ...]

    def ToDict(self) -> dict:
        """Return a detached, JSON-compatible view of the diagnostic."""

        return asdict(self)


def _ValidateRatio(value: float, name: str) -> float:
    """Require a finite nonnegative binary64 scalar."""

    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be a finite nonnegative real scalar")

    try:
        ratio = float(value)

    except OverflowError as error:
        raise ValueError(f"{name} must be a finite nonnegative real scalar") from error

    if not math.isfinite(ratio) or ratio < 0:
        raise ValueError(f"{name} must be a finite nonnegative real scalar")

    return ratio


def _BackendVersion() -> str:
    """Require the supported interpreter and the exact tested inference engine."""

    if sys.version_info < (3, 13):
        raise ImportError("Fuzzy diagnostics require Python 3.13 or later")

    try:
        installed = version("fuzzyroutines")

    except PackageNotFoundError as error:
        raise ImportError("Install the pricegenerator[fuzzy] extra to use fuzzy diagnostics") from error

    if installed != FUZZYROUTINES_VERSION:
        raise ImportError(
            f"Fuzzy diagnostics require fuzzyroutines=={FUZZYROUTINES_VERSION}, found {installed}"
        )

    return installed


def _MamdaniProfile(input_names, input_terms, rules, output_name, centers, bounds):
    """Build a scalar max-min oracle with symmetric triangular output terms."""

    from fuzzyroutines import (
        ContinuousUniverse,
        IntegrationDomain,
        LinguisticTerm,
        NegationPolicy,
        ScalarFuzzySet,
        SNormPolicy,
        TNormPolicy,
        Triangle,
    )
    from fuzzyroutines.inference import AllOf, FuzzyVariable, InferencePolicy, MamdaniModel, MamdaniRule, TermCondition

    output_domain = ContinuousUniverse(*bounds, True, True)
    output_terms = tuple(
        LinguisticTerm(name, ScalarFuzzySet(output_domain, Triangle(
            center - _TRIANGLE_HALF_WIDTH, center, center + _TRIANGLE_HALF_WIDTH,
        )))
        for name, center in centers.items()
    )
    inputs = tuple(FuzzyVariable(name, input_terms) for name in input_names)
    first, second = input_names
    clauses = tuple(
        MamdaniRule(name, AllOf((TermCondition(first, a), TermCondition(second, b))), consequent)
        for name, a, b, consequent in rules
    )
    minimum, maximum = TNormPolicy("logic"), SNormPolicy("logic")
    policy = InferencePolicy(minimum, maximum, NegationPolicy("standard"))
    model = MamdaniModel(inputs, FuzzyVariable(output_name, output_terms), clauses, policy, minimum, maximum)

    return model, IntegrationDomain(*bounds)


@lru_cache(maxsize=1)
def _StressModel():
    """Build the fixed FuzzyRoutines stress profile once for scalar inference."""

    from fuzzyroutines import ContinuousUniverse, LinguisticTerm, ScalarFuzzySet, Trapezoid

    ratio_domain = ContinuousUniverse(0, _RATIO_MAXIMUM, True, True)
    terms = (
        LinguisticTerm("ordinary", ScalarFuzzySet(ratio_domain, Trapezoid(-1, 0, _ORDINARY_LIMIT, _RATIO_MAXIMUM))),
        LinguisticTerm("elevated", ScalarFuzzySet(ratio_domain, Trapezoid(_ORDINARY_LIMIT, _RATIO_MAXIMUM, 3, 4))),
    )

    return _MamdaniProfile(("volatility", "activity"), terms, _RULES, "stress_index", _STRESS_CENTERS, (0, 1))


@lru_cache(maxsize=1)
def _PressureModel():
    """Build the approved directional profile with the real optional backend."""

    from fuzzyroutines import ContinuousUniverse, LinguisticTerm, ScalarFuzzySet, Triangle

    domain = ContinuousUniverse(-1, 1, True, True)
    terms = tuple(LinguisticTerm(name, ScalarFuzzySet(domain, Triangle(center - 1, center, center + 1)))
                  for name, center in zip(_PRESSURE_TERMS, (-1, 0, 1), strict=True))

    return _MamdaniProfile(("path_efficiency", "body_balance"), terms, _PRESSURE_RULES, "pressure", _PRESSURE_CENTERS, (-1, 1))


def DiagnoseRegime(volatility_ratio: float, activity_ratio: float) -> RegimeDiagnostic:
    """Describe already-observed conditions with a versioned max-min Mamdani profile.

    Ratios use positive, caller-declared baselines. Coordinates above 2
    saturate at 2 while the diagnostic retains the original observations.
    The centroid is a descriptive index on the unit interval.
    """

    volatility_ratio = _ValidateRatio(volatility_ratio, "volatility_ratio")
    activity_ratio = _ValidateRatio(activity_ratio, "activity_ratio")
    installed = _BackendVersion()
    model, domain = _StressModel()
    result = model.Evaluate(
        {
            "volatility": min(volatility_ratio, _RATIO_MAXIMUM),
            "activity": min(activity_ratio, _RATIO_MAXIMUM),
        },
        domain,
    )

    if result.value is None:
        raise RuntimeError("The diagnostic did not return the requested centroid")

    return RegimeDiagnostic(
        PROFILE_ID, installed, result.method, volatility_ratio, activity_ratio, float(result.value),
        tuple(
            RegimeTermGrade(grade.variable, grade.term, float(grade.coordinate), float(grade.grade))
            for grade in result.inputGrades
        ),
        tuple(
            RegimeRuleFiring(trace.name, rule.consequent, float(trace.antecedentGrade),
                             float(trace.weight), float(trace.firingStrength))
            for rule, trace in zip(model.rules, result.rules, strict=True)
        ),
    )


def _BatchCentroid(volatility_ratio, activity_ratio):
    """Integrate this profile's max-min envelope without scalar quadrature per candle."""

    import numpy as np

    memberships = []

    for ratio in (volatility_ratio, activity_ratio):
        elevated = np.clip((ratio - _ORDINARY_LIMIT) / (_RATIO_MAXIMUM - _ORDINARY_LIMIT), 0, 1)
        memberships.append({"ordinary": 1 - elevated, "elevated": elevated})

    return _ProfileCentroid(*memberships, _RULES, _STRESS_CENTERS)


def _ProfileCentroid(first, second, rules, centers):
    """Integrate the max-min envelope of equal-width triangles with only pairwise overlap."""

    import numpy as np

    sample = next(iter(first.values()))
    heights = {name: np.zeros_like(sample) for name in centers}

    for _, first_term, second_term, consequent in rules:
        strength = np.minimum(first[first_term], second[second_term])
        np.maximum(heights[consequent], strength, out=heights[consequent])

    # Each clipped triangle is symmetric about its peak. Adjacent triangles
    # intersect in a narrower triangle, clipped by the smaller firing strength.
    centers = np.array(tuple(centers.values()))[:, None]
    clips = np.stack(tuple(heights.values()))
    areas = (2 * _TRIANGLE_HALF_WIDTH) * clips * (1 - clips / 2)
    overlap_width = 2 * _TRIANGLE_HALF_WIDTH - np.diff(centers, axis=0)
    overlap_peak = overlap_width / (2 * _TRIANGLE_HALF_WIDTH)
    overlap = np.minimum(np.minimum(clips[:-1], clips[1:]), overlap_peak)
    overlap_areas = overlap_width * overlap * (1 - overlap / (2 * overlap_peak))
    overlap_centers = (centers[:-1] + centers[1:]) / 2
    mass = areas.sum(axis=0) - overlap_areas.sum(axis=0)
    moment = (areas * centers).sum(axis=0) - (overlap_areas * overlap_centers).sum(axis=0)

    return moment / mass


def _WindowMeans(values, window):
    """Average complete nonnegative windows independently of preceding bars."""

    import numpy as np

    windows = np.lib.stride_tricks.sliding_window_view(values, window)

    with np.errstate(over="ignore"):
        means = windows.mean(axis=1)

    # A sum can overflow even if every term and the mean are representable.
    # Normalize only those windows, with bounded temporary storage.
    large = np.flatnonzero(np.isposinf(means))
    batch_size = max(1, 65536 // window)

    for start in range(0, len(large), batch_size):
        indices = large[start:start + batch_size]
        rows = windows[indices]
        scale = rows.max(axis=1)
        means[indices] = (rows / scale[:, None]).mean(axis=1) * scale

    return means


def _StressValues(high, low, volume, observation_window: int, reference_window: int):
    """Apply the profile to ordered, validated candles in either data adapter."""

    import numpy as np

    _BackendVersion()
    _StressModel()
    scores, volatility, activity = np.full((3, len(volume)), np.nan)
    first = observation_window + reference_window - 1

    if first >= len(volume):
        return scores, volatility, activity

    with np.errstate(over="ignore"):
        candle_range = np.subtract(high, low, dtype=np.float64)

    candle_range[np.isinf(candle_range)] = np.nan

    for source, ratios in ((candle_range, volatility), (np.asarray(volume, dtype=np.float64), activity)):
        reference = _WindowMeans(source[:-observation_window], reference_window)
        observation = _WindowMeans(source[reference_window:], observation_window)

        with np.errstate(over="ignore", invalid="ignore"):
            np.divide(observation, reference, out=ratios[first:], where=reference > 0)

        ratios[np.isinf(ratios)] = np.nan

    ready = np.isfinite(volatility) & np.isfinite(activity)
    scores[ready] = _BatchCentroid(volatility[ready], activity[ready])

    return scores, volatility, activity


def MarketStress(
    data: "pd.DataFrame", *, observation_window: int = DEFAULT_OBSERVATION_WINDOW,
    reference_window: int = DEFAULT_REFERENCE_WINDOW,
) -> "pd.DataFrame":
    """Return score and unclipped ratios on the UTC `datetime` index of closed candles.

    Volatility is the mean intrabar high-low range and activity is mean volume.
    The observation window ends at the current candle and the reference window
    immediately precedes it. Windows count observed bars across time gaps.
    Incomplete windows, zero denominators and nonfinite measurements give NaN
    ratios and a NaN score. The optional fuzzy extra is required.
    """

    import pandas as pd

    from pricegenerator.market_data import ValidateOHLCV

    for name, count in (("observation_window", observation_window), ("reference_window", reference_window)):
        if type(count) is not int or count < 1:
            raise ValueError(f"{name} must be a positive integer")

    canonical = ValidateOHLCV(data)
    score, volatility, activity = _StressValues(
        canonical.high.to_numpy(), canonical.low.to_numpy(), canonical.volume.to_numpy(),
        observation_window, reference_window,
    )

    return pd.DataFrame(
        {"score": score, "volatility_ratio": volatility, "activity_ratio": activity},
        index=pd.DatetimeIndex(canonical.datetime),
    )


def _PressureCentroid(path_efficiency, body_balance):
    """Evaluate the shared directional rules and preserve exactly neutral symmetry."""

    import numpy as np

    memberships = [dict(zip(_PRESSURE_TERMS, (
        np.maximum(-coordinate, 0), 1 - np.abs(coordinate), np.maximum(coordinate, 0),
    ), strict=True)) for coordinate in (path_efficiency, body_balance)]
    centroid = _ProfileCentroid(*memberships, _PRESSURE_RULES, _PRESSURE_CENTERS)

    return np.where(path_efficiency == -body_balance, 0.0, centroid)


def _WindowBalance(changes, window):
    """Normalize signed moves by their absolute mass in each complete window."""

    import numpy as np

    changes[np.isinf(changes)] = np.nan
    windows = np.lib.stride_tricks.sliding_window_view(changes, window)
    magnitudes = np.lib.stride_tricks.sliding_window_view(np.abs(changes), window)

    with np.errstate(over="ignore", invalid="ignore"):
        signed = windows.sum(axis=1)
        absolute = magnitudes.sum(axis=1)

    # A finite set of moves may have an overflowing sum and a finite ratio.
    # Positive scaling cancels from the ratio and leaves later windows independent.
    large = np.flatnonzero(np.isposinf(absolute))
    batch_size = max(1, 65536 // window)

    for start in range(0, len(large), batch_size):
        indices = large[start:start + batch_size]
        scale = magnitudes[indices].max(axis=1)

        with np.errstate(under="ignore"):
            stable = windows[indices] / scale[:, None]

        signed[indices] = stable.sum(axis=1)
        absolute[indices] = np.abs(stable).sum(axis=1)

    balance = np.zeros_like(signed)

    with np.errstate(under="ignore"):
        np.divide(signed, absolute, out=balance, where=absolute != 0)

    return np.clip(balance, -1, 1)


def _DirectionalMoves(open_prices, closes):
    """Return the two aligned price changes used by directional pressure."""

    import numpy as np

    closes = np.asarray(closes, dtype=np.float64)
    opens = np.asarray(open_prices, dtype=np.float64)

    with np.errstate(over="ignore", invalid="ignore"):
        return np.diff(closes), closes[1:] - opens[1:]


def _PressureValues(open_prices, closes, observation_window: int = DEFAULT_OBSERVATION_WINDOW):
    """Return aligned score and inputs for already validated, ordered candles."""

    import numpy as np

    if type(observation_window) is not int or observation_window < 1:
        raise ValueError("observation_window must be a positive integer")

    _BackendVersion()
    _PressureModel()
    scores, path, body = np.full((3, len(closes)), np.nan)

    if observation_window >= len(closes):
        return scores, path, body

    close_moves, body_moves = _DirectionalMoves(open_prices, closes)
    path[observation_window:] = _WindowBalance(close_moves, observation_window)
    body[observation_window:] = _WindowBalance(body_moves, observation_window)
    ready = np.isfinite(path) & np.isfinite(body)
    scores[ready] = _PressureCentroid(path[ready], body[ready])

    return scores, path, body


def DirectionalPressure(
    data: "pd.DataFrame", *, observation_window: int = DEFAULT_OBSERVATION_WINDOW,
) -> "pd.DataFrame":
    """Return the signed Bulls/Bears score and its inputs on the UTC candle index.

    The trailing window uses close-to-close moves and candle bodies. Each is
    normalized by the absolute sum of those same moves. Zero absolute mass is
    neutral. Windows count observed candles, including change across timestamp
    gaps. Warm-up and nonfinite moves leave gaps, and a missing input leaves
    the score unavailable. The optional fuzzy extra is required.
    """

    import pandas as pd

    from pricegenerator.market_data import ValidateOHLCV

    canonical = ValidateOHLCV(data)
    score, path, body = _PressureValues(canonical.open.to_numpy(), canonical.close.to_numpy(), observation_window)

    return pd.DataFrame(
        {"score": score, "path_efficiency": path, "body_balance": body},
        index=pd.DatetimeIndex(canonical.datetime).as_unit("ns"),
    )
