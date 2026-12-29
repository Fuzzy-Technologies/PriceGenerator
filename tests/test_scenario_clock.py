"""Cross-check scheduled UTC bar ordinals with independently listed sessions."""

from datetime import date, datetime, time, timedelta, timezone
from io import StringIO

import pandas as pd
import pytest

from pricegenerator.io import ReadCSV, WriteCSV
from pricegenerator.market_data import OHLCVError
from pricegenerator.scenarios import RegularClockSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.clock import CalendarFingerprint, ScenarioClock, SessionSchedule


def _Schedule():
    """Close Monday, shorten Tuesday and keep the break on both trading days."""

    hours = ((time(9, 30), time(10, 30)), (time(11), time(12)))

    return SessionSchedule(
        date(2025, 3, 7), date(2025, 3, 12), zone="America/New_York", timeframe_seconds=1800,
        weekdays=dict.fromkeys(range(5), hours),
        exceptions={date(2025, 3, 10): (), date(2025, 3, 11): (hours[0], (time(11), time(11, 30)))},
    )


def _Expected():
    """List UTC starts before and after the spring DST offset change."""

    return pd.to_datetime([
        "2025-03-07T14:30Z", "2025-03-07T15:00Z", "2025-03-07T16:00Z", "2025-03-07T16:30Z",
        "2025-03-11T13:30Z", "2025-03-11T14:00Z", "2025-03-11T15:00Z",
    ], utc=True).as_unit("ns")


def _Observations():
    """Build a legitimate OHLCV fixture with no trades on the second bar."""

    return pd.DataFrame(dict(datetime=_Expected(), open=7, high=8, low=6, close=7, volume=[1, 0, 3, 4, 5, 6, 7]))


def test_ScheduledInstantsAndAllCuts():
    """Restore actual sessions across every cut without filling closed hours."""

    schedule = _Schedule()
    assert schedule.BarCapacity() == 7, "Holiday or early close was ignored"
    clock = ScenarioClock(schedule, 7)
    expected = _Expected()
    assert [clock.Instant(n) for n in range(7)] == list(expected), "Wrong UTC instant at a session boundary"

    for start in range(8):
        for stop in range(start, 8):
            assert clock.Range(start, stop).equals(expected[start:stop]), "A slice lost alignment across the break"

    with pytest.raises(ValueError, match="capacity"):
        ScenarioClock(schedule, 8)


def test_ClockIdentityUsesResolvedWindows():
    """Require the same calendar for equal instants and distinguish a changed close."""

    schedule = _Schedule()
    east = timezone(timedelta(hours=3))
    windows = tuple(SessionWindow(w.start.astimezone(east), w.end.astimezone(east)) for w in schedule.windows)
    explicit = SessionClockSpec(windows, 1800)
    identity = CalendarFingerprint(schedule)

    assert identity == CalendarFingerprint(explicit), "Equivalent UTC windows changed identity"
    assert identity != CalendarFingerprint(SessionClockSpec(windows[:-1], 1800)), "Early close was lost"
    assert identity != CalendarFingerprint(SessionClockSpec(windows, 900)), "Timeframe was lost"
    assert identity != CalendarFingerprint(RegularClockSpec(windows[0].start, 1800)), "Clock tag was lost"

    with pytest.raises(TypeError):
        CalendarFingerprint(None)


def test_ClockSpansChunksAndRejectsMissingRows():
    """Require the next session open and tail even when each chunk looks valid."""

    clock = ScenarioClock(_Schedule(), 7)
    source = _Observations()
    csv = StringIO()
    WriteCSV(source, csv)
    csv.seek(0)
    rows = ReadCSV(csv)
    chunks = [rows.iloc[:2], rows.iloc[2:4], rows.iloc[4:]]
    actual = pd.concat(clock.ValidateChunks(chunks), ignore_index=True)
    pd.testing.assert_frame_equal(actual, rows)

    with pytest.raises(OHLCVError, match="row 5 expected 2025-03-11T13:30"):
        list(clock.ValidateChunks([rows.iloc[:4], rows.iloc[5:]]))

    with pytest.raises(OHLCVError, match="missing row 7"):
        list(clock.ValidateChunks([rows.iloc[:6]]))

    with pytest.raises(OHLCVError, match="unexpected observation at row 8"):
        list(clock.ValidateChunks([rows, rows.iloc[-1:]]))

    with pytest.raises(OHLCVError, match="row 3"):
        list(clock.ValidateChunks([rows.iloc[:2], rows.iloc[1:3]]))

    misplaced = _Expected().to_series().reset_index(drop=True)
    misplaced.iloc[2] = pd.Timestamp("2025-03-07T15:30Z")

    with pytest.raises(OHLCVError, match="row 3"):
        clock.CheckTimestamps(pd.DatetimeIndex(misplaced))

    with pytest.raises(OHLCVError, match="timezone-aware"):
        clock.CheckTimestamps(_Expected().tz_localize(None))


def test_RegularClockIsLazyAndBounded():
    """Seek straight to the end of ten billion seconds without materializing the series."""

    start = datetime(1800, 1, 1, tzinfo=timezone.utc)
    horizon = 10_000_000_000
    clock = ScenarioClock(RegularClockSpec(start, 1), horizon)
    expected = [start + timedelta(seconds=horizon - n) for n in (2, 1)]
    assert list(clock.Range(horizon - 2, horizon)) == expected, "Large ordinal seek wrapped or drifted"

    for bounds in [(-1, 0), (False, 1), (2, 1), (1, horizon + 1), (1.0, 3)]:
        with pytest.raises(ValueError):
            clock.Range(*bounds)

    with pytest.raises(ValueError):
        clock.Instant(horizon)

    with pytest.raises(ValueError, match="capacity"):
        ScenarioClock(RegularClockSpec(), horizon)

    with pytest.raises(TypeError):
        ScenarioClock(None, 1)


@pytest.mark.parametrize(("day", "opening", "message"), [
    (date(2025, 3, 9), time(2, 30), "nonexistent"),
    (date(2025, 11, 2), time(1, 30), "ambiguous"),
])
def test_RejectDSTWallClockGuess(day, opening, message):
    """Refuse a skipped or repeated local time even on an exceptional trading day."""

    with pytest.raises(ValueError, match=message):
        SessionSchedule(day, day + timedelta(days=1), zone="America/New_York", timeframe_seconds=1800,
                        weekdays={}, exceptions={day: ((opening, time(4)),)})


@pytest.mark.parametrize("override", [
    {"stop": date(2025, 1, 1)}, {"zone": "No/Such_Zone"}, {"weekdays": {True: ()}},
    {"exceptions": {date(2025, 1, 4): ()}}, {"weekdays": {6: ((time(9), time(8)),)}},
    {"weekdays": {2: ((time(9, tzinfo=timezone.utc), time(11)),)}},
])
def test_RejectInvalidScheduleInputs(override):
    """Reject malformed or out-of-range hours before they can be ignored."""

    options = dict(start=date(2025, 1, 1), stop=date(2025, 1, 4), zone="UTC", timeframe_seconds=3600,
                   weekdays={2: ((time(9), time(11)),)})

    with pytest.raises(ValueError):
        SessionSchedule(**(options | override))
