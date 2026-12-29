"""Resolve a trading calendar once and compute only requested UTC bars."""

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from itertools import accumulate
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd

from pricegenerator.market_data import OHLCVError, TimestampRange, ValidateOHLCV
from pricegenerator.scenarios.spec import (
    RegularClockSpec, SessionClockSpec, SessionWindow, _Integer, _UTC_STOP,
)


type TradingHours = tuple[tuple[time, time], ...]
type ClockSpec = RegularClockSpec | SessionClockSpec


def SessionSchedule(
    start: date, stop: date, *, zone: str, timeframe_seconds: int,
    weekdays: Mapping[int, TradingHours], exceptions: Mapping[date, TradingHours] | None = None,
) -> SessionClockSpec:
    """Resolve local hours on [start, stop) into explicit, reproducible UTC windows.

    Monday is 0. An exception replaces the entire trading day, including
    breaks. An empty tuple closes the day. Specify overnight sessions with
    explicit SessionWindow objects. No implicit exchange calendar is assumed.
    """

    if type(start) is not date or type(stop) is not date or start.year < 1678 or not start < stop <= _UTC_STOP.date():
        raise ValueError("schedule requires a supported half-open date range")

    try:
        local = ZoneInfo(zone)

    except (ZoneInfoNotFoundError, TypeError, ValueError) as error:
        raise ValueError("a known IANA time zone is required") from error

    replacements = {} if exceptions is None else exceptions

    if not isinstance(weekdays, Mapping) or any(type(day) is not int or not 0 <= day <= 6 for day in weekdays):
        raise ValueError("weekdays must map integers 0 through 6 to trading hours")

    if not isinstance(replacements, Mapping) or any(
        type(day) is not date or not start <= day < stop for day in replacements
    ):
        raise ValueError("exception dates must lie within the requested schedule")

    for hours in (*weekdays.values(), *replacements.values()):
        if not isinstance(hours, tuple) or any(
            not isinstance(pair, tuple) or len(pair) != 2
            or any(type(t) is not time or t.tzinfo is not None for t in pair)
            or pair[0] >= pair[1] for pair in hours
        ):
            raise ValueError("trading hours must be pairs of increasing local times")

    windows = []
    day = start

    while day < stop:
        for opening, closing in replacements.get(day, weekdays.get(day.weekday(), ())):
            windows.append(SessionWindow(datetime.combine(day, opening, local), datetime.combine(day, closing, local)))

        day += timedelta(days=1)

    return SessionClockSpec(tuple(windows), timeframe_seconds)


def CalendarFingerprint(clock: ClockSpec) -> str:
    """Identify the resolved UTC calendar independently of a run or source path."""

    if isinstance(clock, RegularClockSpec):
        schedule = clock.start.isoformat()

    elif isinstance(clock, SessionClockSpec):
        schedule = [(window.start.isoformat(), window.end.isoformat()) for window in clock.windows]

    else:
        raise TypeError("expected a regular or session clock specification")

    payload = json.dumps([1, clock.kind, clock.timeframe_seconds, schedule], separators=(",", ":"))

    return sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class ScenarioClock:
    """Map zero-based bar ordinals to actual trading instants without filling closures."""

    clock: ClockSpec
    horizon: int
    _ends: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Index cumulative window lengths, never the individual bars."""

        _Integer(self.horizon, "horizon", 1)

        if isinstance(self.clock, RegularClockSpec):
            duration = timedelta(seconds=self.clock.timeframe_seconds)
            capacity = (_UTC_STOP - self.clock.start - timedelta(microseconds=1)) // duration + 1
            ends = (capacity,)

        elif isinstance(self.clock, SessionClockSpec):
            duration = timedelta(seconds=self.clock.timeframe_seconds)
            ends = tuple(accumulate((window.end - window.start) // duration for window in self.clock.windows))

        else:
            raise TypeError("expected a regular or session clock specification")

        if self.horizon > ends[-1]:
            raise ValueError("horizon exceeds calendar capacity")

        object.__setattr__(self, "_ends", ends)

    def Instant(self, bar: int) -> datetime:
        """Find a bar in logarithmic time even when it follows a long closure."""

        _Integer(bar, "bar", 0, self.horizon - 1)
        position = bisect_right(self._ends, bar)
        start = self.clock.start if isinstance(self.clock, RegularClockSpec) else self.clock.windows[position].start
        ordinal = bar - (self._ends[position - 1] if position else 0)

        return start + timedelta(seconds=ordinal * self.clock.timeframe_seconds)

    def Range(self, start: int, stop: int) -> pd.DatetimeIndex:
        """Compute only the UTC nanosecond timestamps in [start, stop)."""

        _Integer(start, "start", 0, self.horizon)
        _Integer(stop, "stop", start, self.horizon)

        if start == stop:
            return pd.DatetimeIndex([], dtype="datetime64[ns, UTC]")

        blocks = []
        position = bisect_right(self._ends, start)

        while start < stop:
            end = min(stop, self._ends[position])
            blocks.append(TimestampRange(self.Instant(start), end - start, self.clock.timeframe_seconds))
            start = end
            position += 1

        return blocks[0].append(blocks[1:]) if len(blocks) > 1 else blocks[0]

    def CheckTimestamps(self, timestamps: pd.DatetimeIndex, *, start_bar: int = 0) -> None:
        """Match every observed instant to its absolute ordinal, including row one."""

        if not isinstance(timestamps, pd.DatetimeIndex) or timestamps.tz is None:
            raise OHLCVError("observations require a timezone-aware DatetimeIndex")

        _Integer(start_bar, "start_bar", 0, self.horizon)
        end = start_bar + len(timestamps)

        if end > self.horizon:
            raise OHLCVError(f"unexpected observation at row {self.horizon + 1}")

        expected = self.Range(start_bar, end)
        different = timestamps != expected

        if np.any(different):
            row = int(np.argmax(different))
            raise OHLCVError(f"row {start_bar + row + 1} expected {expected[row].isoformat()}, got {timestamps[row]}")

    def ValidateChunks(self, chunks: Iterable[pd.DataFrame]) -> Iterator[pd.DataFrame]:
        """Validate one complete observed series, detecting missing tail bars on exhaustion."""

        cursor = 0

        for frame in chunks:
            canonical = ValidateOHLCV(frame)
            self.CheckTimestamps(pd.DatetimeIndex(canonical["datetime"]), start_bar=cursor)
            cursor += len(canonical)

            yield canonical

        if cursor != self.horizon:
            raise OHLCVError(f"missing row {cursor + 1}, expected {self.Instant(cursor).isoformat()}")
