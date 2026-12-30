"""Guard the bounded preview measurement against hidden overproduction."""

from pathlib import Path

import pytest

from tools import benchmark_scenarios


@pytest.mark.parametrize("mode", ["legacy", "single", "transitions"])
def test_ScenarioStagesMeasureRealProduction(mode):
    """Match the observed prefix and validate the independently written CSV."""

    record = benchmark_scenarios.Sample(mode, 2_001, 0, Path(__file__).resolve().parents[1])
    assert record["consumed_bars"] == 48
    assert record["phases"] == {"legacy": 0, "single": 1, "transitions": 3}[mode]
    assert record["csv_bytes"] > 2_001 and len(record["csv_sha256"]) == 64
    assert record["peak_rss_bytes"] > 0
    assert min(record[name] for name in ("compile_s", "preview_s", "generation_s", "csv_s")) > 0


def test_PreviewMeterDetectsDiscardedDraws(monkeypatch):
    """A correct-looking 48-candle slice must also use exactly 48 innovations."""

    from pricegenerator.rng import WavesRNG
    from pricegenerator.workbench import session

    real = session.MakePreview

    def Overproducing(plan):
        """Draw one unnecessary candle, then return the unchanged visible data."""

        WavesRNG(plan.seed, plan.instrument_id).DrawBatch(1)

        return real(plan)

    monkeypatch.setattr(session, "MakePreview", Overproducing)

    with pytest.raises(RuntimeError, match="consumed 49"):
        benchmark_scenarios._Consumed(benchmark_scenarios._Plan("single", 1_000_000, 0), "single")
