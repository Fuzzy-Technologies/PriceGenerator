"""Verify the experimental basket contract before artifact replay and evaluation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import numpy as np
import pandas as pd
import pytest

from pricegenerator.market_data import OHLCVError
from pricegenerator.scenarios.basket import (
    BasketEvent, BasketInstrument, BasketSpec, GenerateBasketChunks, RequireTargetCorrelations, StreamSeeds,
    TargetCorrelations, ValidateBasketFrames,
)
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.spec import RegularClockSpec, SessionClockSpec, SessionWindow


def _Spec():
    """Provide two sessions separated by a closure and three signed exposures."""

    start = datetime(2025, 6, 6, 13, tzinfo=timezone.utc)
    resume = start + timedelta(days=3)
    windows = (SessionWindow(start, start + timedelta(minutes=3)),
               SessionWindow(resume, resume + timedelta(minutes=4)))
    clock = ScenarioClock(SessionClockSpec(windows, 60), 7)
    assets = tuple(BasketInstrument(instrument_id=identifier, loading=loading)
                   for identifier, loading in (("zero", 0), ("positive", .8), ("negative", -.6)))

    return BasketSpec(instruments=assets, clock=clock, seed=-13)


def _Frames(spec, size):
    """Assemble a small example from its public streaming entry point."""

    chunks = list(GenerateBasketChunks(spec, chunk_size=size))

    return {identifier: pd.concat([chunk[identifier] for chunk in chunks], ignore_index=True)
            for identifier in chunks[0]}


@pytest.mark.parametrize("clock_kind", ["session", "regular"])
def test_SharedScheduleSerializationAndOrder(clock_kind):
    """Restore both calendar formats and leave RNG identity independent of order."""

    event = BasketEvent(kind="instrument_return", instrument_id="positive", start_bar=3, shift=.021, bars=2)
    spec = replace(_Spec(), events=(event,))

    if clock_kind == "regular":
        spec = replace(spec, clock=ScenarioClock(RegularClockSpec(spec.clock.Instant(0), 900), 7))

    restored = BasketSpec.FromDict(json.loads(json.dumps(spec.ToDict())))
    reversed_spec = replace(restored, instruments=restored.instruments[::-1])
    factor_seed, residual_seeds = StreamSeeds(spec)
    frames = ValidateBasketFrames(spec, _Frames(spec, 1))
    other = _Frames(reversed_spec, 5)

    assert restored == reversed_spec == spec, "The effective basket depends on serialization or input order"
    assert len({factor_seed, *residual_seeds.values()}) == 4, "Factor and residual lanes are not distinct"
    assert StreamSeeds(reversed_spec) == StreamSeeds(spec), "Reordering reseeded a stream"
    assert StreamSeeds(replace(spec, seed=13)) != StreamSeeds(spec), "The root seed did not affect generation"
    assert list(frames) == ["negative", "positive", "zero"], "Output files cannot be mapped in canonical ID order"

    for identifier in frames:
        pd.testing.assert_frame_equal(frames[identifier], other[identifier], check_exact=True)
        assert frames[identifier]["datetime"].tolist() == [spec.clock.Instant(bar) for bar in range(7)]
        np.testing.assert_array_equal(frames[identifier]["open"].iloc[1:], frames[identifier]["close"].iloc[:-1])

    if clock_kind == "session":
        assert frames["zero"]["datetime"].diff().iloc[3] == timedelta(days=3, minutes=-2)


def test_FactorFeasibility():
    """Check signs, zero exposure and rejection of an impossible requested matrix."""

    spec = _Spec()
    targets = {("negative", "positive"): -.48, ("positive", "zero"): 0, ("negative", "zero"): 0}
    assert TargetCorrelations(spec) == targets, "Targets disagree with the signed loading products"
    RequireTargetCorrelations(spec, {pair[::-1]: value for pair, value in targets.items()})

    with pytest.raises(ValueError, match="infeasible"):
        RequireTargetCorrelations(spec, dict.fromkeys(targets, -.4))

    with pytest.raises(ValueError, match="cover every"):
        RequireTargetCorrelations(spec, {("negative", "positive"): -.48})

    with pytest.raises(ValueError, match="duplicate or unknown"):
        RequireTargetCorrelations(spec, {**targets, ("positive", "negative"): -.48})

    with pytest.raises(ValueError, match="duplicate or unknown"):
        RequireTargetCorrelations(spec, {**targets, ("positive", "other"): 0})

    with pytest.raises(ValueError, match="finite"):
        RequireTargetCorrelations(spec, {**targets, ("negative", "positive"): float("nan")})


def test_SharedAndInstrumentEventsUseDeclaredBars():
    """Compare realized perturbations with independently computed event shifts."""

    original = _Spec()
    market = BasketEvent(kind="market_factor", start_bar=2, bars=2, shift=2)
    instrument = BasketEvent(kind="instrument_return", instrument_id="zero", start_bar=5, shift=-.05)
    spec = replace(original, events=(instrument, market))
    base = _Frames(original, 5)
    stress = _Frames(spec, 3)
    no_market_shift = _Frames(replace(original, events=(replace(market, shift=0),)), 4)
    instrument_only = _Frames(replace(original, events=(instrument,)), 2)

    assert spec.events == (market, instrument), "Event ordinals were not canonicalized"
    assert StreamSeeds(spec) == StreamSeeds(original), "Events reseeded a factor or residual stream"

    for asset in spec.instruments:
        identifier = asset.instrument_id
        baseline = np.log(base[identifier]["close"] / base[identifier]["open"])
        treated = np.log(stress[identifier]["close"] / stress[identifier]["open"])
        expected = np.zeros(7)
        expected[2:4] = asset.loading * asset.volatility * 2

        if identifier == "zero":
            expected[5] = -.05

        else:
            pd.testing.assert_frame_equal(instrument_only[identifier], base[identifier], check_exact=True)

        np.testing.assert_allclose(treated - baseline, expected, rtol=0, atol=3e-15)
        pd.testing.assert_frame_equal(base[identifier], no_market_shift[identifier], check_exact=True)

    pd.testing.assert_frame_equal(stress["zero"], instrument_only["zero"], check_exact=True)


@pytest.mark.parametrize("name,value,diagnostic", [
    ("loading", 1.01, "factor loading"), ("loading", -1.01, "factor loading"),
    ("volatility", 0, "strictly positive"), ("loading", float("inf"), "finite"),
    ("initial_price", 0, "strictly positive"), ("volume", -1, "nonnegative"),
    ("instrument_id", "", "stable printable"), ("instrument_id", " A", "stable printable"),
])
def test_InvalidInstrument(name, value, diagnostic):
    """Fail closed for zero variance, undefined exposures and unusable IDs."""

    with pytest.raises(ValueError, match=diagnostic):
        replace(_Spec().instruments[0], **{name: value})


def test_InvalidBasketEventsAndParameters():
    """Reject duplicate IDs and events that target an ambiguous or absent interval."""

    spec = _Spec()
    valid = BasketEvent(kind="market_factor", start_bar=3, bars=3, shift=1)

    with pytest.raises(ValueError, match="IDs must be distinct"):
        replace(spec, instruments=(spec.instruments[0], *spec.instruments[:2]))

    with pytest.raises(ValueError, match="at least three"):
        replace(spec, instruments=spec.instruments[:2])

    with pytest.raises(TypeError, match="share one"):
        replace(spec, clock=spec.clock.clock)

    with pytest.raises(ValueError, match="require exactly one"):
        BasketEvent(kind="market_factor", instrument_id="zero", start_bar=3, shift=1)

    with pytest.raises(ValueError, match="unknown ID"):
        replace(spec, events=(replace(valid, kind="instrument_return", instrument_id="unknown"),))

    with pytest.raises(ValueError, match="overlap"):
        replace(spec, events=(valid, replace(valid, start_bar=4, bars=1)))

    with pytest.raises(ValueError, match="exceeds"):
        replace(spec, events=(replace(valid, bars=50),))

    with pytest.raises(ValueError, match="unsupported"):
        BasketSpec.FromDict({**spec.ToDict(), "version": True})

    with pytest.raises(ValueError, match="chunk_size"):
        next(GenerateBasketChunks(spec, chunk_size=0))


def test_MissingIntervalsAndInvalidPrices():
    """Reject a missing or mislabeled observation and finite-domain failures."""

    spec = _Spec()
    frames = _Frames(spec, 4)
    missing = frames["zero"].drop(3)

    with pytest.raises(ValueError, match="zero does not contain every expected UTC bar"):
        ValidateBasketFrames(spec, {**frames, "zero": missing})

    wrong = frames["zero"].copy()
    wrong.loc[3, "datetime"] = spec.clock.Instant(2) + timedelta(minutes=1)

    with pytest.raises(OHLCVError, match="row 4 expected"):
        ValidateBasketFrames(spec, {**frames, "zero": wrong})

    with pytest.raises(ValueError, match="match all declared"):
        ValidateBasketFrames(spec, {key: value for key, value in frames.items() if key != "zero"})

    bad = BasketEvent(kind="instrument_return", instrument_id="zero", start_bar=4, shift=10000)

    with pytest.raises(ValueError, match="zero price .* bar 4"):
        list(GenerateBasketChunks(replace(spec, events=(bad,)), chunk_size=2))
