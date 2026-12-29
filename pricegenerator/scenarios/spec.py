"""Describe and validate versioned scenario inputs without generating bars."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from itertools import accumulate, pairwise
import math
import re
from typing import Any, Literal


_DEFAULT_START = datetime(2000, 1, 1, tzinfo=timezone.utc)
_UTC_MIN = datetime(1678, 1, 1, tzinfo=timezone.utc)
_UTC_STOP = datetime(2262, 1, 1, tzinfo=timezone.utc)
_MAX_BAR_COUNT = 2 ** 63 - 1
_MAX_TIMEFRAME_SECONDS = 9_223_372_036
_ISO_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _Integer(value: int, name: str, minimum: int, maximum: int = _MAX_BAR_COUNT) -> None:
    """Require exact integer arithmetic within the declared bounds."""

    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")


def _Finite(value: float, name: str) -> float:
    """Normalize finite real inputs to the engine's floating-point precision."""

    try:
        if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value):
            return 0.0 if value == 0 else float(value)

    except OverflowError as error:
        raise ValueError(f"{name} must be a finite real number") from error

    raise ValueError(f"{name} must be a finite real number")


def _UTCInstant(value: datetime, name: str) -> datetime:
    """Normalize aware instants and reject ambiguous or nonexistent wall times."""

    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")

    if getattr(value, "nanosecond", 0) != 0:
        raise ValueError(f"{name} supports at most microsecond precision")

    try:
        instant = value.astimezone(timezone.utc)
        local = instant.astimezone(value.tzinfo)

    except (ValueError, OverflowError) as error:
        raise ValueError(f"{name} cannot be normalized to UTC") from error

    if local.replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError(f"{name} is a nonexistent local time")

    if value.replace(fold=0).utcoffset() != value.replace(fold=1).utcoffset():
        raise ValueError(f"{name} is an ambiguous local time and requires an explicit offset")

    # Native datetime arithmetic permits spans beyond a signed nanosecond duration.
    return datetime.combine(instant.date(), instant.time(), timezone.utc)


def _ConfigFields(value: object, name: str, *, required: set[str], optional: set[str]) -> dict[str, Any]:
    """Read an object without accepting ignored or implicit identity fields."""

    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")

    keys = set(value)

    if required - keys:
        raise ValueError(f"{name} is missing required fields: {sorted(required - keys)}")

    if keys - required - optional:
        raise ValueError(f"{name} contains unsupported fields: {sorted(map(repr, keys - required - optional))}")

    return dict(value)


def _ConfigSequence(value: object, name: str) -> list | tuple:
    """Read an ordered array of scenario values."""

    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be an array")

    return value


def _ConfigInstant(value: datetime | str, name: str) -> datetime:
    """Read an aware Python instant or an ISO timestamp with an explicit offset."""

    if isinstance(value, datetime):
        return value

    if not isinstance(value, str) or _ISO_INSTANT.fullmatch(value) is None:
        raise ValueError(f"{name} must be an ISO timezone-aware datetime with at most microsecond precision")

    try:
        return datetime.fromisoformat(value)

    except ValueError as error:
        raise ValueError(f"{name} is not a valid ISO datetime") from error


@dataclass(frozen=True, slots=True)
class RegularClockSpec:
    """Specify consecutive UTC bar starts at a fixed whole-second interval."""

    start: datetime = _DEFAULT_START
    timeframe_seconds: int = 3600
    kind: Literal["regular"] = field(default="regular", init=False)

    def __post_init__(self) -> None:
        """Check the fixed interval and normalize the first bar start."""

        _Integer(self.timeframe_seconds, "timeframe_seconds", 1, _MAX_TIMEFRAME_SECONDS)
        start = _UTCInstant(self.start, "clock.start")

        if not _UTC_MIN <= start < _UTC_STOP:
            raise ValueError("clock.start is outside the supported UTC range")

        object.__setattr__(self, "start", start)


@dataclass(frozen=True, slots=True)
class SessionWindow:
    """Specify an open window with an inclusive start and exclusive end."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Check chronological bounds after normalizing both endpoints."""

        start = _UTCInstant(self.start, "session.start")
        end = _UTCInstant(self.end, "session.end")

        if not _UTC_MIN <= start < end <= _UTC_STOP:
            raise ValueError("session windows need ordered endpoints in the supported UTC range")

        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True, slots=True)
class SessionClockSpec:
    """Specify available UTC bar starts from ordered trading windows."""

    windows: tuple[SessionWindow, ...]
    timeframe_seconds: int = 3600
    kind: Literal["session"] = field(default="session", init=False)

    def __post_init__(self) -> None:
        """Require disjoint open windows aligned to the bar duration."""

        _Integer(self.timeframe_seconds, "timeframe_seconds", 1, _MAX_TIMEFRAME_SECONDS)

        if not isinstance(self.windows, tuple) or not self.windows or any(
            type(window) is not SessionWindow for window in self.windows
        ):
            raise ValueError("session clock needs a nonempty tuple of SessionWindow values")

        duration = timedelta(seconds=self.timeframe_seconds)

        for window in self.windows:
            if (window.end - window.start) % duration != timedelta(0):
                raise ValueError("session window length must be a whole number of bar intervals")

        if any(previous.end > current.start for previous, current in pairwise(self.windows)):
            raise ValueError("session windows must be increasing and disjoint")

    def BarCapacity(self) -> int:
        """Count scheduled bars without creating timestamps."""

        duration = timedelta(seconds=self.timeframe_seconds)

        return sum((window.end - window.start) // duration for window in self.windows)


def _ClockFromDict(value: object) -> RegularClockSpec | SessionClockSpec:
    """Read a tagged clock with explicit boundaries where required."""

    if not isinstance(value, Mapping):
        raise ValueError("clock must be an object")

    match value.get("kind"):
        case "regular":
            values = _ConfigFields(value, "regular clock", required={"kind"}, optional={"start", "timeframe_seconds"})
            values.pop("kind")

            if "start" in values:
                values["start"] = _ConfigInstant(values["start"], "clock.start")

            return RegularClockSpec(**values)
        case "session":
            values = _ConfigFields(value, "session clock", required={"kind", "windows"}, optional={"timeframe_seconds"})
            values.pop("kind")
            windows = []

            for entry in _ConfigSequence(values["windows"], "clock.windows"):
                window = _ConfigFields(entry, "session window", required={"start", "end"}, optional=set())
                windows.append(SessionWindow(_ConfigInstant(window["start"], "session.start"),
                                             _ConfigInstant(window["end"], "session.end")))

            values["windows"] = tuple(windows)

            return SessionClockSpec(**values)
        case _:
            raise ValueError("clock kind must be 'regular' or 'session'")


@dataclass(frozen=True, slots=True)
class WaveParameters:
    """Set body, gap, wick and volume controls for a stochastic phase.

    Volatility is the per-bar body log-return standard deviation. Gaps are
    centered normal log returns conditional on a gap event. Upper and lower
    wicks have independent events with half-normal log lengths. Volume is
    positive and continuous. Its log activity follows an AR(1) process with
    the given stationary sigma and persistence. Return coupling multiplies
    the absolute body log return in units of body volatility, capped at ten.
    """

    volatility_log_return_per_bar: float = 0.01
    gap_probability: float = 0.0
    gap_log_return_std: float = 0.01
    wick_probability: float = 1.0
    wick_log_return_scale: float = 0.005
    volume_base: float = 1000.0
    volume_log_sigma: float = 0.25
    volume_persistence: float = 0.5
    volume_return_coupling: float = 1.0

    def __post_init__(self) -> None:
        """Require finite parameters with meaningful probability and scale domains."""

        bounds = {
            "volatility_log_return_per_bar": 2.0, "gap_probability": 1.0, "gap_log_return_std": 2.0,
            "wick_probability": 1.0, "wick_log_return_scale": 2.0, "volume_log_sigma": 2.0,
            "volume_persistence": 1.0, "volume_return_coupling": 10.0,
        }

        for name, upper in bounds.items():
            value = _Finite(getattr(self, name), name)

            if not 0 <= value <= upper:
                raise ValueError(f"{name} must be between zero and {upper}")

            object.__setattr__(self, name, value)

        volume_base = _Finite(self.volume_base, "volume_base")

        if volume_base <= 0:
            raise ValueError("volume_base must be positive")

        object.__setattr__(self, "volume_base", volume_base)


DEFAULT_WAVE_PARAMETERS = WaveParameters()


@dataclass(frozen=True, slots=True)
class PhaseSpec:
    """Assign a fractional total target or a log-return drift to consecutive bars.

    A target fraction of 0.08 means a total 8% gain over the phase. Drift is a
    log return per bar. Zero is an explicit value in either mode.
    """

    bars: int
    target_fraction: float | None = field(default=None, kw_only=True)
    drift_log_return_per_bar: float | None = field(default=None, kw_only=True)
    waves: WaveParameters | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        """Require a positive length and exactly one kind of return."""

        _Integer(self.bars, "phase bars", 1)

        if (self.target_fraction is None) == (self.drift_log_return_per_bar is None):
            raise ValueError("phase requires exactly one of target_fraction and drift_log_return_per_bar")

        if self.target_fraction is not None:
            target = _Finite(self.target_fraction, "target_fraction")

            if target <= -1:
                raise ValueError("target_fraction must be greater than -1")

            if self.waves is not None:
                raise ValueError("wave parameters require a drift phase")

            object.__setattr__(self, "target_fraction", target)

        else:
            drift = _Finite(self.drift_log_return_per_bar, "drift_log_return_per_bar")
            parameters = DEFAULT_WAVE_PARAMETERS if self.waves is None else self.waves

            if type(parameters) is not WaveParameters:
                raise ValueError("waves must be a WaveParameters instance")

            object.__setattr__(self, "drift_log_return_per_bar", drift)
            object.__setattr__(self, "waves", parameters)


@dataclass(frozen=True, slots=True)
class EventSpec:
    """Apply an explicit event to the half-open interval of zero-based bars.

    An ``opening_gap`` is a simple return fraction applied to the open of one
    bar. The other kinds are finite multiplicative factors for volatility or
    volume throughout the interval. Volatility may be zero. Volume stays positive.
    """

    kind: Literal["opening_gap", "volatility_multiplier", "volume_multiplier"]
    start_bar: int
    value: float
    bars: int = field(default=1, kw_only=True)

    def __post_init__(self) -> None:
        """Check event units and interval before checking the scenario horizon."""

        _Integer(self.start_bar, "event start_bar", 0)
        _Integer(self.bars, "event bars", 1)
        _Integer(self.EndBar(), "event end bar", 1)
        value = _Finite(self.value, "event value")

        match self.kind:
            case "opening_gap":
                if self.bars != 1 or value <= -1:
                    raise ValueError("opening_gap must affect one bar with a return fraction greater than -1")
            case "volatility_multiplier":
                if value < 0:
                    raise ValueError("volatility_multiplier must be nonnegative")
            case "volume_multiplier":
                if value <= 0:
                    raise ValueError("volume_multiplier must be positive")
            case _:
                raise ValueError("unsupported event kind")

        object.__setattr__(self, "value", value)

    def EndBar(self) -> int:
        """Return the exclusive end of the event's bar interval."""

        return self.start_bar + self.bars


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """Define an editable v1 scenario as a validated snapshot of explicit inputs.

    Phases have one shared return mode. The horizon is their total length, and
    an explicit horizon must agree with that total. Use dataclasses.replace to
    edit a snapshot. Pass horizon=None to rederive it after changing lengths.
    """

    phases: tuple[PhaseSpec, ...]
    clock: RegularClockSpec | SessionClockSpec = field(default_factory=RegularClockSpec, kw_only=True)
    seed: int = field(default=0, kw_only=True)
    initial_price: float = field(default=100.0, kw_only=True)
    horizon: int | None = field(default=None, kw_only=True)
    events: tuple[EventSpec, ...] = field(default=(), kw_only=True)
    kind: Literal["scenario"] = field(default="scenario", kw_only=True)
    version: Literal[1] = field(default=1, kw_only=True)
    instrument_id: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        """Validate complete inputs before they can reach the compiler."""

        if self.kind != "scenario" or type(self.version) is not int or self.version != 1:
            raise ValueError("unsupported scenario kind or version")

        if type(self.seed) is not int:
            raise ValueError("seed must be an integer")

        if not isinstance(self.phases, tuple) or not self.phases or any(
            type(phase) is not PhaseSpec for phase in self.phases
        ):
            raise ValueError("scenario needs a nonempty tuple of PhaseSpec values")

        mode_is_target = self.phases[0].target_fraction is not None

        if any((phase.target_fraction is not None) != mode_is_target for phase in self.phases):
            raise ValueError("scenario cannot mix target and drift phases")

        if mode_is_target:
            if self.instrument_id is not None:
                raise ValueError("instrument_id requires drift phases")

        elif self.instrument_id is None:
            object.__setattr__(self, "instrument_id", "default")

        elif not isinstance(self.instrument_id, str) or not self.instrument_id.strip():
            raise ValueError("instrument_id must be a nonempty string")

        horizon = sum(phase.bars for phase in self.phases)
        _Integer(horizon, "phase horizon", 1)

        if self.horizon is not None:
            _Integer(self.horizon, "horizon", 1)

            if self.horizon != horizon:
                raise ValueError("horizon must equal the total phase length")

        price = _Finite(self.initial_price, "initial_price")

        if price <= 0:
            raise ValueError("initial_price must be positive")

        if type(self.clock) is RegularClockSpec:
            step = timedelta(seconds=self.clock.timeframe_seconds)
            capacity = (_UTC_STOP - self.clock.start - timedelta(microseconds=1)) // step + 1

            if horizon > capacity:
                raise ValueError("scenario timestamps would exceed the supported UTC range")

        elif type(self.clock) is SessionClockSpec:
            if horizon > self.clock.BarCapacity():
                raise ValueError("scenario horizon exceeds the session clock's bar capacity")

        else:
            raise ValueError("clock must be a RegularClockSpec or SessionClockSpec")

        self._ValidateEvents(horizon, mode_is_target)
        object.__setattr__(self, "horizon", horizon)
        object.__setattr__(self, "initial_price", price)

    def PhaseIntervals(self) -> tuple[tuple[int, int], ...]:
        """Return the ordered, half-open, zero-based bar intervals."""

        return tuple(pairwise(accumulate((phase.bars for phase in self.phases), initial=0)))

    def ToDict(self) -> dict[str, Any]:
        """Return a detached JSON-compatible scenario configuration."""

        values = asdict(self)
        values["phases"] = list(values["phases"])
        values["events"] = list(values["events"])
        clock = values["clock"]

        if self.instrument_id is None:
            values.pop("instrument_id")

            for phase in values["phases"]:
                phase.pop("waves")

        if isinstance(self.clock, RegularClockSpec):
            clock["start"] = self.clock.start.isoformat()

        else:
            clock["windows"] = [{"start": window.start.isoformat(), "end": window.end.isoformat()}
                                for window in self.clock.windows]

        return values

    @classmethod
    def FromDict(cls, configuration: Mapping[str, Any]) -> "ScenarioSpec":
        """Read a tagged scenario configuration and validate its explicit inputs."""

        values = _ConfigFields(configuration, "scenario", required={"kind", "version", "phases"},
                               optional={"clock", "seed", "initial_price", "horizon", "events", "instrument_id"})

        if values["kind"] != "scenario" or type(values["version"]) is not int or values["version"] != 1:
            raise ValueError("unsupported scenario kind or version")

        phases = []

        for number, phase in enumerate(_ConfigSequence(values["phases"], "phases"), start=1):
            phase_values = _ConfigFields(phase, f"phase {number}", required={"bars"},
                                         optional={"target_fraction", "drift_log_return_per_bar", "waves"})

            if "waves" in phase_values:
                options = _ConfigFields(phase_values["waves"], f"phase {number} waves", required=set(),
                                        optional={parameter.name for parameter in fields(WaveParameters)})
                phase_values["waves"] = WaveParameters(**options)

            phases.append(PhaseSpec(**phase_values))

        values["phases"] = tuple(phases)

        if "clock" in values:
            values["clock"] = _ClockFromDict(values["clock"])

        if "events" in values:
            events = _ConfigSequence(values["events"], "events")
            values["events"] = tuple(
                EventSpec(**_ConfigFields(event, f"event {number}", required={"kind", "start_bar", "value"},
                                          optional={"bars"}))
                for number, event in enumerate(events, start=1)
            )

        return cls(**values)

    def _ValidateEvents(self, horizon: int, mode_is_target: bool) -> None:
        """Reject events incompatible with the phase mode or with other events."""

        if not isinstance(self.events, tuple) or any(type(event) is not EventSpec for event in self.events):
            raise ValueError("scenario events must be a tuple of EventSpec values")

        if mode_is_target and self.events:
            raise ValueError("scenario events require drift phases")

        ends_by_kind = {}

        for event in sorted(self.events, key=lambda event: event.start_bar):
            stop = event.EndBar()

            if stop > horizon:
                raise ValueError("event interval exceeds the scenario horizon")

            if event.start_bar < ends_by_kind.get(event.kind, 0):
                raise ValueError(f"overlapping {event.kind} events are incompatible")

            ends_by_kind[event.kind] = stop
