"""Verify bounded CSV reads with canonical data and file-wide validation."""

from io import StringIO

import pandas as pd
import pytest

from pricegenerator.csv_streaming import ReadCSVChunks
from pricegenerator.io import ReadCSV
from pricegenerator.market_data import OHLCVError


HEADER = "datetime,open,high,low,close,volume\n"
ROW = "2024-01-01T00:00:00Z,1,3,0,2,0.125\n"
NEXT = "2024-01-01T00:00:01Z,2,3,0,1,1.25e-3\n"


@pytest.mark.parametrize("chunk_size", [1, 2, 10])
@pytest.mark.parametrize(("instants", "timezone"), [
    (("2024-01-01T00:00:00.123456789Z", "2023-12-31T19:00:00.123456790-05:00", "2024-01-01T05:30:00.123456791+05:30"), None),
    (("2024-01-01T00:00:00.123456789", "2024-01-01T00:00:00.123456790", "2024-01-01T00:00:00.123456791"), "America/New_York"),
])
def test_ChunkedCSVMatchesFullRead(tmp_path, chunk_size, instants, timezone):
    """Normalize UTC nanoseconds and preserve fractional volume across chunk boundaries."""

    path = tmp_path / "candles.csv"
    rows = (f'"{instant}",1,3,-0,2,{volume}\r\n' for instant, volume in zip(instants, (".125", "1.25e-3", "6.5")))
    path.write_text(HEADER + "".join(rows), encoding="utf-8", newline="")
    options = dict(assume_timezone=timezone, timeframe_seconds=1e-9, allow_gaps=False)
    chunks = list(ReadCSVChunks(path, chunk_size=chunk_size, **options))
    expected_sizes = [min(chunk_size, len(instants) - start) for start in range(0, len(instants), chunk_size)]
    assert [len(chunk) for chunk in chunks] == expected_sizes, "a chunk exceeded the bound or retained an overlap row"
    assert all(chunk.index.equals(pd.RangeIndex(len(chunk))) for chunk in chunks), "a chunk retained the overlap index"
    pd.testing.assert_frame_equal(pd.concat(chunks, ignore_index=True), ReadCSV(path, **options), check_exact=True)


@pytest.mark.parametrize("chunk_size", [2, 10])
@pytest.mark.parametrize(("instant", "options", "message"), [
    ("2023-12-31T19:00:01-05:00", {}, "strictly increasing and unique"),
    ("2024-01-01T00:00:00Z", {}, "strictly increasing and unique"),
    ("2024-01-01T00:00:02.5Z", {"timeframe_seconds": 1}, "timeframe/gap policy"),
    ("2024-01-01T00:00:03Z", {"timeframe_seconds": 1, "allow_gaps": False}, "timeframe/gap policy"),
    ("2024-01-01T00:00:02", {"assume_timezone": "UTC"}, "must not mix timezone-aware and timezone-naive"),
])
def test_ChronologyErrorsIdentifyRowInsideOrAcrossChunks(chunk_size, instant, options, message):
    """Reject the same violating row regardless of its position in a chunk."""

    stream = StringIO(HEADER + ROW + NEXT + f"{instant},1,3,0,2,5\n" + "2024-01-01T00:00:04Z,1,3,0,2,1.25\n")

    with pytest.raises(OHLCVError, match=f"CSV row 4.*{message}"):
        list(ReadCSVChunks(stream, chunk_size=chunk_size, **options))

    assert not stream.closed, "a validation failure closed the caller's stream"


def test_AllowsWholeIntervalGapsAcrossNanosecondDomain():
    """Keep whole gaps and avoid signed subtraction overflow at a boundary."""

    source = HEADER + "1677-09-21T00:12:43.145224193Z,1,3,0,2,1.25\n" + "2262-04-11T23:47:16.854775807Z,1,3,0,2,1.25\n"
    chunks = ReadCSVChunks(StringIO(source), chunk_size=1, timeframe_seconds=1e-9)
    actual = pd.concat(chunks, ignore_index=True)
    pd.testing.assert_frame_equal(actual, ReadCSV(StringIO(source), timeframe_seconds=1e-9), check_exact=True)


@pytest.mark.parametrize(("row", "message"), [
    ("2024-01-01T00:00:01Z,2,3,0,1\n", "CSV row 3.*exactly six fields"),
    ("2024-01-01T00:00:01Z,2, 3,0,1,1\n", "CSV row 3.*invalid numeric field: high"),
    ("\"2024-01-01\nT00:00:01Z\",2,3,0,1,1\n", "CSV row 3.*ISO 8601"),
    ("\"2024-01-01T00:00:01Z\n", "CSV near row 3.*not valid UTF-8 comma-separated text"),
    ("2024-02-30T00:00:01Z,2,3,0,1,1\n", "CSV row 3.*invalid timestamp"),
    ("2024-01-01T00:00:01Z,2,1,0,1,1\n", "CSV row 3.*geometric bounds"),
    ("2024-01-01T00:00:01Z,2,3,0,1,-1\n", "CSV row 3.*nonnegative"),
    ("2024-01-01T00:00:01Z,2,3,0,1,1e999\n", "CSV row 3.*finite values"),
])
def test_MalformedRowsReportPhysicalLocationAfterPriorChunk(row, message):
    """Yield the preceding valid chunk, then report the malformed record's starting line."""

    stream = StringIO(HEADER + ROW + row)
    chunks = ReadCSVChunks(stream, chunk_size=1)
    assert len(next(chunks)) == 1, "reading the first chunk consumed the later malformed record"

    with pytest.raises(OHLCVError, match=message):
        next(chunks)


@pytest.mark.parametrize("instant", ["2024-03-10T02:30:00", "2024-11-03T01:30:00"])
def test_NaiveDSTErrorsIdentifyTheRecord(instant):
    """Preserve the strict nonexistent and ambiguous local-time policy."""

    stream = StringIO(HEADER + f"{instant},1,3,0,2,1\n")

    with pytest.raises(OHLCVError, match="CSV row 2.*cannot be localized unambiguously"):
        list(ReadCSVChunks(stream, assume_timezone="America/New_York"))


def test_HeaderOnlyAndInvalidSettings():
    """Yield no empty chunks and still reject missing headers and bad policies."""

    assert list(ReadCSVChunks(StringIO(HEADER))) == [], "header-only CSV emitted a frame"

    with pytest.raises(OHLCVError, match="CSV row 1 header"):
        list(ReadCSVChunks(StringIO("")))

    with pytest.raises(OHLCVError, match="requires timeframe_seconds"):
        list(ReadCSVChunks(StringIO(HEADER), allow_gaps=False))

    with pytest.raises(ValueError, match="chunk_size must be a positive integer"):
        list(ReadCSVChunks(StringIO(HEADER), chunk_size=True))


def test_OwnedPathClosesWhenIterationEndsEarly(tmp_path, monkeypatch):
    """Close path handles promptly and leave caller-owned text streams usable."""

    from pricegenerator import csv_streaming

    path = tmp_path / "candles.csv"
    path.write_text(HEADER + ROW + NEXT, encoding="utf-8")
    opened = []
    text_stream = csv_streaming._TextStream

    def TrackOpen(source, mode):
        """Record the real path stream opened by the reader."""

        stream = text_stream(source, mode)
        opened.append(stream)

        return stream

    monkeypatch.setattr(csv_streaming, "_TextStream", TrackOpen)
    chunks = ReadCSVChunks(path, chunk_size=1)
    next(chunks)
    assert not opened[0].closed, "the path stream closed before the next chunk could be read"
    chunks.close()
    assert opened[0].closed, "closing a child iterator leaked a path-owned handle"

    borrowed = StringIO(HEADER + ROW + NEXT)
    chunks = ReadCSVChunks(borrowed, chunk_size=1)
    next(chunks)
    chunks.close()
    assert borrowed.readline() == NEXT, "chunking over-read or closed the caller's stream"
