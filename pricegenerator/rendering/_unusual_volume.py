"""Prepare the optional chart projection of one aligned unusual-volume reading."""

import math

from pricegenerator.rendering.spec import ChartSpec
from pricegenerator.volume_diagnostics import PROFILE_ID, REFERENCE_WINDOW, _VolumeValues


_FIELDS = ("score", "volume", "reference_volume", "prior_median_volume", "volume_ratio", "relative_deviation",
           "prior_activity_ratio", "confirmation_ratio")
VOLUME_ACTION = ('<button type="button" data-action="unusual-volume" aria-pressed="false" '
                 'aria-controls="chart">Unusual volume</button>')
VOLUME_HINT = (f'<p class="hint">Unusual volume compares each bar with the previous {REFERENCE_WINDOW} recorded volumes. '
               f'Profile {PROFILE_ID}. Hover for the original volume, baseline, deviation and confirmation.</p>')


def VolumeRows(spec: ChartSpec) -> list:
    """Return one row per source candle when at least one score is available."""

    if len(spec.candles) <= REFERENCE_WINDOW:
        return []

    evidence = _VolumeValues([candle.volume for candle in spec.candles])
    if not any(math.isfinite(value) for value in evidence["score"]):
        return []

    numeric = zip(*(evidence[field] for field in _FIELDS), strict=True)
    return [[*[float(value) if math.isfinite(value) else None for value in row], str(status)]
            for row, status in zip(numeric, evidence["status"], strict=True)]
