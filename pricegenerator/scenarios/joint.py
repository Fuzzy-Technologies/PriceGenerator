"""Experimental shared-factor simulation of synchronized synthetic return pairs."""

from dataclasses import asdict, dataclass, field
from hashlib import sha256
from itertools import pairwise
import math
from statistics import NormalDist
from struct import pack
from typing import Literal

import numpy as np

from pricegenerator.analysis import _Correlation
from pricegenerator.monte_carlo import DerivePathSeed, SEED_DERIVATION
from pricegenerator.scenario import Environment
from pricegenerator.scenarios.clock import CalendarFingerprint, ScenarioClock
from pricegenerator.scenarios.evaluation_protocol import EvaluationProtocol


@dataclass(frozen=True, slots=True, kw_only=True)
class JointInstrument:
    """Declare one instrument's stable identifier, schedule and Gaussian log returns."""

    instrument_id: str
    clock: ScenarioClock
    drift: float = 0.0
    volatility: float = .01

    def __post_init__(self) -> None:
        """Reject unnamed, invalid or zero-variance instrument inputs."""

        identifier = self.instrument_id

        if (not isinstance(identifier, str) or not identifier or identifier != identifier.strip()
                or not identifier.isprintable()):
            raise ValueError("instrument_id must be a nonempty stable printable identifier")

        if not isinstance(self.clock, ScenarioClock):
            raise TypeError("joint instruments require an explicit ScenarioClock")

        if type(self.drift) not in (int, float) or not -math.inf < self.drift < math.inf:
            raise ValueError("drift must be a finite log return")

        if type(self.volatility) not in (int, float) or not 0 < self.volatility < math.inf:
            raise ValueError("volatility must be strictly positive and finite")


@dataclass(frozen=True, slots=True)
class InstrumentDesign:
    """Identify an instrument's model inputs and exact return intervals."""

    instrument_id: str
    calendar_fingerprint: str
    intervals_utc_ns: tuple[tuple[int, int], ...]
    drift: float
    volatility: float
    factor_loading: float
    expected_quantiles: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class InstrumentRun:
    """Keep ordered synthetic returns and their marginal diagnostics."""

    instrument_id: str
    mean: float
    population_stddev: float
    quantiles: tuple[float, ...]
    fingerprint: str
    log_returns: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class JointRun:
    """Keep both instrument paths and their synchronized Pearson correlation."""

    seed: int
    realized_correlation: float
    target_error: float
    paths: tuple[InstrumentRun, InstrumentRun]


@dataclass(frozen=True, slots=True)
class JointEvidence:
    """Record all preregistered simulations and the exact matched intervals."""

    protocol_fingerprint: str
    target_correlation: float
    minimum_pairs: int
    instruments: tuple[InstrumentDesign, InstrumentDesign]
    paired_intervals_utc_ns: tuple[tuple[int, int], ...]
    quantile_levels: tuple[float, ...]
    realized_correlation_quantiles: tuple[float, ...]
    target_error_quantiles: tuple[float, ...]
    runs: tuple[JointRun, ...]
    environment: tuple[tuple[str, str], ...]
    schema_version: Literal[1] = field(default=1, init=False)
    model: Literal["joint_gaussian_factor_returns_v1"] = field(default="joint_gaussian_factor_returns_v1", init=False)
    factor_stream: str = field(default=f"numpy.PCG64/{SEED_DERIVATION}/path-index-0", init=False)
    residual_stream: str = field(default=f"numpy.PCG64/{SEED_DERIVATION}/instrument-id-sha256-path-index", init=False)
    scope: Literal["experimental_joint_simulation"] = field(default="experimental_joint_simulation", init=False)

    def ToDict(self) -> dict:
        """Return detached JSON-compatible simulation and replay evidence."""

        return asdict(self)


def _ResidualIndex(identifier: str) -> int:
    """Assign a stable residual lane distinct from factor lane zero."""

    digest = sha256(b"pricegenerator-joint-residual-v1\x00" + identifier.encode("utf-8")).digest()

    return int.from_bytes(digest, "big") + 1


def _Quantiles(values, protocol: EvaluationProtocol) -> tuple[float, ...]:
    """Use the declared linear seed or marginal quantiles."""

    return tuple(map(float, np.quantile(values, protocol.path_quantiles, method=protocol.quantile_method)))


def _Fingerprint(design: InstrumentDesign, values: np.ndarray) -> str:
    """Identify a seeded instrument path by its identity, timestamps and exact returns."""

    digest = sha256(b"pricegenerator-joint-gaussian-factor-returns-v1\x00" + design.instrument_id.encode("utf-8") + b"\x00")

    for (start, stop), value in zip(design.intervals_utc_ns, values, strict=True):
        digest.update(pack("<qqd", start, stop, value))

    return digest.hexdigest()


def EvaluateJointPair(
    instruments: tuple[JointInstrument, JointInstrument], protocol: EvaluationProtocol, *,
    target_correlation: float, minimum_pairs: int = 30,
) -> JointEvidence:
    """Simulate both instruments from one shared factor and separately seeded residuals.

    Factor draws belong to exact UTC intervals in the sorted union of both
    calendars. A shared endpoint alone cannot pair returns. The first stable
    identifier takes the positive loading and the other takes the target sign.
    """

    if (not isinstance(instruments, tuple) or len(instruments) != 2
            or any(not isinstance(item, JointInstrument) for item in instruments)):
        raise ValueError("expected exactly two joint instrument specifications")

    if not isinstance(protocol, EvaluationProtocol):
        raise TypeError("joint evaluation requires the preregistered EvaluationProtocol")

    if instruments[0].instrument_id == instruments[1].instrument_id:
        raise ValueError("joint instruments must have distinct stable identifiers")

    if instruments[0].clock.clock.timeframe_seconds != instruments[1].clock.clock.timeframe_seconds:
        raise ValueError("joint instruments must use the same bar duration")

    if type(target_correlation) not in (int, float) or not -1 <= target_correlation <= 1:
        raise ValueError("target_correlation must lie between minus one and one")

    if type(minimum_pairs) is not int or minimum_pairs < 2:
        raise ValueError("minimum_pairs must be an integer of at least two")

    ordered = tuple(sorted(instruments, key=lambda item: item.instrument_id))
    loading = math.sqrt(abs(target_correlation))
    residual = math.sqrt(1 - abs(target_correlation))
    standard = NormalDist()
    designs = []

    for instrument, factor_loading in zip(ordered, (loading, math.copysign(loading, target_correlation)), strict=True):
        times = instrument.clock.Range(0, instrument.clock.horizon).asi8
        intervals = tuple(pairwise(map(int, times)))
        expected = tuple(instrument.drift + instrument.volatility * standard.inv_cdf(level)
                         for level in protocol.path_quantiles)

        if not all(map(math.isfinite, expected)):
            raise ValueError(f"{instrument.instrument_id} has unrepresentable marginal quantiles")

        designs.append(InstrumentDesign(
            instrument.instrument_id, CalendarFingerprint(instrument.clock.clock), intervals,
            float(instrument.drift), float(instrument.volatility), factor_loading, expected,
        ))

    intervals = tuple(design.intervals_utc_ns for design in designs)
    sets = tuple(set(windows) for windows in intervals)
    common = tuple(sorted(sets[0] & sets[1]))

    if len(common) < minimum_pairs:
        raise ValueError(f"requires at least {minimum_pairs} synchronized consecutive return intervals")

    union = {window: index for index, window in enumerate(sorted(sets[0] | sets[1]))}
    indices = tuple(np.array([union[window] for window in windows], dtype=np.intp) for windows in intervals)
    offsets = tuple({window: index for index, window in enumerate(windows)} for windows in intervals)
    paired_positions = tuple(np.array([lookup[window] for window in common], dtype=np.intp) for lookup in offsets)
    lanes = tuple(_ResidualIndex(design.instrument_id) for design in designs)
    runs = []

    for seed in protocol.seeds:
        factor_rng = np.random.Generator(np.random.PCG64(DerivePathSeed(seed, 0)))
        factor = factor_rng.standard_normal(len(union))
        paths, paired = [], []

        for design, position, matched, lane in zip(designs, indices, paired_positions, lanes, strict=True):
            residual_rng = np.random.Generator(np.random.PCG64(DerivePathSeed(seed, lane)))
            noise = residual_rng.standard_normal(len(position))

            with np.errstate(over="ignore", invalid="ignore"):
                values = design.drift + design.volatility * (design.factor_loading * factor[position] + residual * noise)

            if not np.isfinite(values).all():
                raise ValueError(f"{design.instrument_id} generated a return outside the finite domain")

            scale = float(np.max(np.abs(values))) or 1.0
            normalized = values / scale
            paths.append(InstrumentRun(
                design.instrument_id, float(np.mean(normalized)) * scale, float(np.std(normalized)) * scale,
                _Quantiles(values, protocol), _Fingerprint(design, values), tuple(map(float, values)),
            ))
            paired.append(values[matched])

        achieved = _Correlation(*paired).value

        if achieved is None:
            raise ValueError(f"joint returns for seed {seed} have undefined synchronized correlation")

        runs.append(JointRun(seed, achieved, achieved - target_correlation, (paths[0], paths[1])))

    return JointEvidence(
        protocol.Fingerprint(), float(target_correlation), minimum_pairs, (designs[0], designs[1]), common,
        protocol.path_quantiles, _Quantiles([run.realized_correlation for run in runs], protocol),
        _Quantiles([run.target_error for run in runs], protocol), tuple(runs), tuple(sorted(Environment().items())),
    )


def ReplayJointPair(evidence: JointEvidence, instruments: tuple[JointInstrument, JointInstrument],
                    protocol: EvaluationProtocol) -> JointEvidence:
    """Rebuild the recorded pair and verify model inputs, seeds and all outputs."""

    if not isinstance(evidence, JointEvidence) or evidence.protocol_fingerprint != protocol.Fingerprint():
        raise ValueError("joint replay requires the frozen protocol and recorded evidence")

    replayed = EvaluateJointPair(
        instruments, protocol, target_correlation=evidence.target_correlation, minimum_pairs=evidence.minimum_pairs,
    )

    if replayed != evidence:
        raise ValueError("joint replay evidence does not match the recorded calendars, streams or returns")

    return replayed
