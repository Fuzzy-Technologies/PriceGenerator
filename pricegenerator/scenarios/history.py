"""Load positive-price local observations with explicit source and calendar provenance."""

import csv
from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from pricegenerator.io import NUMBER_PATTERN
from pricegenerator.market_data import OHLCV_COLUMNS, OHLCVError, ValidateOHLCV
from pricegenerator.scenarios.clock import CalendarFingerprint, ClockSpec, ScenarioClock
from pricegenerator.scenarios.spec import RegularClockSpec, SessionClockSpec, _Finite, _UTC_STOP


_PRICE_COLUMNS = OHLCV_COLUMNS[:-1]
_NANOSECONDS_PER_SECOND = 1_000_000_000
_ADJUSTMENTS = ("as-recorded", "unadjusted", "split-adjusted", "total-return-adjusted")


def _Label(value: str, name: str) -> None:
    """Require a readable provenance value without silently rewriting it."""

    if not isinstance(value, str) or not value or value.strip() != value or not value.isprintable():
        raise ValueError(f"{name} must be a nonempty explicit label")


def _Unit(value: str, name: str) -> None:
    """Distinguish source-unit values from unresolved or guessed units."""

    _Label(value, name)

    if value.casefold() in {"unknown", "auto", "ambiguous", "unspecified"}:
        raise ValueError(f"{name} must identify the recorded unit")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceDescription:
    """Describe the source conventions without inferring an exchange or currency.

    Defaults retain values in their source units and record adjustments as supplied.
    Timestamps identify bar starts. A timezone is required for naive CSV values.
    Set volume_unit to None for a source without measured activity.
    """

    instrument: str | None = None
    price_unit: str = "source-price"
    volume_unit: str | None = "source-volume"
    adjustment: Literal["as-recorded", "unadjusted", "split-adjusted", "total-return-adjusted"] = "as-recorded"
    timestamp_meaning: Literal["bar-open"] = "bar-open"
    assume_timezone: str | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous source conventions before opening the file."""

        if self.instrument is not None:
            _Label(self.instrument, "instrument")

        _Unit(self.price_unit, "price_unit")

        if self.volume_unit is not None:
            _Unit(self.volume_unit, "volume_unit")

        if self.adjustment not in _ADJUSTMENTS:
            raise ValueError("adjustment must name a supported source convention")

        if self.timestamp_meaning != "bar-open":
            raise ValueError("reference datetime must identify bar opens; convert other date meanings explicitly")

        if self.assume_timezone is not None:
            try:
                ZoneInfo(self.assume_timezone)

            except (TypeError, ValueError, ZoneInfoNotFoundError) as error:
                raise ValueError("assume_timezone must name an IANA timezone") from error


@dataclass(frozen=True, slots=True)
class ConstantVolume:
    """Assign the same explicitly simulated activity to each candle."""

    value: float
    unit: str

    def __post_init__(self) -> None:
        """Allow finite, nonnegative simulated volume with a named unit."""

        value = _Finite(self.value, "simulated volume")
        _Unit(self.unit, "simulated volume unit")

        if value < 0:
            raise ValueError("simulated volume must be nonnegative")

        object.__setattr__(self, "value", value)


@dataclass(frozen=True, slots=True)
class ReferenceHistory:
    """A validated local snapshot produced by ReadReference or ReadPriceHistory."""

    description: ReferenceDescription
    clock: ClockSpec
    calendar_fingerprint: str
    source_sha256: str
    _frame: pd.DataFrame = field(repr=False, compare=False)

    @property
    def volume_available(self) -> bool:
        """Report whether volume was observed, including observed zero."""

        return self.description.volume_unit is not None

    def Frame(self) -> pd.DataFrame:
        """Return detached observations, preserving the absence of volume."""

        return self._frame.copy(deep=True)

    def ToOHLCV(self, *, volume_policy: ConstantVolume | None = None) -> pd.DataFrame:
        """Return canonical data or explicitly synthesize unobserved volume."""

        if self.volume_available:
            if volume_policy is not None:
                raise ValueError("a simulated volume policy cannot replace observed volume")

            return self.Frame()

        if not isinstance(volume_policy, ConstantVolume):
            raise OHLCVError("price-only history requires an explicit simulated volume policy")

        return self._frame.assign(volume=volume_policy.value)


def _ReadRows(source: bytes, columns: tuple[str, ...]) -> tuple[pd.DataFrame, list[int]]:
    """Parse strict CSV and retain physical line numbers for diagnostics."""

    try:
        text = source.decode("utf-8")

    except UnicodeError as error:
        raise OHLCVError("reference CSV must be valid UTF-8") from error

    reader = csv.reader(StringIO(text, newline=""), strict=True)
    records, lines = [], []

    try:
        if next(reader, None) != list(columns):
            raise OHLCVError(f"reference CSV header must be {','.join(columns)}")

        line = reader.line_num + 1

        for row in reader:
            if len(row) != len(columns):
                raise OHLCVError(f"CSV row {line} must contain exactly {len(columns)} fields")

            if any(NUMBER_PATTERN.fullmatch(value) is None for value in row[1:]):
                raise OHLCVError(f"CSV row {line} contains an invalid numeric field")

            records.append([row[0], *(float(value) for value in row[1:])])
            lines.append(line)
            line = reader.line_num + 1

    except csv.Error as error:
        raise OHLCVError(f"CSV row {reader.line_num} contains invalid comma-separated text") from error

    if not records:
        raise OHLCVError("reference CSV must contain at least one observation")

    return pd.DataFrame(records, columns=columns), lines


def _Canonicalize(frame: pd.DataFrame, lines: list[int], timezone: str | None) -> pd.DataFrame:
    """Reuse the OHLCV contract and localize validation failure to the first invalid prefix."""

    try:
        canonical = ValidateOHLCV(frame, assume_timezone=timezone)

    except OHLCVError as original:
        # Prefix search keeps the successful path vectorized and reuses the same validation on failures.
        first, last = 1, len(frame)
        reason = original

        while first < last:
            midpoint = (first + last) // 2

            try:
                ValidateOHLCV(frame.iloc[:midpoint], assume_timezone=timezone)

            except OHLCVError as error:
                last, reason = midpoint, error

            else:
                first = midpoint + 1

        raise OHLCVError(f"CSV row {lines[first - 1]}: {reason}") from original

    invalid = canonical[list(_PRICE_COLUMNS[1:])].le(0).any(axis=1)

    if invalid.any():
        line = lines[int(invalid.idxmax())]

        raise OHLCVError(f"CSV row {line} must contain strictly positive OHLC prices")

    return canonical


def _ResolveClock(timestamps: pd.DatetimeIndex, clock: ClockSpec | None) -> ClockSpec:
    """Infer an exact regular cadence or validate the explicitly supplied schedule."""

    length = len(timestamps)

    if clock is None:
        if length < 2:
            raise OHLCVError("a single observation requires an explicit clock")

        step, remainder = divmod(int(timestamps[1].value) - int(timestamps[0].value), _NANOSECONDS_PER_SECOND)

        if remainder:
            raise OHLCVError("CSV row 3 does not establish a whole-second cadence; check the timestamp or supply a clock")

        try:
            clock = RegularClockSpec(timestamps[0], timeframe_seconds=step)

        except ValueError as error:
            raise OHLCVError(f"CSV rows 2 and 3 cannot establish a supported regular clock: {error}") from error

    if isinstance(clock, RegularClockSpec):
        step = timedelta(seconds=clock.timeframe_seconds)
        available = (_UTC_STOP - clock.start - timedelta(microseconds=1)) // step + 1
        capacity = min(length, available)

    elif isinstance(clock, SessionClockSpec):
        capacity = clock.BarCapacity()

    else:
        raise TypeError("expected a regular or session clock specification")

    calendar = ScenarioClock(clock, capacity)

    try:
        calendar.CheckTimestamps(timestamps[:capacity])

    except OHLCVError as error:
        raise OHLCVError(f"data {error}") from error

    if length > capacity:
        raise OHLCVError(f"unexpected data row {capacity + 1}: {timestamps[capacity]} exceeds the declared calendar")

    if length < capacity:
        raise OHLCVError(f"missing data row {length + 1}, expected {calendar.Instant(length).isoformat()}")

    return clock


def _ReadHistory(
    path: str | Path, description: ReferenceDescription, clock: ClockSpec | None, *, with_volume: bool,
) -> ReferenceHistory:
    """Build the replacement snapshot only after validation of all rows succeeds."""

    if not isinstance(description, ReferenceDescription):
        raise TypeError("description must be a ReferenceDescription")

    if (description.volume_unit is not None) != with_volume:
        raise ValueError("volume_unit must agree with the selected reference CSV format")

    source = Path(path).read_bytes()
    frame, lines = _ReadRows(source, OHLCV_COLUMNS if with_volume else _PRICE_COLUMNS)

    # The temporary activity column enables shared geometry and timestamp validation.
    validation_frame = frame if with_volume else frame.assign(volume=0.0)
    canonical = _Canonicalize(validation_frame, lines, description.assume_timezone)
    resolved_clock = _ResolveClock(pd.DatetimeIndex(canonical["datetime"]), clock)

    if not with_volume:
        canonical = canonical.drop(columns="volume")

    return ReferenceHistory(description, resolved_clock, CalendarFingerprint(resolved_clock), sha256(source).hexdigest(), canonical)


def ReadReference(
    path: str | Path, *, description: ReferenceDescription | None = None, clock: ClockSpec | None = None,
) -> ReferenceHistory:
    """Load exact canonical OHLCV CSV and validate its observed regular or session clock."""

    conventions = ReferenceDescription() if description is None else description

    return _ReadHistory(path, conventions, clock, with_volume=True)


def ReadPriceHistory(
    path: str | Path, *, description: ReferenceDescription | None = None, clock: ClockSpec | None = None,
) -> ReferenceHistory:
    """Load exact datetime,open,high,low,close CSV with activity declared unavailable."""

    conventions = ReferenceDescription(volume_unit=None) if description is None else description

    return _ReadHistory(path, conventions, clock, with_volume=False)
