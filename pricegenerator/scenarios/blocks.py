"""Resample complete candle innovations from a separate training snapshot."""

from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re

import numpy as np
import pandas as pd

from pricegenerator._version import __version__
from pricegenerator.market_data import OHLCV_COLUMNS
from pricegenerator.monte_carlo import DerivePathSeed, SEED_DERIVATION
from pricegenerator.scenario import Environment, _NewFingerprint, _UpdateFingerprint
from pricegenerator.scenarios.clock import CalendarFingerprint, ClockSpec, ScenarioClock
from pricegenerator.scenarios.history import ConstantVolume, ReferenceHistory
from pricegenerator.scenarios.profile import ProfileTrainingWindow
from pricegenerator.scenarios.spec import _Finite, _Integer
from pricegenerator.streaming import WriteCSVChunks


def _Encode(value: object) -> str:
    """Compare exact standard JSON values, distinguishing booleans and integers."""

    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionBlockPlan:
    """Bind the block generator to training observations, calendar and path identity.

    Pass a training-only reference to BindSessionBlocks. No holdout row supplies
    the origin, the innovations or the activity distribution. To replay a custom
    target clock, the caller must supply that same calendar again.
    """

    seed: int
    path_index: int
    block_length: int
    horizon: int
    initial_price: float
    clock: ClockSpec
    reference_sha256: str
    training_fingerprint: str
    profile_fingerprint: str
    reference_calendar: str
    volume_policy: ConstantVolume | None

    def __post_init__(self) -> None:
        """Reject impossible generation settings before sampling any candle."""

        DerivePathSeed(self.seed, self.path_index)
        _Integer(self.block_length, "block_length", 1)
        ScenarioClock(self.clock, self.horizon)
        price = _Finite(self.initial_price, "initial_price")

        if price <= 0:
            raise ValueError("initial_price must be positive")

        if self.volume_policy is not None and type(self.volume_policy) is not ConstantVolume:
            raise ValueError("volume_policy requires a constant simulated volume with units")

        object.__setattr__(self, "initial_price", price)

    def ToDict(self) -> dict:
        """Describe this reference-bound configuration without embedding observations."""

        values = asdict(self)
        values["clock"] = CalendarFingerprint(self.clock)
        values.update(kind="session_blocks", version=1, model="session_blocks_v1",
                      rng="numpy.PCG64", seed_derivation=SEED_DERIVATION)

        return values


def BindSessionBlocks(
    training: ReferenceHistory, *, seed: int = 0, path_index: int = 0, block_length: int = 1,
    horizon: int | None = None, clock: ClockSpec | None = None, initial_price: float | None = None,
    volume_policy: ConstantVolume | None = None,
) -> SessionBlockPlan:
    """Select a training snapshot and default to its last close as path origin."""

    profile = ProfileTrainingWindow(training)
    frame = training.ToOHLCV(volume_policy=volume_policy)
    target_clock = training.clock if clock is None else clock

    if target_clock.timeframe_seconds != training.clock.timeframe_seconds:
        raise ValueError("source and target clocks must use the same bar duration")

    if type(block_length) is not int or not 1 <= block_length < len(frame):
        raise ValueError("block_length must fit the observed training transitions")

    if CalendarFingerprint(training.clock) != training.calendar_fingerprint:
        raise ValueError("the reference calendar fingerprint changed")

    ScenarioClock(training.clock, len(frame)).CheckTimestamps(pd.DatetimeIndex(frame["datetime"]))

    return SessionBlockPlan(
        seed=seed, path_index=path_index, block_length=block_length,
        horizon=len(frame) if horizon is None else horizon, clock=target_clock,
        initial_price=frame["close"].iat[-1] if initial_price is None else initial_price,
        reference_sha256=training.source_sha256, training_fingerprint=profile.training_fingerprint,
        profile_fingerprint=sha256(_Encode(profile.ToDict()).encode("ascii")).hexdigest(),
        reference_calendar=training.calendar_fingerprint, volume_policy=volume_policy,
    )


def LoadBlockPlan(
    values: Mapping, training: ReferenceHistory, *, clock: ClockSpec | None = None,
) -> SessionBlockPlan:
    """Require the exact reference, profile, calendars and registered model version."""

    if not isinstance(values, Mapping):
        raise ValueError("expected a session block configuration")

    try:
        policy = values["volume_policy"]
        plan = BindSessionBlocks(
            training, seed=values["seed"], path_index=values["path_index"], block_length=values["block_length"],
            horizon=values["horizon"], initial_price=values["initial_price"], clock=clock,
            volume_policy=None if policy is None else ConstantVolume(**policy),
        )

    except (KeyError, TypeError) as error:
        raise ValueError("incomplete or invalid session block configuration") from error

    if _Encode(dict(values)) != _Encode(plan.ToDict()):
        raise ValueError("session block reference, profile, calendar or model identity mismatch")

    return plan


def _Rescale(price: float, base: float, previous: float) -> float:
    """Transport a price without forming a potentially unrepresentable price ratio."""

    if base == previous:
        return price

    if price == base:
        return previous

    value, value_power = math.frexp(price)
    anchor, anchor_power = math.frexp(base)
    origin, origin_power = math.frexp(previous)

    try:
        return math.ldexp(origin * (value / anchor), origin_power + value_power - anchor_power)

    except OverflowError as error:
        raise ValueError("session block price outside the finite domain") from error


def GenerateBlockChunks(
    plan: SessionBlockPlan, training: ReferenceHistory, *, chunk_size: int = 10_000,
) -> Iterator[pd.DataFrame]:
    """Continue sampled blocks across chunks and restart at incompatible closures.

    Each source row after the first supplies a joint gap, body, wicks and
    activity observation. The target's first bar uses an ordinary transition
    if available. Later openings must match the source closure class exactly.
    """

    _Integer(chunk_size, "chunk_size", 1)
    LoadBlockPlan(plan.ToDict(), training, clock=plan.clock)
    frame = training.ToOHLCV(volume_policy=plan.volume_policy)
    times = frame["datetime"].array.asi8
    observations = frame[list(OHLCV_COLUMNS[1:])].to_numpy(dtype=np.float64)
    stride = plan.clock.timeframe_seconds * 1_000_000_000
    closed = np.fromiter((int(times[i]) - int(times[i - 1]) != stride for i in range(1, len(times))), dtype=bool)
    pools = (np.flatnonzero(~closed) + 1, np.flatnonzero(closed) + 1)
    stream = np.random.Generator(np.random.PCG64(DerivePathSeed(plan.seed, plan.path_index)))
    clock = ScenarioClock(plan.clock, plan.horizon)
    previous = plan.initial_price
    previous_time = None
    remaining = 0
    source = 0

    for start in range(0, plan.horizon, chunk_size):
        stop = min(start + chunk_size, plan.horizon)
        index = clock.Range(start, stop)
        result = np.empty((stop - start, 5), dtype=np.float64)

        for offset, timestamp in enumerate(index.asi8):
            opening = not len(pools[0]) if previous_time is None else int(timestamp) - previous_time != stride

            if not remaining or source == len(observations) or closed[source - 1] != opening:
                candidates = pools[int(opening)]

                if not len(candidates):
                    raise ValueError(f"training lacks a matching transition at target bar {start + offset}")

                source = int(candidates[stream.integers(len(candidates))])
                remaining = plan.block_length

            base = float(observations[source - 1, 3])
            candle = observations[source]

            for column in range(4):
                price = _Rescale(float(candle[column]), base, previous)

                if not math.isfinite(price) or price <= 0:
                    raise ValueError(f"session block price outside the finite domain at bar {start + offset}")

                result[offset, column] = price

            result[offset, 4] = candle[4]
            previous = float(result[offset, 3])
            previous_time = int(timestamp)
            source += 1
            remaining -= 1

        chunk = pd.DataFrame(result, columns=OHLCV_COLUMNS[1:])
        chunk.insert(0, "datetime", index)

        yield chunk


def _WriteBlocks(plan, training, destination, chunk_size, expected=None, progress=None):
    """Check output integrity while the previous CSV remains untouched."""

    digest = _NewFingerprint()

    def Checked():
        """Update the replay digest and notify progress for fully written chunks."""

        count = 0

        for chunk in GenerateBlockChunks(plan, training, chunk_size=chunk_size):
            _UpdateFingerprint(digest, chunk)

            yield chunk

            count += len(chunk)

            if progress is not None:
                progress(count, plan.horizon)

        if count != plan.horizon or (expected is not None and digest.hexdigest() != expected):
            raise ValueError("session block output fingerprint or row count mismatch")

    WriteCSVChunks(Checked(), destination, timeframe_seconds=None, allow_gaps=True)

    return digest.hexdigest()


def ExportBlocks(
    plan: SessionBlockPlan, training: ReferenceHistory, destination: str | Path, *, chunk_size: int = 10_000, progress=None,
) -> dict:
    """Write one path atomically and return its replay evidence."""

    values = plan.ToDict()
    manifest = {"kind": "session_blocks_run", "manifest_version": 1, "library_version": __version__,
                "environment": Environment(), "plan": values, "plan_fingerprint": sha256(_Encode(values).encode("ascii")).hexdigest()}
    manifest["output_fingerprint"] = _WriteBlocks(plan, training, destination, chunk_size, progress=progress)

    return manifest


def ReplayBlocks(
    manifest: Mapping, training: ReferenceHistory, destination: str | Path, *, clock: ClockSpec | None = None,
    chunk_size: int = 10_000, strict_environment: bool = True, progress=None,
) -> None:
    """Verify provenance, rebuild one training-bound path and check its exact digest."""

    fields = {"kind", "manifest_version", "library_version", "environment", "plan", "plan_fingerprint", "output_fingerprint"}

    if type(strict_environment) is not bool or not isinstance(manifest, Mapping) or set(manifest) != fields:
        raise ValueError("invalid session block manifest or replay policy")

    if (manifest["kind"] != "session_blocks_run" or type(manifest["manifest_version"]) is not int
            or manifest["manifest_version"] != 1 or manifest["library_version"] != __version__):
        raise ValueError("unsupported session block manifest version")

    runtime = Environment()
    recorded = manifest["environment"]

    if (not isinstance(recorded, Mapping) or set(recorded) != set(runtime)
            or not all(isinstance(value, str) for value in recorded.values()) or (strict_environment and recorded != runtime)):
        raise ValueError("session block replay environment mismatch")

    plan = LoadBlockPlan(manifest["plan"], training, clock=clock)
    expected = manifest["output_fingerprint"]

    if (manifest["plan_fingerprint"] != sha256(_Encode(plan.ToDict()).encode("ascii")).hexdigest()
            or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        raise ValueError("session block manifest integrity check failed")

    _WriteBlocks(plan, training, destination, chunk_size, expected=expected, progress=progress)
