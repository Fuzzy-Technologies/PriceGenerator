"""Verify reference provenance, scheduled timestamps and explicit activity semantics."""

from datetime import date, time
from hashlib import sha256

import pandas as pd
import pytest

from pricegenerator.market_data import OHLCVError, ValidateOHLCV
from pricegenerator.scenarios import RegularClockSpec
from pricegenerator.scenarios.clock import SessionSchedule
from pricegenerator.scenarios.history import ConstantVolume, ReadPriceHistory, ReadReference, ReferenceDescription


HEADER = "datetime,open,high,low,close,volume"
FIRST = "2026-01-01T00:00:00Z,10,12,8,11,0"
SECOND = "2026-01-01T01:00:00Z,11,13,10,12,7.5"
THIRD = "2026-01-01T02:00:00Z,12,14,9,10,4"


def WriteReference(path, *rows, header=HEADER):
    """Preserve exact bytes, including the line-ending convention under test."""

    path.write_bytes(("\r\n".join((header, *rows)) + "\r\n").encode("utf-8"))

    return path


def test_RegularCSVIsACompleteDetachedSourceSnapshot(tmp_path):
    """Infer an exact regular calendar and preserve recorded units and source bytes."""

    path = WriteReference(tmp_path / "market history.csv", FIRST, SECOND, THIRD)
    raw = path.read_bytes()
    description = ReferenceDescription(instrument="TEST-001", price_unit="USD/share", volume_unit="shares",
                                       adjustment="split-adjusted")
    history = ReadReference(path, description=description)
    observed = history.Frame()

    assert history.description == description, "Instrument, adjustment or recorded units changed."
    assert history.source_sha256 == sha256(raw).hexdigest(), "The digest must identify the exact raw bytes read."
    assert history.clock.timeframe_seconds == 3600, "The clock must follow exact hourly spacing."
    assert history.clock.start.isoformat() == "2026-01-01T00:00:00+00:00", "The clock lost the first observed instant."
    assert observed["volume"].tolist() == [0, 7.5, 4], "Measured zero and fractional activity must survive."
    assert history.volume_available and path.read_bytes() == raw, "The reader changed its source or lost measured volume."
    pd.testing.assert_frame_equal(history.ToOHLCV(), ValidateOHLCV(observed))

    observed.loc[0, "close"] = 99
    WriteReference(path, FIRST, SECOND, THIRD.replace(",10,4", ",13,4"))
    updated = ReadReference(path)

    assert history.Frame().loc[0, "close"] == 11 and history.Frame().loc[2, "close"] == 10, "A loaded snapshot was mutated."
    assert updated.calendar_fingerprint == history.calendar_fingerprint, "Price changes must not change calendar identity."
    assert updated.source_sha256 != history.source_sha256, "Changing an observation must change the raw source digest."
    assert updated.description == ReferenceDescription(), "A canonical CSV must work with explicit source-unit defaults."


def test_ExplicitSessionsPermitClosureAndRejectMissingScheduledRows(tmp_path):
    """Measure rows against a DST-aware calendar containing a holiday and early close."""

    hours = ((time(9, 30), time(10, 30)),)
    calendar = SessionSchedule(
        date(2025, 3, 7), date(2025, 3, 12), zone="America/New_York", timeframe_seconds=1800,
        weekdays=dict.fromkeys(range(5), hours),
        exceptions={date(2025, 3, 10): (), date(2025, 3, 11): ((time(9, 30), time(10)),)},
    )
    description = ReferenceDescription(assume_timezone="America/New_York")
    rows = [f"{when},10,12,8,11,0" for when in (
        "2025-03-07T09:30:00", "2025-03-07T10:00:00", "2025-03-11T09:30:00",
    )]
    path = WriteReference(tmp_path / "sessions.csv", *rows)
    draft = ReadReference(path, description=description, clock=calendar)

    assert draft.Frame()["datetime"].dt.strftime("%Y-%m-%dT%H:%MZ").tolist() == [
        "2025-03-07T14:30Z", "2025-03-07T15:00Z", "2025-03-11T13:30Z",
    ], "Closure, early close or daylight-saving adjustment changed the scheduled instants."
    assert draft.clock is calendar, "Explicit calendar provenance was not preserved."

    missing = WriteReference(tmp_path / "missing.csv", rows[0], rows[2])

    with pytest.raises(OHLCVError, match=r"data row 2 expected 2025-03-07T15:00"):
        draft = ReadReference(missing, description=description, clock=calendar)

    assert draft.Frame()["volume"].tolist() == [0, 0, 0], "A rejected replacement changed the draft."

    with pytest.raises(OHLCVError, match=r"missing data row 3, expected 2025-03-11T13:30"):
        ReadReference(WriteReference(missing, *rows[:2]), description=description, clock=calendar)


@pytest.mark.parametrize(("invalid", "diagnostic"), [
    (FIRST, "CSV row 3.*strictly increasing and unique"),
    ("2026-01-01T01:00:00Z,11,9,8,10,1", "CSV row 3.*geometric bounds"),
    ("2026-01-01T01:00:00Z,0,13,0,12,1", "CSV row 3.*strictly positive"),
    ("2026-01-01T01:00:00Z,11,13,10,12,-1", "CSV row 3.*nonnegative"),
    ("2026-01-01T01:00:00Z,11,13,10,12,", "CSV row 3.*invalid numeric"),
    ("2026-01-01T01:00:00,11,13,10,12,1", "CSV row 3.*mix timezone-aware"),
])
def test_InvalidObservedRowsIdentifyTheOffendingCSVRow(tmp_path, invalid, diagnostic):
    """Reject malformed or incompatible data with its original physical row number."""

    file = WriteReference(tmp_path / "invalid.csv", FIRST, invalid, THIRD)

    with pytest.raises(OHLCVError, match=diagnostic):
        ReadReference(file)


def test_AutoClockRejectsAGapAndOneObservationRequiresAnExplicitClock(tmp_path):
    """Refuse an irregular history without an explicit trading calendar."""

    path = tmp_path / "gap.csv"
    fourth = THIRD.replace("02:00:00Z", "03:00:00Z")

    with pytest.raises(OHLCVError, match=r"data row 3 expected 2026-01-01T02:00"):
        ReadReference(WriteReference(path, FIRST, SECOND, fourth))

    WriteReference(path, FIRST)

    with pytest.raises(OHLCVError, match="requires an explicit clock"):
        ReadReference(path)

    clock = RegularClockSpec(pd.Timestamp("2026-01-01T00:00:00Z"), timeframe_seconds=3600)
    assert len(ReadReference(path, clock=clock).Frame()) == 1, "An explicitly described single candle is valid."


def test_RegularClockCapacityIdentifiesTheFirstOutOfRangeDataRow(tmp_path):
    """Report the observation, even if its parsed time is still valid for pandas."""

    start = pd.Timestamp("2261-12-31T23:59:00Z")
    clock = RegularClockSpec(start, timeframe_seconds=60)
    path = WriteReference(
        tmp_path / "clock-limit.csv", "2261-12-31T23:59:00Z,10,12,8,11,0", "2262-01-01T00:00:00Z,11,13,10,12,1",
    )

    with pytest.raises(OHLCVError, match=r"unexpected data row 2: 2262-01-01 00:00:00"):
        ReadReference(path, clock=clock)


@pytest.mark.parametrize("convention", [
    {"price_unit": "unknown"}, {"volume_unit": " "}, {"adjustment": "auto"},
    {"timestamp_meaning": "day"}, {"assume_timezone": "machine-local"}, {"instrument": ""},
])
def test_AmbiguousProvenanceIsNotInferred(convention):
    """Reject unspecified user-supplied interpretations before reading data."""

    with pytest.raises(ValueError):
        ReferenceDescription(**convention)


def test_PriceOnlyInputRequiresAnExplicitVolumePolicy(tmp_path):
    """Distinguish missing activity from a measured or deliberately simulated zero."""

    file = WriteReference(tmp_path / "price bars.csv", FIRST.rsplit(",", 1)[0], SECOND.rsplit(",", 1)[0],
                          header=HEADER.rsplit(",", 1)[0])
    history = ReadPriceHistory(file)

    assert not history.volume_available and history.description.volume_unit is None, "Price-only input inferred activity."
    assert "volume" not in history.Frame(), "An unavailable column was silently filled."

    with pytest.raises(OHLCVError, match="explicit simulated volume policy"):
        history.ToOHLCV()

    with pytest.raises(OHLCVError, match="reference CSV header"):
        ReadReference(file)

    measured = ReadReference(WriteReference(tmp_path / "measured.csv", FIRST, SECOND))

    with pytest.raises(ValueError, match="cannot replace observed volume"):
        measured.ToOHLCV(volume_policy=ConstantVolume(1, "trades"))

    simulated = history.ToOHLCV(volume_policy=ConstantVolume(0, "simulated trades"))
    assert simulated["volume"].tolist() == [0.0, 0.0], "The explicit zero-volume policy was ignored."
    assert not history.volume_available and "volume" not in history.Frame(), "Simulation changed the original observations."

    with pytest.raises(ValueError, match="nonnegative"):
        ConstantVolume(-1, "trades")
