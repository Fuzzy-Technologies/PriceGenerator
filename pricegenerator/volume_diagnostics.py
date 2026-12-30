"""Describe exceptional volume on completed bars independently of prices."""

from dataclasses import asdict, dataclass
from functools import lru_cache
import math
from typing import TYPE_CHECKING

from pricegenerator.fuzzy_diagnostics import (
    RegimeRuleFiring, RegimeTermGrade, _BackendVersion, _MamdaniProfile, _ProfileCentroid, _ValidateRatio,
)

if TYPE_CHECKING:
    import pandas as pd


PROFILE_ID = "unusual-volume-median-v1"
REFERENCE_WINDOW = 51
CONTEXT_WINDOW = 3
_ORDINARY_RATIO = 1.0
_ELEVATED_RATIO = 3.0
_LABEL_THRESHOLD = 2.0
_INPUT_NAMES = ("volume_ratio", "confirmation_ratio")
_CENTERS = {"ordinary": .25, "spike": .5, "sustained": .75}
_RULES = (
    ("ordinary-bar-ordinary-context", "ordinary", "ordinary", "ordinary"),
    ("ordinary-bar-elevated-context", "ordinary", "elevated", "ordinary"),
    ("elevated-bar-ordinary-context", "elevated", "ordinary", "spike"),
    ("elevated-bar-elevated-context", "elevated", "elevated", "sustained"),
)


@dataclass(frozen=True)
class VolumeDiagnostic:
    """Keep scalar volume evidence, status and the evaluated fuzzy rules."""

    profile_id: str
    fuzzyroutines_version: str
    method: str | None
    volume: float
    reference_volume: float | None
    prior_median_volume: float | None
    volume_ratio: float | None
    relative_deviation: float | None
    prior_activity_ratio: float | None
    confirmation_ratio: float | None
    status: str
    score: float | None
    input_grades: tuple[RegimeTermGrade, ...] = ()
    rules: tuple[RegimeRuleFiring, ...] = ()

    def ToDict(self) -> dict:
        """Return a detached JSON-compatible scalar report."""

        return asdict(self)


@lru_cache(maxsize=1)
def _VolumeModel():
    """Build the public FuzzyRoutines Mamdani model used by the scalar trace."""

    from fuzzyroutines import ContinuousUniverse, LinguisticTerm, ScalarFuzzySet, Trapezoid

    domain = ContinuousUniverse(0, _ELEVATED_RATIO, True, True)
    terms = (
        LinguisticTerm("ordinary", ScalarFuzzySet(domain, Trapezoid(-1, 0, _ORDINARY_RATIO, _ELEVATED_RATIO))),
        LinguisticTerm("elevated", ScalarFuzzySet(domain, Trapezoid(_ORDINARY_RATIO, _ELEVATED_RATIO, 4, 5))),
    )
    return _MamdaniProfile(_INPUT_NAMES, terms, _RULES, "unusual_volume", _CENTERS, (0, 1))


def DiagnoseUnusualVolume(
    volume: float, reference_volume: float | None, prior_median_volume: float | None,
) -> VolumeDiagnostic:
    """Trace one already prepared bar and its two earlier activity medians."""

    volume = _ValidateRatio(volume, "volume")
    if reference_volume is not None:
        reference_volume = _ValidateRatio(reference_volume, "reference_volume")
    if prior_median_volume is not None:
        prior_median_volume = _ValidateRatio(prior_median_volume, "prior_median_volume")

    engine = _BackendVersion()
    if reference_volume is None or prior_median_volume is None:
        return VolumeDiagnostic(PROFILE_ID, engine, None, volume, reference_volume, prior_median_volume,
                                None, None, None, None, "warm-up", None)
    if reference_volume == 0:
        return VolumeDiagnostic(PROFILE_ID, engine, None, volume, reference_volume, prior_median_volume,
                                None, None, None, None, "zero-reference", None)

    ratio = volume / reference_volume
    context = prior_median_volume / reference_volume
    if not (math.isfinite(ratio) and math.isfinite(context)):
        finite_ratio = ratio if math.isfinite(ratio) else None
        return VolumeDiagnostic(PROFILE_ID, engine, None, volume, reference_volume, prior_median_volume,
                                finite_ratio, None if finite_ratio is None else finite_ratio - 1,
                                context if math.isfinite(context) else None, None, "ratio-overflow", None)

    scale = max(volume, reference_volume)
    confirmation = min(context, _ELEVATED_RATIO * (min(prior_median_volume, scale) / scale))
    model, domain = _VolumeModel()
    result = model.Evaluate(dict(zip(_INPUT_NAMES, (min(ratio, _ELEVATED_RATIO), confirmation), strict=True)), domain)
    if result.value is None:
        raise RuntimeError("The diagnostic did not return the requested centroid")

    status = "ordinary" if ratio < _LABEL_THRESHOLD else "sustained" if confirmation >= _LABEL_THRESHOLD else "spike"
    return VolumeDiagnostic(
        PROFILE_ID, engine, result.method, volume, reference_volume, prior_median_volume, ratio, ratio - 1, context,
        confirmation, status, float(result.value),
        tuple(RegimeTermGrade(grade.variable, grade.term, float(grade.coordinate), float(grade.grade)) for grade in result.inputGrades),
        tuple(RegimeRuleFiring(trace.name, rule.consequent, float(trace.antecedentGrade),
                               float(trace.weight), float(trace.firingStrength))
              for rule, trace in zip(model.rules, result.rules, strict=True)),
    )


def _VolumeValues(volume):
    """Prepare aligned volume evidence for validated observations in both adapters."""

    import numpy as np
    import pandas as pd

    volume = np.asarray(volume, dtype=np.float64)
    series = pd.Series(volume)
    reference = series.rolling(REFERENCE_WINDOW).median().shift().to_numpy()
    prior = series.rolling(CONTEXT_WINDOW).median().shift().to_numpy()
    ratio, context, confirmation, score = np.full((4, len(volume)), np.nan)

    with np.errstate(over="ignore"):
        np.divide(volume, reference, out=ratio, where=reference > 0)
        np.divide(prior, reference, out=context, where=reference > 0)

    status = np.full(len(volume), "warm-up", dtype="<U14")
    status[reference == 0] = "zero-reference"
    overflow = np.isinf(ratio) | np.isinf(context)
    status[overflow] = "ratio-overflow"
    ratio[np.isinf(ratio)] = np.nan
    context[np.isinf(context)] = np.nan
    ready = np.isfinite(ratio) & np.isfinite(context)
    scale = np.maximum(volume[ready], reference[ready])
    support = _ELEVATED_RATIO * (np.minimum(prior[ready], scale) / scale)
    confirmation[ready] = np.minimum(context[ready], support)
    elevated = ratio >= _LABEL_THRESHOLD
    status[ready] = "ordinary"
    status[ready & elevated] = "spike"
    status[ready & elevated & (confirmation >= _LABEL_THRESHOLD)] = "sustained"
    memberships = []

    for values in (ratio[ready], confirmation[ready]):
        grade = np.clip((values - _ORDINARY_RATIO) / (_ELEVATED_RATIO - _ORDINARY_RATIO), 0, 1)
        memberships.append({"ordinary": 1 - grade, "elevated": grade})

    score[ready] = _ProfileCentroid(*memberships, _RULES, _CENTERS)
    return {"volume": volume, "reference_volume": reference, "prior_median_volume": prior, "volume_ratio": ratio,
            "relative_deviation": ratio - 1, "prior_activity_ratio": context, "confirmation_ratio": confirmation,
            "status": status, "score": score}


def UnusualVolume(data: "pd.DataFrame") -> "pd.DataFrame":
    """Return original UTC timestamps, observed activity and its causal diagnostics.

    The baseline is the median of the previous 51 recorded volumes and the
    context the median of the previous three. Both exclude the scored bar.
    Session gaps do not insert synthetic bars and prices never enter the score.
    """

    import pandas as pd

    from pricegenerator.market_data import ValidateOHLCV

    canonical = ValidateOHLCV(data)
    engine = _BackendVersion()
    result = pd.DataFrame(_VolumeValues(canonical.volume.to_numpy()), index=pd.DatetimeIndex(canonical.datetime).as_unit("ns"))
    result.attrs.update(profile_id=PROFILE_ID, fuzzyroutines_version=engine)
    return result
