"""Verify that optional chart output shares the original volume evidence."""

import json
import re

import numpy as np
import pytest

from pricegenerator import Generate, GenerationConfig, ReadCSV, WriteCSV
from pricegenerator import fuzzy_diagnostics
from pricegenerator.rendering.api import PrepareChart
from pricegenerator.rendering.interactive import RenderInteractive
from pricegenerator.volume_diagnostics import UnusualVolume


_FIELDS = ("score", "volume", "reference_volume", "prior_median_volume", "volume_ratio", "relative_deviation",
           "prior_activity_ratio", "confirmation_ratio", "status")
_TAG = 'id="chart-unusual-volume" type="application/json"'


@pytest.mark.parametrize("imported", (False, True))
def test_AlignedChartReadingsMatchPublicEvidence(tmp_path, imported):
    """Keep score, raw volumes, windows, status and gaps aligned with source dates."""

    pytest.importorskip("fuzzyroutines")
    data = Generate(GenerationConfig(seed=42, horizon=90))
    data.loc[70, "volume"] = 4_000_000.125
    if imported:
        source = tmp_path / "source.csv"
        WriteCSV(data, source)
        data = ReadCSV(source)

    html = RenderInteractive(PrepareChart(data), market_stress=True)
    assert 'data-action="unusual-volume" aria-pressed="false"' in html
    assert 'data-action="stress" aria-pressed="true"' in html
    assert 'data-action="pressure" aria-pressed="false"' in html
    payload = json.loads(re.search(f"<script {_TAG}>(.*?)</script>", html).group(1))
    expected = UnusualVolume(data)
    assert len(payload) == len(data)
    for row, (_, original) in zip(payload, expected.iterrows(), strict=True):
        assert row == [None if isinstance(value, float) and np.isnan(value) else value for value in original[list(_FIELDS)]]


def test_UnavailableMeasureAddsNoToolbarMode(monkeypatch):
    """Omit the new mode when disabled, undefined or the extra is absent."""

    data = Generate(GenerationConfig(seed=42, horizon=60))
    ordinary = PrepareChart(data)
    assert _TAG not in RenderInteractive(ordinary)

    def MissingBackend():
        """Raise the same exception as an installation with no optional engine."""

        raise ImportError("Install the pricegenerator[fuzzy] extra")

    with monkeypatch.context() as environment:
        environment.setattr(fuzzy_diagnostics, "_BackendVersion", MissingBackend)
        missing = RenderInteractive(ordinary, market_stress=True)
        assert 'Fuzzy Market Stress unavailable' in missing
        assert _TAG not in missing and 'data-action="unusual-volume"' not in missing

    pytest.importorskip("fuzzyroutines")
    for source in (data.iloc[:51], data.assign(volume=0)):
        html = RenderInteractive(PrepareChart(source), market_stress=True)
        assert _TAG not in html and 'data-action="unusual-volume"' not in html
        assert 'data-action="stress"' in html and 'data-action="pressure"' in html
