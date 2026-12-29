"""Resolve scheduled intervention times without rounding across a market closure."""

from datetime import datetime

import pandas as pd

from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.spec import EventSpec, _ConfigFields, _ConfigInstant, _UTCInstant


def BarAt(clock: ScenarioClock, at: datetime | str) -> int:
    """Find an exact scheduled candle start in logarithmic time.

    A time in a break, between two bars or outside the plan is invalid.
    An explicit UTC offset is required. No event rolls into a later session.
    """

    instant = _UTCInstant(_ConfigInstant(at, "event.at"), "event.at")
    first, end = 0, clock.horizon

    while first < end:
        middle = (first + end) // 2

        if clock.Instant(middle) < instant:
            first = middle + 1

        else:
            end = middle

    if first == clock.horizon or clock.Instant(first) != instant:
        raise ValueError(f"event at {instant.isoformat()} is not a scheduled bar start")

    return first


def ReadEvents(entries: list | tuple, clock: ScenarioClock) -> tuple[EventSpec, ...]:
    """Bind times or ordinals before applying ordinary event conflict checks."""

    events = []

    for number, item in enumerate(entries, start=1):
        values = _ConfigFields(item, f"event {number}", required={"kind", "value"},
                               optional={"start_bar", "at", "bars"})

        if "at" in values:
            if "start_bar" in values:
                raise ValueError(f"event {number} requires exactly one of at and start_bar")

            values["start_bar"] = BarAt(clock, values.pop("at"))

        elif "start_bar" not in values:
            raise ValueError(f"event {number} is missing at or start_bar")

        events.append(EventSpec(**values))

    return tuple(events)


def EventMarkers(candles: pd.DataFrame, events: tuple[EventSpec, ...]) -> pd.DataFrame:
    """Combine concurrent annotations at one UTC instant for an offline chart."""

    labels = {}

    for event in events:
        start, end = event.start_bar, event.EndBar()
        value = f"{event.value:+.2%}" if event.kind == "opening_gap" else f"×{event.value:g}"
        labels.setdefault(start, []).append(f"{event.kind} {value} [{start}, {end})")

        if end < len(candles) and event.kind != "opening_gap":
            labels.setdefault(end, []).append(f"{event.kind} ends")

    return pd.DataFrame([{"datetime": candles.datetime.iat[index], "markersUpper": " · ".join(labels[index])}
                         for index in sorted(labels)])
