"""Experimental one-factor OHLCV basket with one explicit shared UTC schedule.

Each observation represents one scheduled candle. Its body log return is
also the close-to-close return after the first candle because adjacent prices
are continuous across session closures. The schedule never fills closed hours.

Signed loadings in [-1, 1] define a feasible correlation matrix with unit
diagonal and off-diagonal loading products. Same-sign exposures co-move,
opposite signs move against each other, and zero exposure is independent in
the baseline model. Three nonzero pair correlations cannot all be negative.
The model has fixed relative wicks and constant volume per instrument.
"""

from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from hashlib import sha256
from itertools import combinations
import math
from typing import Literal

import numpy as np
import pandas as pd

from pricegenerator.market_data import OHLCV_COLUMNS, ValidateOHLCV
from pricegenerator.monte_carlo import DerivePathSeed, SEED_DERIVATION
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.spec import RegularClockSpec, SessionClockSpec, SessionWindow, _Finite, _Integer


MODEL = "experimental_gaussian_basket_ohlcv_v1"
STREAM_SCHEME = f"numpy.PCG64/{SEED_DERIVATION}/basket-factor-and-instrument-v1"


@dataclass(frozen=True, slots=True, kw_only=True)
class BasketInstrument:
    """Define one instrument's exposure, marginal log return and candle geometry."""

    instrument_id: str
    loading: float
    drift: float = 0.0
    volatility: float = .012
    initial_price: float = 100.0
    wick_log_span: float = .002
    volume: float = 1000.0

    def __post_init__(self) -> None:
        """Reject unnamed, infeasible or degenerate instrument definitions."""

        identifier = self.instrument_id

        if not isinstance(identifier, str) or not identifier or identifier != identifier.strip() or not identifier.isprintable():
            raise ValueError("instrument_id must be a nonempty stable printable identifier")

        for name in ("loading", "drift", "volatility", "initial_price", "wick_log_span", "volume"):
            object.__setattr__(self, name, _Finite(getattr(self, name), name))

        if not -1 <= self.loading <= 1:
            raise ValueError("factor loading must be in [-1, 1]")

        if self.volatility <= 0 or self.initial_price <= 0:
            raise ValueError("volatility and initial_price must be strictly positive")

        if not 0 <= self.wick_log_span <= 2 or self.volume < 0:
            raise ValueError("wick_log_span must be in [0, 2] and volume must be nonnegative")


@dataclass(frozen=True, slots=True, kw_only=True)
class BasketEvent:
    """Shift the market factor or one instrument's body log return over a bar range."""

    kind: Literal["market_factor", "instrument_return"]
    start_bar: int
    shift: float
    bars: int = 1
    instrument_id: str | None = None

    def __post_init__(self) -> None:
        """Require one unambiguous placement and a finite signed shift."""

        _Integer(self.start_bar, "event start_bar", 0)
        _Integer(self.bars, "event bars", 1)
        object.__setattr__(self, "shift", _Finite(self.shift, "event shift"))

        if self.kind == "market_factor" and self.instrument_id is None:
            return

        if self.kind == "instrument_return" and isinstance(self.instrument_id, str) and self.instrument_id:
            return

        raise ValueError("market events are shared and instrument events require exactly one instrument ID")

    def EndBar(self) -> int:
        """Return the exclusive expiry in shared UTC bar ordinals."""

        return self.start_bar + self.bars


@dataclass(frozen=True, slots=True, kw_only=True)
class BasketSpec:
    """Preregister an experimental basket on one non-overlapping UTC clock.

    Baseline body log returns have marginal drift and volatility per bar.
    Their pairwise population correlations are loading products. A market
    event shifts the shared factor in standard-normal units, while an
    instrument event adds a log-return shift only to its named candle bodies.
    Events keep all factor and residual draw ordinals unchanged.
    """

    instruments: tuple[BasketInstrument, ...]
    clock: ScenarioClock
    seed: int = 0
    events: tuple[BasketEvent, ...] = ()
    version: Literal[1] = field(default=1, init=False)

    def __post_init__(self) -> None:
        """Canonicalize IDs and event ordering without changing model inputs."""

        if (not isinstance(self.instruments, tuple) or len(self.instruments) < 3
                or any(type(instrument) is not BasketInstrument for instrument in self.instruments)):
            raise ValueError("an experimental basket needs at least three instrument specifications")

        if type(self.clock) is not ScenarioClock:
            raise TypeError("basket instruments must share one validated UTC ScenarioClock")

        if type(self.seed) is not int:
            raise ValueError("basket seed must be an integer")

        identifiers = {instrument.instrument_id for instrument in self.instruments}

        if len(identifiers) != len(self.instruments):
            raise ValueError("basket instrument IDs must be distinct")

        if not isinstance(self.events, tuple) or any(type(event) is not BasketEvent for event in self.events):
            raise ValueError("events must be a tuple of BasketEvent values")

        events = tuple(sorted(self.events, key=lambda event: (event.start_bar, event.instrument_id or "")))
        expiry = {}

        for event in events:
            if event.instrument_id is not None and event.instrument_id not in identifiers:
                raise ValueError("instrument event targets an unknown ID")

            end = event.EndBar()

            if end > self.clock.horizon:
                raise ValueError("event interval exceeds the shared basket horizon")

            if event.start_bar < expiry.get(event.instrument_id, 0):
                raise ValueError("event intervals overlap for the same target")

            expiry[event.instrument_id] = end

        object.__setattr__(self, "instruments", tuple(sorted(self.instruments, key=lambda item: item.instrument_id)))
        object.__setattr__(self, "events", events)

    def ToDict(self) -> dict:
        """Serialize effective inputs in stable order for a common replay manifest."""

        return {
            "kind": "experimental_joint_basket", "version": self.version, "model": MODEL, "seed": self.seed,
            "instruments": [asdict(item) for item in self.instruments], "events": [asdict(event) for event in self.events],
            "horizon": self.clock.horizon, "clock": _ClockRecord(self.clock),
        }

    @classmethod
    def FromDict(cls, record: Mapping) -> "BasketSpec":
        """Parse the versioned basket schema with an explicit shared clock."""

        fields = {"kind", "version", "model", "seed", "instruments", "events", "horizon", "clock"}

        if (not isinstance(record, Mapping) or set(record) != fields
                or record["kind"] != "experimental_joint_basket" or type(record["version"]) is not int
                or record["version"] != 1 or record["model"] != MODEL):
            raise ValueError("unsupported or incomplete experimental basket specification")

        try:
            instruments = tuple(BasketInstrument(**item) for item in record["instruments"])
            events = tuple(BasketEvent(**item) for item in record["events"])
            clock = _ReadClock(record["clock"], record["horizon"])

        except (TypeError, KeyError) as error:
            raise ValueError("invalid experimental basket input structure") from error

        return cls(instruments=instruments, events=events, clock=clock, seed=record["seed"])


def _ClockRecord(clock: ScenarioClock) -> dict:
    """Keep regular or resolved session timing available for replay."""

    timing = clock.clock
    record = {"kind": timing.kind, "timeframe_seconds": timing.timeframe_seconds}

    if isinstance(timing, RegularClockSpec):
        record["start"] = timing.start.isoformat()

    else:
        record["windows"] = [[window.start.isoformat(), window.end.isoformat()] for window in timing.windows]

    return record


def _ReadClock(record: Mapping, horizon: int) -> ScenarioClock:
    """Validate a serialized UTC schedule without inferring closures."""

    if not isinstance(record, Mapping):
        raise ValueError("basket clock must declare regular timing or session windows")

    if record.get("kind") == "regular" and set(record) == {"kind", "start", "timeframe_seconds"}:
        clock = RegularClockSpec(datetime.fromisoformat(record["start"]), record["timeframe_seconds"])

    elif record.get("kind") == "session" and set(record) == {"kind", "windows", "timeframe_seconds"}:
        windows = tuple(SessionWindow(datetime.fromisoformat(start), datetime.fromisoformat(end))
                        for start, end in record["windows"])
        clock = SessionClockSpec(windows, record["timeframe_seconds"])

    else:
        raise ValueError("unsupported or incomplete basket clock")

    return ScenarioClock(clock, horizon)


def TargetCorrelations(spec: BasketSpec) -> dict[tuple[str, str], float]:
    """Return one-factor population correlations for all distinct ID pairs."""

    return {(first.instrument_id, second.instrument_id): first.loading * second.loading
            for first, second in combinations(spec.instruments, 2)}


def RequireTargetCorrelations(spec: BasketSpec, requested: Mapping[tuple[str, str], float]) -> None:
    """Check all requested pairwise correlations against the declared factor loadings."""

    if not isinstance(requested, Mapping):
        raise TypeError("requested correlations must map unordered pairs to targets")

    expected = TargetCorrelations(spec)
    observed = {}

    for pair, value in requested.items():
        if not isinstance(pair, tuple) or len(pair) != 2 or any(not isinstance(identifier, str) for identifier in pair):
            raise ValueError("each correlation requires a pair of instrument IDs")

        key = tuple(sorted(pair))

        if key in observed or key not in expected:
            raise ValueError("correlation contains a duplicate or unknown instrument pair")

        target = _Finite(value, "target correlation")

        if not -1 <= target <= 1 or not math.isclose(target, expected[key], rel_tol=0, abs_tol=1e-12):
            raise ValueError(f"target correlation for {key} is infeasible under the declared factor loadings")

        observed[key] = target

    if observed.keys() != expected.keys():
        raise ValueError("target correlations must cover every instrument pair")


def StreamSeeds(spec: BasketSpec) -> tuple[int, dict[str, int]]:
    """Identify factor and stable instrument residual streams independent of caller order."""

    lanes = {
        instrument.instrument_id: int.from_bytes(
            sha256(b"pricegenerator-basket-residual-v1\x00" + instrument.instrument_id.encode("utf-8")).digest(), "big",
        ) + 1
        for instrument in spec.instruments
    }

    return DerivePathSeed(spec.seed, 0), {identifier: DerivePathSeed(spec.seed, lane) for identifier, lane in lanes.items()}


def _Shifts(events: tuple[BasketEvent, ...], start: int, stop: int) -> np.ndarray:
    """Apply validated, non-overlapping event windows to a single batch."""

    values = np.zeros(stop - start, dtype=np.float64)

    for event in events:
        left, right = max(event.start_bar, start), min(event.EndBar(), stop)

        if left < right:
            values[left - start:right - start] = event.shift

    return values


def _Rows(instrument: BasketInstrument, moves: np.ndarray, previous: float, log_price: float,
          offset: int) -> tuple[np.ndarray, float, float]:
    """Carry one instrument's exact price state across event and chunk boundaries."""

    rows = np.empty((len(moves), 5), dtype=np.float64)
    wick = math.exp(instrument.wick_log_span)

    for index, move in enumerate(moves):
        log_price += float(move)

        try:
            closing = previous if move == 0 else math.exp(log_price)

        except OverflowError as error:
            raise ValueError(f"{instrument.instrument_id} price is outside the finite domain at bar {offset + index}") from error

        high, low = max(previous, closing) * wick, min(previous, closing) / wick

        if low <= 0 or not math.isfinite(high) or not math.isfinite(closing):
            raise ValueError(f"{instrument.instrument_id} price is outside the finite domain at bar {offset + index}")

        rows[index] = (previous, high, low, closing, instrument.volume)
        previous = closing

    return rows, previous, log_price


def GenerateBasketChunks(spec: BasketSpec, *, chunk_size: int = 10_000) -> Iterator[dict[str, pd.DataFrame]]:
    """Emit one canonical OHLCV chunk for each instrument on the same UTC bars."""

    if not isinstance(spec, BasketSpec):
        raise TypeError("expected an experimental BasketSpec")

    _Integer(chunk_size, "chunk_size", 1)
    factor_seed, seeds = StreamSeeds(spec)
    shared = np.random.Generator(np.random.PCG64(factor_seed))
    residual = {identifier: np.random.Generator(np.random.PCG64(seed)) for identifier, seed in seeds.items()}
    states = {item.instrument_id: (item.initial_price, math.log(item.initial_price)) for item in spec.instruments}
    events = {target: tuple(event for event in spec.events if event.instrument_id == target)
              for target in (None, *states)}
    horizon = spec.clock.horizon

    for start in range(0, horizon, chunk_size):
        stop = min(start + chunk_size, horizon)
        timestamps = spec.clock.Range(start, stop)
        factor = shared.standard_normal(stop - start) + _Shifts(events[None], start, stop)
        batch = {}

        for instrument in spec.instruments:
            identifier = instrument.instrument_id
            noise = residual[identifier].standard_normal(stop - start)

            with np.errstate(over="ignore", invalid="ignore"):
                driver = instrument.loading * factor + math.sqrt(1 - instrument.loading ** 2) * noise
                moves = instrument.drift + instrument.volatility * driver + _Shifts(events[identifier], start, stop)

            rows, previous, log_price = _Rows(instrument, moves, *states[identifier], start)
            states[identifier] = previous, log_price
            frame = pd.DataFrame(rows, columns=OHLCV_COLUMNS[1:])
            frame.insert(0, "datetime", timestamps)
            batch[identifier] = ValidateOHLCV(frame)

        yield batch


def ValidateBasketFrames(spec: BasketSpec, frames: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Verify one canonical series per instrument and reject a missing expected UTC bar."""

    if not isinstance(frames, Mapping) or set(frames) != {item.instrument_id for item in spec.instruments}:
        raise ValueError("basket frames must match all declared instrument IDs")

    result = {}

    for instrument in spec.instruments:
        identifier = instrument.instrument_id
        canonical = ValidateOHLCV(frames[identifier])

        if len(canonical) != spec.clock.horizon:
            raise ValueError(f"{identifier} does not contain every expected UTC bar")

        spec.clock.CheckTimestamps(pd.DatetimeIndex(canonical["datetime"]))

        if canonical["low"].le(0).any():
            raise ValueError(f"{identifier} contains a nonpositive research price")

        result[identifier] = canonical

    return result
