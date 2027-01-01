"""Experimental reference-conditioned return paths and reproducible evidence."""

from dataclasses import asdict, dataclass, field
from hashlib import sha256
from itertools import pairwise
import math
from struct import pack
from typing import Literal

import numpy as np

from pricegenerator.analysis import _Correlation
from pricegenerator.monte_carlo import DerivePathSeed, SEED_DERIVATION
from pricegenerator.scenario import Environment
from pricegenerator.scenarios.clock import CalendarFingerprint, ScenarioClock
from pricegenerator.scenarios.evaluation_protocol import EvaluationProtocol
from pricegenerator.scenarios.history import ReferenceHistory


@dataclass(frozen=True, slots=True)
class ReturnMarginals:
    """Summarize synthetic or observed log returns in the same units."""

    mean: float
    population_stddev: float
    quantiles: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ConditionalRun:
    """Retain the chronological values and achieved correlation for one seed."""

    seed: int
    realized_correlation: float
    target_error: float
    marginals: ReturnMarginals
    fingerprint: str
    returns: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ConditionalEvidence:
    """Persist the reference dependence, matched intervals and all seeded outcomes."""

    reference_sha256: str
    aligned_reference_fingerprint: str
    reference_calendar_fingerprint: str
    target_calendar_fingerprint: str
    protocol_fingerprint: str
    target_correlation: float
    minimum_pairs: int
    reference_interval_count: int
    target_interval_count: int
    interval_utc_ns: tuple[tuple[int, int], ...]
    reference_marginals: ReturnMarginals
    quantile_levels: tuple[float, ...]
    achieved_quantiles: tuple[float, ...]
    target_error_quantiles: tuple[float, ...]
    runs: tuple[ConditionalRun, ...]
    environment: tuple[tuple[str, str], ...]
    schema_version: Literal[1] = field(default=1, init=False)
    model: Literal["conditional_returns_v1"] = field(default="conditional_returns_v1", init=False)
    random_stream: str = field(default=f"numpy.PCG64/{SEED_DERIVATION}/path-index-0", init=False)
    dependence_scope: Literal["conditioned_on_observed_reference_returns"] = field(
        default="conditioned_on_observed_reference_returns", init=False,
    )
    eligible_for_independent_holdout: Literal[False] = field(default=False, init=False)

    def ToDict(self) -> dict:
        """Return detached standard JSON-compatible experiment evidence."""

        return asdict(self)


def _Returns(closing: np.ndarray) -> np.ndarray:
    """Keep distinct adjacent closes distinct even when their logs round equally."""

    before, after = closing[:-1], closing[1:]
    difference = after - before
    # Halving an odd subnormal price can round up. Compare the distance without halving.
    distance = np.abs(difference)
    nearby = (distance <= after) & (distance <= before - distance)

    with np.errstate(over="ignore", under="ignore"):
        ratio = after / before

    extreme = ~np.isfinite(ratio) | (ratio < np.finfo(float).tiny)
    result = np.empty_like(difference, dtype=float)
    ordinary = ~(nearby | extreme)
    result[ordinary] = np.log(ratio[ordinary])

    if np.any(extreme):
        # The exponent difference is exact even when the price ratio is out of range.
        top, top_power = np.frexp(after[extreme])
        bottom, bottom_power = np.frexp(before[extreme])
        mantissa, adjustment = np.frexp(top / bottom)
        result[extreme] = np.log(mantissa) + (top_power - bottom_power + adjustment) * np.log(2.0)

    result[nearby] = np.log1p(difference[nearby] / before[nearby])

    return result


def _Fingerprint(intervals: tuple[tuple[int, int], ...], returns: np.ndarray, domain: bytes) -> str:
    """Hash exact UTC interval endpoints and binary64 return values."""

    digest = sha256(domain)

    for (start, stop), value in zip(intervals, returns, strict=True):
        digest.update(pack("<qqd", start, stop, value))

    return digest.hexdigest()


def _Marginals(values: np.ndarray, protocol: EvaluationProtocol) -> ReturnMarginals:
    """Describe finite-sample location, scale and preregistered quantiles."""

    return ReturnMarginals(float(np.mean(values)), float(np.std(values)),
                           tuple(map(float, np.quantile(values, protocol.path_quantiles, method=protocol.quantile_method))))


def EvaluateConditional(
    reference: ReferenceHistory, protocol: EvaluationProtocol, *, target_clock: ScenarioClock | None = None,
    target_correlation: float = .7, minimum_pairs: int = 30,
) -> ConditionalEvidence:
    """Sample Gaussian residuals around aligned standardized reference returns.

    A pair is included only when its two UTC endpoints are consecutive in
    both schedules. The target sets the mixing coefficient. Realized Pearson
    correlations fluctuate across the fixed seeds without resampling winners.
    """

    if not isinstance(reference, ReferenceHistory) or not isinstance(protocol, EvaluationProtocol):
        raise TypeError("expected a fixed ReferenceHistory and preregistered EvaluationProtocol")

    if type(target_correlation) not in (int, float) or not -1 < target_correlation < 1:
        raise ValueError("target_correlation must lie strictly between minus one and one")

    if type(minimum_pairs) is not int or minimum_pairs < 2:
        raise ValueError("minimum_pairs must be an integer of at least two")

    original = reference.Frame()
    clock = target_clock if target_clock is not None else ScenarioClock(reference.clock, len(original))

    if not isinstance(clock, ScenarioClock) or clock.clock.timeframe_seconds != reference.clock.timeframe_seconds:
        raise ValueError("target clock must share the reference bar duration")

    original_times = original["datetime"].array.asi8
    target_times = clock.Range(0, clock.horizon).asi8
    available = dict(zip(pairwise(map(int, original_times)), _Returns(original["close"].to_numpy()), strict=True))
    intervals = tuple(pair for pair in pairwise(map(int, target_times)) if pair in available)

    if len(intervals) < minimum_pairs:
        raise ValueError(f"requires at least {minimum_pairs} aligned consecutive return intervals")

    aligned = np.fromiter((available[pair] for pair in intervals), dtype=np.float64, count=len(intervals))
    reference_summary = _Marginals(aligned, protocol)
    center, scale = reference_summary.mean, reference_summary.population_stddev

    if scale == 0 or np.all(aligned == aligned[0]):
        raise ValueError("aligned reference returns have zero variance")

    standardized = (aligned - center) / scale
    noise_scale = math.sqrt(1 - target_correlation ** 2)
    runs = []

    for seed in protocol.seeds:
        generator = np.random.Generator(np.random.PCG64(DerivePathSeed(seed, 0)))
        residuals = generator.standard_normal(len(aligned))
        values = center + scale * (target_correlation * standardized + noise_scale * residuals)
        achieved = _Correlation(aligned, values).value

        if achieved is None:
            raise ValueError(f"conditioned returns for seed {seed} have undefined correlation")

        runs.append(ConditionalRun(
            seed, achieved, achieved - target_correlation, _Marginals(values, protocol),
            _Fingerprint(intervals, values, b"pricegenerator-conditional-returns-v1\n"), tuple(map(float, values)),
        ))

    achieved = np.quantile([run.realized_correlation for run in runs], protocol.path_quantiles, method=protocol.quantile_method)
    errors = np.quantile([run.target_error for run in runs], protocol.path_quantiles, method=protocol.quantile_method)

    return ConditionalEvidence(
        reference.source_sha256, _Fingerprint(intervals, aligned, b"pricegenerator-aligned-reference-returns-v1\n"),
        reference.calendar_fingerprint, CalendarFingerprint(clock.clock), protocol.Fingerprint(), float(target_correlation),
        minimum_pairs, len(original_times) - 1, len(target_times) - 1, intervals, reference_summary,
        protocol.path_quantiles, tuple(map(float, achieved)), tuple(map(float, errors)), tuple(runs),
        tuple(sorted(Environment().items())),
    )


def ReplayConditional(
    evidence: ConditionalEvidence, reference: ReferenceHistory, protocol: EvaluationProtocol, *,
    target_clock: ScenarioClock | None = None,
) -> ConditionalEvidence:
    """Rebuild the exact paths only with the same reference, rules and calendar."""

    if not isinstance(evidence, ConditionalEvidence) or evidence.reference_sha256 != reference.source_sha256:
        raise ValueError("conditional replay requires the exact recorded reference")

    if evidence.protocol_fingerprint != protocol.Fingerprint():
        raise ValueError("conditional replay requires the frozen protocol")

    replayed = EvaluateConditional(
        reference, protocol, target_clock=target_clock, target_correlation=evidence.target_correlation,
        minimum_pairs=evidence.minimum_pairs,
    )

    if replayed != evidence:
        raise ValueError("conditional replay evidence does not match the recorded calendar, streams or returns")

    return replayed
