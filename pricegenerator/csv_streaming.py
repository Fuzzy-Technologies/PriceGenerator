"""Read and validate canonical OHLCV CSV files in bounded chunks."""

import csv
from functools import partial
from itertools import islice

import pandas as pd

from pricegenerator.io import NUMBER_PATTERN, _TextStream
from pricegenerator.market_data import OHLCV_COLUMNS, VALUE_COLUMNS, OHLCVError, ValidateOHLCV


def _Records(reader):
    """Yield parsed rows with the physical line where each CSV record starts."""

    line_number = 1

    try:
        if next(reader, None) != list(OHLCV_COLUMNS):
            raise OHLCVError("CSV row 1 header must be datetime,open,high,low,close,volume")

        line_number = reader.line_num + 1

        for fields in reader:
            if len(fields) != len(OHLCV_COLUMNS):
                raise OHLCVError(f"CSV row {line_number} must contain exactly six fields")

            values = []

            for name, value in zip(VALUE_COLUMNS, fields[1:]):
                if NUMBER_PATTERN.fullmatch(value) is None:
                    raise OHLCVError(f"CSV row {line_number} contains an invalid numeric field: {name}")

                values.append(float(value))

            yield line_number, (fields[0], *values)
            line_number = reader.line_num + 1

    except (csv.Error, UnicodeError) as error:
        raise OHLCVError(f"CSV near row {line_number} is not valid UTF-8 comma-separated text") from error


def _ValidateRecords(records, validate):
    """Validate once on the fast path and locate the first failing prefix on error."""

    frame = pd.DataFrame([values for _, values in records], columns=OHLCV_COLUMNS)

    try:
        return validate(frame)

    except OHLCVError as error:
        # A violation of the canonical row or adjacent-row rules persists when more rows are appended.
        valid = 0
        invalid = len(records)
        cause = error

        while invalid - valid > 1:
            midpoint = (valid + invalid) // 2

            try:
                validate(frame.iloc[:midpoint])

            except OHLCVError as earlier_error:
                invalid = midpoint
                cause = earlier_error

            else:
                valid = midpoint

        raise OHLCVError(f"CSV row {records[invalid - 1][0]}: {cause}") from cause


def ReadCSVChunks(source, *, chunk_size=10_000, assume_timezone=None, timeframe_seconds=None, allow_gaps=True):
    """Yield canonical UTC OHLCV frames with at most ``chunk_size`` rows each.

    The CSV, timezone and timeframe policies match ``ReadCSV`` across the
    entire stream. Each frame has a fresh RangeIndex. Header-only files yield
    no frames. A later invalid record can raise after earlier frames have been
    yielded. Paths close on exhaustion, error or iterator close. Caller-owned
    text streams remain open.
    """

    if type(chunk_size) is not int or chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer, never a boolean")

    validate = partial(
        ValidateOHLCV, assume_timezone=assume_timezone, timeframe_seconds=timeframe_seconds, allow_gaps=allow_gaps,
    )
    validate(pd.DataFrame(columns=OHLCV_COLUMNS))
    previous = []

    with _TextStream(source, "r") as stream:
        records = _Records(csv.reader(stream, strict=True))

        while batch := list(islice(records, chunk_size)):
            # Keep its original datetime spelling so timezone awareness is checked across chunks.
            canonical = _ValidateRecords(previous + batch, validate)
            offset = len(previous)
            previous = batch[-1:]

            yield canonical.iloc[offset:].reset_index(drop=True)
