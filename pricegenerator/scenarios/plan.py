"""Compile validated scenario inputs into a canonical execution plan."""

from dataclasses import dataclass, field, replace
import hashlib
import json
from typing import Any

from pricegenerator.rng import WAVES_DRAW_SCHEME, WAVES_RNG_ID
from pricegenerator.scenarios.spec import (
    DEFAULT_WAVE_PARAMETERS, EventSpec, RegularClockSpec, ScenarioSpec, SessionClockSpec, WaveParameters,
)


_SCRIPTED_IDENTITY = ("scripted_v1", 1, "none", "none")
_WAVES_IDENTITY = ("waves_v1", 1, WAVES_RNG_ID, WAVES_DRAW_SCHEME)


def _CanonicalBytes(values: dict) -> bytes:
    """Use a deterministic JSON encoding for effective scenario inputs."""

    return json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


@dataclass(frozen=True, slots=True)
class PlannedPhase:
    """Bind phase controls to a half-open interval of bar ordinals."""

    start_bar: int
    end_bar: int
    target_fraction: float | None
    drift_log_return_per_bar: float | None
    waves: WaveParameters | None = None

    def __post_init__(self) -> None:
        """Bind the v1 default controls when a drift phase omits them."""

        if self.drift_log_return_per_bar is not None and self.waves is None:
            object.__setattr__(self, "waves", DEFAULT_WAVE_PARAMETERS)


@dataclass(frozen=True, slots=True)
class ScenarioPlan:
    """Pin all execution inputs and their identity from one validated configuration."""

    configuration: ScenarioSpec = field(repr=False)
    phases: tuple[PlannedPhase, ...] = field(init=False)
    events: tuple[EventSpec, ...] = field(init=False)
    clock: RegularClockSpec | SessionClockSpec = field(init=False)
    horizon: int = field(init=False)
    seed: int = field(init=False)
    initial_price: float = field(init=False)
    instrument_id: str | None = field(init=False)
    model: str = field(init=False)
    model_version: int = field(init=False)
    rng: str = field(init=False)
    draw_scheme: str = field(init=False)
    fingerprint: str = field(init=False)

    def __post_init__(self) -> None:
        """Derive immutable execution fields and fingerprint from the same inputs."""

        if type(self.configuration) is not ScenarioSpec:
            raise TypeError("ScenarioPlan requires a ScenarioSpec")

        events = tuple(sorted(self.configuration.events, key=lambda event: (event.start_bar, event.kind)))
        configuration = replace(self.configuration, events=events)
        phases = tuple(
            PlannedPhase(start, stop, phase.target_fraction, phase.drift_log_return_per_bar, phase.waves)
            for (start, stop), phase in zip(configuration.PhaseIntervals(), configuration.phases, strict=True)
        )
        identity = _SCRIPTED_IDENTITY if phases[0].target_fraction is not None else _WAVES_IDENTITY
        model, model_version, rng, draw_scheme = identity
        object.__setattr__(self, "configuration", configuration)
        object.__setattr__(self, "phases", phases)
        object.__setattr__(self, "events", events)
        object.__setattr__(self, "clock", configuration.clock)
        object.__setattr__(self, "horizon", configuration.horizon)
        object.__setattr__(self, "seed", configuration.seed)
        object.__setattr__(self, "initial_price", configuration.initial_price)
        object.__setattr__(self, "instrument_id", configuration.instrument_id)
        object.__setattr__(self, "model", model)
        object.__setattr__(self, "model_version", model_version)
        object.__setattr__(self, "rng", rng)
        object.__setattr__(self, "draw_scheme", draw_scheme)
        digest = hashlib.sha256(b"pricegenerator-scenario-plan-v1\n" + _CanonicalBytes(self.ToDict())).hexdigest()
        object.__setattr__(self, "fingerprint", digest)

    def ToDict(self) -> dict[str, Any]:
        """Return the complete effective plan identity as detached JSON values."""

        plan = {"kind": "scenario_plan", "version": 1, "model": self.model, "model_version": self.model_version,
                "rng": self.rng, "draw_scheme": self.draw_scheme, "configuration": self.configuration.ToDict()}

        if self.events:
            from pricegenerator.scenarios.clock import ScenarioClock

            clock = ScenarioClock(self.clock, self.horizon)
            plan["event_intervals"] = [
                {"kind": event.kind, "start_bar": event.start_bar, "end_bar": event.EndBar(),
                 "at": clock.Instant(event.start_bar).isoformat(),
                 "expires_at": clock.Instant(event.EndBar()).isoformat() if event.EndBar() < self.horizon else None}
                for event in self.events
            ]

        return plan


def CompileScenario(spec: ScenarioSpec) -> ScenarioPlan:
    """Resolve a validated scenario into immutable execution inputs."""

    return ScenarioPlan(spec)
