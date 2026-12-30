"""Measure the effect of scheduled interventions using common random numbers."""

from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import chain
from struct import Struct

from pricegenerator.models import DEFAULT_BATCH_SIZE, GenerateWavesBatches
from pricegenerator.scenarios.plan import ScenarioPlan
from pricegenerator.scenarios.spec import EventSpec


_OHLCV = Struct("<5d")


@dataclass(frozen=True, slots=True)
class StressComparison:
    """Describe two paths matched by ordinal, including their common innovation digest.

    Drawdowns are positive fractions from the running closing high, starting
    at the initial price. The difference is stressed minus baseline. Events
    use zero-based half-open intervals. Calendar differences are reported
    separately because moving a session changes timestamps by definition.
    """

    baseline_fingerprint: str
    stressed_fingerprint: str
    events: tuple[EventSpec, ...]
    clock_changed: bool
    innovation_sha256: str
    first_changed_bar: int | None
    baseline_drawdown: float
    stressed_drawdown: float

    @property
    def drawdown_difference(self) -> float:
        """Return the signed change in maximum drawdown."""

        return self.stressed_drawdown - self.baseline_drawdown


def CompareStress(
    baseline: ScenarioPlan,
    stressed: ScenarioPlan,
    *,
    baseline_chunk_size: int = DEFAULT_BATCH_SIZE,
    stressed_chunk_size: int = DEFAULT_BATCH_SIZE,
) -> StressComparison:
    """Compare two waves_v1 plans differing only by added events and session times.

    Verify the actual innovation streams even after the paths diverge.
    Require byte-identical OHLCV before the first non-neutral intervention.
    A neutral comparison checks the full path. Retain at most two batches.
    """

    if any(type(plan) is not ScenarioPlan or plan.model != "waves_v1" for plan in (baseline, stressed)):
        raise ValueError("CompareStress requires two waves_v1 plans")

    if replace(stressed.configuration, clock=baseline.clock, events=baseline.events) != baseline.configuration:
        raise ValueError("paired plans must agree on all inputs except the clock and added events")

    common = set(baseline.events)

    if not common.issubset(stressed.events):
        raise ValueError("stress must preserve baseline events")

    events = tuple(event for event in stressed.events if event not in common)
    boundary = min((event.start_bar for event in events
                    if event.value != (0 if event.kind == "opening_gap" else 1)), default=baseline.horizon)
    original, modified = sha256(), sha256()
    left = GenerateWavesBatches(baseline, batch_size=baseline_chunk_size, innovation_trace=original.update)
    right = GenerateWavesBatches(stressed, batch_size=stressed_chunk_size, innovation_trace=modified.update)
    paired = zip(chain.from_iterable(left), chain.from_iterable(right), strict=True)
    high_left = high_right = baseline.initial_price
    drawdown_left = drawdown_right = 0.0
    first_changed = None

    count = 0

    for bar, (before, after) in enumerate(paired):
        count += 1

        if first_changed is None and _OHLCV.pack(*before) != _OHLCV.pack(*after):
            if bar < boundary:
                raise RuntimeError(f"OHLCV diverged before an effective intervention at bar {bar}")

            first_changed = bar

        high_left = max(high_left, before[3])
        high_right = max(high_right, after[3])
        drawdown_left = max(drawdown_left, 1 - before[3] / high_left)
        drawdown_right = max(drawdown_right, 1 - after[3] / high_right)

    if count != baseline.horizon:
        raise RuntimeError(f"paired generation yielded {count} of {baseline.horizon} bars")

    if original.digest() != modified.digest():
        raise RuntimeError("paired innovation traces diverged")

    return StressComparison(baseline.fingerprint, stressed.fingerprint, events, baseline.clock != stressed.clock,
                            original.hexdigest(), first_changed, drawdown_left, drawdown_right)
