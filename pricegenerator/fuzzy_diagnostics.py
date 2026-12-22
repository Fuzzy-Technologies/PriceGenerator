"""Evaluate experimental relative-market diagnostics with optional scalar inference."""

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


@lru_cache(maxsize=1)
def _StressModel():
    """Build the fixed FuzzyRoutines profile once for scalar inference."""

    from fuzzyroutines import (
        ContinuousUniverse,
        IntegrationDomain,
        LinguisticTerm,
        NegationPolicy,
        ScalarFuzzySet,
        SNormPolicy,
        TNormPolicy,
        Trapezoid,
        Triangle,
    )
    from fuzzyroutines.inference import AllOf, FuzzyVariable, InferencePolicy, MamdaniModel, MamdaniRule, TermCondition

    ratio_domain = ContinuousUniverse(0, _RATIO_MAXIMUM, True, True)
    output_domain = ContinuousUniverse(0, 1, True, True)
    input_terms = (
        LinguisticTerm("ordinary", ScalarFuzzySet(ratio_domain, Trapezoid(-1, 0, _ORDINARY_LIMIT, _RATIO_MAXIMUM))),
        LinguisticTerm("elevated", ScalarFuzzySet(ratio_domain, Trapezoid(_ORDINARY_LIMIT, _RATIO_MAXIMUM, 3, 4))),
    )
    output_terms = tuple(
        LinguisticTerm(name, ScalarFuzzySet(output_domain, Triangle(
            center - _TRIANGLE_HALF_WIDTH, center, center + _TRIANGLE_HALF_WIDTH,
        )))
        for name, center in _STRESS_CENTERS.items()
    )
    inputs = (FuzzyVariable("volatility", input_terms), FuzzyVariable("activity", input_terms))
    rules = tuple(
        MamdaniRule(name, AllOf((TermCondition("volatility", vol), TermCondition("activity", act))), consequent)
        for name, vol, act, consequent in _RULES
    )
    minimum, maximum = TNormPolicy("logic"), SNormPolicy("logic")
    policy = InferencePolicy(minimum, maximum, NegationPolicy("standard"))
    model = MamdaniModel(inputs, FuzzyVariable("stress_index", output_terms), rules, policy, minimum, maximum)

    return model, IntegrationDomain(0, 1)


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

    volatility, activity = memberships
    heights = {name: np.zeros_like(volatility_ratio) for name in _STRESS_CENTERS}

    for _, volatility_term, activity_term, consequent in _RULES:
        strength = np.minimum(volatility[volatility_term], activity[activity_term])
        np.maximum(heights[consequent], strength, out=heights[consequent])

    # Each clipped triangle is symmetric about its peak. Adjacent triangles
    # intersect in a narrower triangle, clipped by the smaller firing strength.
    centers = np.array(tuple(_STRESS_CENTERS.values()))[:, None]
    clips = np.stack(tuple(heights.values()))
    areas = (2 * _TRIANGLE_HALF_WIDTH) * clips * (1 - clips / 2)
    overlap = np.minimum(np.minimum(clips[:-1], clips[1:]), 0.5)
    overlap_areas = _TRIANGLE_HALF_WIDTH * overlap * (1 - overlap)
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
