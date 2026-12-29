"""Verify scenario units, half-open intervals, defaults and clock validity."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from pricegenerator.scenarios import (
    EventSpec,
    PhaseSpec,
    RegularClockSpec,
    ScenarioSpec,
    SessionClockSpec,
    SessionWindow,
)


@pytest.mark.parametrize("lengths", [(1, 1, 1), (50, 100, 150)])
def test_TargetPhasesUseHalfOpenIntervalsAndExplicitDefaults(lengths):
    """Keep the rise, drop and sideways phases in sequence, even for one bar."""

    phases = tuple(PhaseSpec(bars, target_fraction=target) for bars, target in zip(lengths, (0.08, -0.06, 0)))
    spec = ScenarioSpec(phases, seed=0)
    first, second, third = lengths
    horizon = first + second + third

    assert (spec.kind, spec.version) == ("scenario", 1), "Scenario version tags changed"
    assert spec.seed == 0 and spec.initial_price == 100.0 and spec.events == (), "Default generation inputs changed"
    assert spec.horizon == horizon, "Horizon differs from the sum of phase lengths"
    assert spec.PhaseIntervals() == ((0, first), (first, first + second), (first + second, horizon)), "Phase spans overlap or skip a bar"
    assert spec.phases == phases and spec.phases[-1].target_fraction == 0.0, "An explicit zero target was lost"
    assert spec.clock == RegularClockSpec(datetime(2000, 1, 1, tzinfo=timezone.utc), 3600), "Default UTC clock changed"
    assert spec.clock.kind == "regular", "Regular clock tag changed"

    with pytest.raises(FrozenInstanceError):
        spec.seed = 7

    edited = replace(spec, phases=(PhaseSpec(1, target_fraction=0.0),), horizon=None)
    assert edited.horizon == 1 and spec.horizon == horizon, "An edit changed the original snapshot"


@pytest.mark.parametrize("bars", [0, -1, 1.0, 1.5, True, 2 ** 63])
def test_PhaseLengthRequiresPositiveInteger(bars):
    """Reject non-integral or overflowing lengths without coercion."""

    with pytest.raises(ValueError, match="phase bars"):
        PhaseSpec(bars, target_fraction=0.08)


@pytest.mark.parametrize(("values", "message"), [
    ({}, "exactly one"),
    ({"target_fraction": 0, "drift_log_return_per_bar": 0}, "exactly one"),
    ({"target_fraction": "8%"}, "finite real"),
    ({"target_fraction": True}, "finite real"),
    ({"target_fraction": -1}, "greater than -1"),
    ({"target_fraction": -8}, "greater than -1"),
    ({"target_fraction": 10 ** 400}, "finite real"),
    ({"drift_log_return_per_bar": float("nan")}, "finite real"),
    ({"drift_log_return_per_bar": float("inf")}, "finite real"),
])
def test_PhaseReturnsRequireExplicitUsableUnits(values, message):
    """Require exactly one numeric total fraction or per-bar log drift."""

    with pytest.raises(ValueError, match=message):
        PhaseSpec(1, **values)


@pytest.mark.parametrize(("overrides", "message"), [
    ({"kind": "other"}, "kind or version"),
    ({"version": 2}, "kind or version"),
    ({"version": True}, "kind or version"),
    ({"seed": False}, "seed"),
    ({"initial_price": 0}, "positive"),
    ({"initial_price": float("inf")}, "finite real"),
    ({"phases": ()}, "nonempty tuple"),
    ({"phases": [PhaseSpec(1, target_fraction=0)]}, "nonempty tuple"),
    ({"phases": (1,)}, "nonempty tuple"),
    ({"phases": (PhaseSpec(1, target_fraction=0), PhaseSpec(1, drift_log_return_per_bar=0))}, "mix target and drift"),
    ({"phases": (PhaseSpec(2 ** 63 - 1, target_fraction=0), PhaseSpec(1, target_fraction=0))}, "phase horizon"),
    ({"horizon": True}, "horizon must be an integer"),
    ({"horizon": 2}, "total phase length"),
    ({"clock": {"kind": "regular"}}, "clock must be"),
    ({"events": (1,)}, "tuple of EventSpec"),
    ({"events": (EventSpec("opening_gap", 0, -0.07),)}, "require drift phases"),
])
def test_ScenarioRejectsAmbiguousOrInconsistentInputs(overrides, message):
    """Fail before generation for incompatible tags, horizons and modes."""

    inputs = {"phases": (PhaseSpec(1, target_fraction=0),)} | overrides

    with pytest.raises(ValueError, match=message):
        ScenarioSpec(**inputs)


def test_RegularClockChecksLastBarWithoutAllocatingTheHorizon():
    """Use UTC after offset normalization and check the last actual bar."""

    start = datetime(2262, 1, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    clock = RegularClockSpec(start, timeframe_seconds=3600)
    one_bar = (PhaseSpec(1, target_fraction=0.08),)
    spec = ScenarioSpec(one_bar, clock=clock, horizon=1)

    assert spec.clock.start == datetime(2261, 12, 31, 23, tzinfo=timezone.utc), "UTC conversion changed the instant"
    assert spec.clock.start.tzinfo is timezone.utc, "The stored clock is not canonical UTC"

    with pytest.raises(ValueError, match="timestamps would exceed"):
        ScenarioSpec(one_bar * 2, clock=clock)

    with pytest.raises(ValueError, match="timestamps would exceed"):
        ScenarioSpec((PhaseSpec(2 ** 63 - 1, target_fraction=0.08),))


@pytest.mark.parametrize(("start", "message"), [
    (datetime(2025, 1, 1), "timezone-aware"),
    (pd.NaT, "timezone-aware"),
    (datetime(1677, 12, 31, tzinfo=timezone.utc), "supported UTC range"),
    (datetime(2262, 1, 1, tzinfo=timezone.utc), "supported UTC range"),
    (datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1))), "cannot be normalized"),
    (pd.Timestamp("2025-01-01T00:00:00.000000001Z"), "microsecond precision"),
    (datetime(2025, 3, 9, 2, 30, tzinfo=ZoneInfo("America/New_York")), "nonexistent local"),
    (datetime(2025, 11, 2, 1, 30, tzinfo=ZoneInfo("America/New_York")), "ambiguous local"),
    (datetime(2025, 11, 2, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=1), "ambiguous local"),
])
def test_ClockRejectsAmbiguousOrUnrepresentableStart(start, message):
    """Demand an exact UTC instant without silently rounding or choosing a fold."""

    with pytest.raises(ValueError, match=message):
        RegularClockSpec(start)


@pytest.mark.parametrize("timeframe", [False, 0, -1, 1.5, 9_223_372_037])
def test_ClockRejectsInvalidTimeframes(timeframe):
    """Require a positive interval in whole seconds within the engine domain."""

    with pytest.raises(ValueError, match="timeframe_seconds"):
        RegularClockSpec(timeframe_seconds=timeframe)


def test_SessionClockCountsHalfOpenWindowsAfterUTCNormalization():
    """Accept closed gaps and adjacent windows while bounding the used horizon."""

    local = ZoneInfo("America/New_York")
    morning = SessionWindow(datetime(2025, 3, 7, 10, tzinfo=local), datetime(2025, 3, 7, 12, tzinfo=local))
    noon = SessionWindow(morning.end, morning.end + timedelta(hours=1))
    next_session = SessionWindow(datetime(2025, 3, 10, 10, tzinfo=local), datetime(2025, 3, 10, 11, tzinfo=local))
    clock = SessionClockSpec((morning, noon, next_session))
    spec = ScenarioSpec((PhaseSpec(3, drift_log_return_per_bar=0),), clock=clock)

    assert clock.kind == "session" and clock.BarCapacity() == 4, "Session window ends were counted as bars"
    assert morning.start.hour == 15 and next_session.start.hour == 14, "UTC normalization lost the DST offset change"
    assert spec.horizon == 3, "Scenario should be able to consume a prefix of the schedule"

    with pytest.raises(ValueError, match="bar capacity"):
        ScenarioSpec((PhaseSpec(5, drift_log_return_per_bar=0),), clock=clock)

    with pytest.raises(ValueError, match="increasing and disjoint"):
        SessionClockSpec((noon, morning))

    with pytest.raises(ValueError, match="increasing and disjoint"):
        SessionClockSpec((morning, SessionWindow(morning.start + timedelta(hours=1), noon.end)))

    with pytest.raises(ValueError, match="whole number"):
        SessionClockSpec((morning,), timeframe_seconds=5400)

    with pytest.raises(ValueError, match="ordered endpoints"):
        SessionWindow(morning.end, morning.start)

    with pytest.raises(ValueError, match="nonempty tuple"):
        SessionClockSpec(())


def test_SessionClockUsesNativeDatetimeArithmeticForLongSpans():
    """Normalize nanosecond-backed timestamps before computing session capacity."""

    start = pd.Timestamp("1678-01-01T00:00:00Z").as_unit("ns")
    end = pd.Timestamp("2262-01-01T00:00:00Z").as_unit("ns")
    window = SessionWindow(start, end)
    clock = SessionClockSpec((window,))
    expected_duration = end.to_pydatetime() - start.to_pydatetime()

    assert type(window.start) is datetime and type(window.end) is datetime, "Window kept a bounded pandas duration"
    assert clock.BarCapacity() == expected_duration // timedelta(hours=1), "The full UTC window capacity overflowed"


@pytest.mark.parametrize(("kind", "start", "value", "bars", "message"), [
    ("opening_gap", -1, 0, 1, "start_bar"),
    ("opening_gap", 0, 0, 0, "event bars"),
    ("opening_gap", 2 ** 63 - 1, 0, 1, "end bar"),
    ("opening_gap", 0, 0, 2, "affect one bar"),
    ("opening_gap", 0, -1, 1, "greater than -1"),
    ("opening_gap", 0, "7%", 1, "finite real"),
    ("volatility_multiplier", 0, -1, 1, "nonnegative"),
    ("volume_multiplier", 0, 0, 1, "positive"),
    ("unknown", 0, 1, 1, "unsupported event kind"),
])
def test_EventRejectsInvalidUnitsAndBounds(kind, start, value, bars, message):
    """Reject invalid event kinds, units and half-open intervals."""

    with pytest.raises(ValueError, match=message):
        EventSpec(kind, start, value, bars=bars)


def test_ScenarioChecksEventConflictsAcrossTheFullHorizon():
    """Permit adjacent intervals and distinct controls at the same bar."""

    phases = (PhaseSpec(8, drift_log_return_per_bar=0),)
    gap = EventSpec("opening_gap", 4, -0.07)
    volatility = EventSpec("volatility_multiplier", 4, 3, bars=2)
    adjacent = EventSpec("volatility_multiplier", 6, 1, bars=2)
    volume = EventSpec("volume_multiplier", 4, 2)
    events = (adjacent, gap, volatility, volume)
    spec = ScenarioSpec(phases, events=events)

    assert spec.events == events, "Event validation changed the source order"
    assert (gap.start_bar, gap.EndBar()) == (4, 5), "Opening gap applies outside its single bar"
    assert adjacent.EndBar() == spec.horizon, "Last event end can equal the horizon"

    with pytest.raises(ValueError, match="overlapping volatility_multiplier"):
        ScenarioSpec(phases, events=(EventSpec("volatility_multiplier", 5, 2, bars=2), volatility))

    with pytest.raises(ValueError, match="overlapping opening_gap"):
        ScenarioSpec(phases, events=(gap, EventSpec("opening_gap", 4, 0)))

    with pytest.raises(ValueError, match="exceeds the scenario horizon"):
        ScenarioSpec(phases, events=(EventSpec("volume_multiplier", 7, 2, bars=2),))
