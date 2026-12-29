"""Verify scenario normalization, immutable plans and strict run provenance."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, dataclass, replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from pricegenerator.scenarios import (
    CompileScenario,
    CreatePlanManifest,
    EventSpec,
    PhaseSpec,
    PlanFromManifest,
    PlannedPhase,
    RegularClockSpec,
    ScenarioSpec,
    SessionClockSpec,
    SessionWindow,
)


def _TargetPayload() -> dict:
    """Return editable v1 target inputs with only required fields and seed zero."""

    return {"kind": "scenario", "version": 1, "seed": 0, "phases": [
        {"bars": 50, "target_fraction": 0.08},
        {"bars": 100, "target_fraction": -0.06},
        {"bars": 150, "target_fraction": 0},
    ]}


def test_CompileCanonicalTargetsFromPythonAndJSON():
    """Pin the scripted model and defaults across equivalent input forms."""

    values = _TargetPayload()
    values["clock"] = {"kind": "regular", "start": "1999-12-31T19:00:00-05:00"}
    source = ScenarioSpec.FromDict(values)
    python = ScenarioSpec((PhaseSpec(50, target_fraction=0.08), PhaseSpec(100, target_fraction=-0.06),
                           PhaseSpec(150, target_fraction=-0.0)))
    plan = CompileScenario(source)

    assert plan == CompileScenario(python), "Equivalent UTC inputs produced different effective values"
    assert plan == CompileScenario(ScenarioSpec.FromDict(json.loads(json.dumps(source.ToDict())))), "JSON changed the plan"
    assert plan.phases == (PlannedPhase(0, 50, 0.08, None), PlannedPhase(50, 150, -0.06, None),
                           PlannedPhase(150, 300, 0.0, None)), "Phase boundaries or return units changed"
    assert (plan.model, plan.model_version, plan.rng, plan.draw_scheme) == ("scripted_v1", 1, "none", "none"), "Unexpected model identity"
    assert (plan.seed, plan.horizon, plan.initial_price, plan.events) == (0, 300, 100.0, ()), "Default inputs lost an explicit value"
    assert plan.clock == RegularClockSpec(), "Default clock changed across equivalent inputs"
    assert plan.fingerprint == CompileScenario(python).fingerprint, "Input syntax changed the fingerprint"
    assert plan.fingerprint == "c3d9ebd4326159ee0cfcd748631d0fa0b5ecfe7f6df9a48d171a5e99b98ec690", "The v1 canonical identity changed"
    assert plan.fingerprint != CompileScenario(replace(python, seed=7)).fingerprint, "Seed was omitted from plan identity"


def test_SessionDriftPlanCanonicalizesEventOrderWithoutChangingTheDraft():
    """Pin per-bar log drift and the stochastic identity on a UTC calendar."""

    local = timezone(timedelta(hours=2))
    clock = SessionClockSpec((SessionWindow(datetime(2025, 1, 23, 10, tzinfo=local),
                                            datetime(2025, 1, 23, 12, tzinfo=local)),))
    gap = EventSpec("opening_gap", 0, -0.07)
    volume = EventSpec("volume_multiplier", 0, 2)
    volatility = EventSpec("volatility_multiplier", 0, 3, bars=2)
    draft = ScenarioSpec((PhaseSpec(2, drift_log_return_per_bar=-0.03),), clock=clock, events=(volume, volatility, gap))
    payload = draft.ToDict()
    payload["clock"]["windows"][0]["start"] = "2025-01-23T10:00:00+02:00"
    payload["clock"]["windows"][0]["end"] = datetime(2025, 1, 23, 10, tzinfo=timezone.utc)
    plan = CompileScenario(ScenarioSpec.FromDict(payload))

    assert plan.phases == (PlannedPhase(0, 2, None, -0.03),), "Per-bar log drift changed during compilation"
    assert plan.events == (gap, volatility, volume), "Concurrent events lost the canonical application order"
    assert draft.events == (volume, volatility, gap), "Canonical event ordering changed the editable source"
    assert plan.clock == clock, "Session offsets changed effective UTC instants"
    assert (plan.model, plan.model_version, plan.rng, plan.draw_scheme) == (
        "waves_v1", 1, "numpy.Philox", "waves-philox-instrument-bar-innovation-v1",
    ), "The stochastic model and draw scheme were not pinned"
    assert plan == CompileScenario(replace(draft, events=(gap, volatility, volume))), "Source event order affected execution"


def test_SpecificationAndPlanAreDetachedFromEditableInputs():
    """Ensure edits and serialized copies cannot change compiled inputs."""

    payload = _TargetPayload()
    source = ScenarioSpec.FromDict(payload)
    plan = CompileScenario(source)
    original = plan.fingerprint
    payload["phases"][0]["target_fraction"] = -0.04
    copied_source = source.ToDict()
    copied_source["phases"][0]["bars"] = 1
    copied_plan = plan.ToDict()
    copied_plan["configuration"]["clock"]["start"] = "2026-01-01T00:00:00Z"

    assert plan.phases[0] == PlannedPhase(0, 50, 0.08, None), "A source edit changed the compiled phase"
    assert plan.ToDict()["configuration"] == source.ToDict(), "A serialized copy changed the stored plan"
    assert plan.fingerprint == original, "A source edit changed plan identity"
    assert CompileScenario(ScenarioSpec.FromDict(payload)).fingerprint != original, "An intentional input edit kept the same identity"

    with pytest.raises(FrozenInstanceError):
        plan.phases[0].end_bar = 7

    with pytest.raises((TypeError, ValueError), match="init=False"):
        replace(plan, model="waves_v1")

    with pytest.raises(TypeError, match="requires a ScenarioSpec"):
        CompileScenario(payload)


def test_ScenarioRejectsNestedRecordsWithUnrecognizedDataclassFields():
    """Keep every accepted in-memory record compatible with its wire schema."""

    @dataclass(frozen=True, slots=True)
    class ExtendedPhase(PhaseSpec):
        """Add a field outside the phase schema."""

        extra: bool = True

    @dataclass(frozen=True, slots=True)
    class ExtendedEvent(EventSpec):
        """Add a field outside the event schema."""

        extra: bool = True

    @dataclass(frozen=True, slots=True)
    class ExtendedRegularClock(RegularClockSpec):
        """Add a field outside the regular clock schema."""

        extra: bool = True

    @dataclass(frozen=True, slots=True)
    class ExtendedSessionClock(SessionClockSpec):
        """Add a field outside the session clock schema."""

        extra: bool = True

    @dataclass(frozen=True, slots=True)
    class ExtendedWindow(SessionWindow):
        """Add a field outside the session window schema."""

        extra: bool = True

    phases = (PhaseSpec(1, drift_log_return_per_bar=0),)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)

    with pytest.raises(ValueError, match="tuple of PhaseSpec"):
        ScenarioSpec((ExtendedPhase(1, drift_log_return_per_bar=0),))

    with pytest.raises(ValueError, match="tuple of EventSpec"):
        ScenarioSpec(phases, events=(ExtendedEvent("opening_gap", 0, 0),))

    with pytest.raises(ValueError, match="clock must be"):
        ScenarioSpec(phases, clock=ExtendedRegularClock())

    with pytest.raises(ValueError, match="clock must be"):
        ScenarioSpec(phases, clock=ExtendedSessionClock((SessionWindow(start, end),)))

    with pytest.raises(ValueError, match="tuple of SessionWindow"):
        SessionClockSpec((ExtendedWindow(start, end),))


@pytest.mark.parametrize(("overrides", "message"), [
    ({"kind": None}, "kind or version"),
    ({"version": True}, "kind or version"),
    ({"version": 2}, "kind or version"),
    ({"path": "source.json"}, "unsupported fields"),
    ({"phases": {}}, "phases must be an array"),
    ({"phases": [[]]}, "phase 1 must be an object"),
    ({"phases": [{"target_fraction": 0}]}, "phase 1 is missing"),
    ({"phases": [{"bars": 1, "return": 0}]}, "phase 1 contains unsupported"),
    ({"events": False}, "events must be an array"),
    ({"events": [{"kind": "opening_gap", "value": -0.08}]}, "event 1 is missing"),
    ({"clock": []}, "clock must be an object"),
    ({"clock": {"timeframe_seconds": 3600}}, "clock kind"),
    ({"clock": {"kind": "regular", "windows": []}}, "unsupported fields"),
    ({"clock": {"kind": "session"}}, "missing required fields"),
    ({"clock": {"kind": "session", "windows": [{"start": "2025-01-01T00:00:00Z"}]}}, "session window is missing"),
])
def test_ParseRejectsUnknownOrIncompleteFields(overrides, message):
    """Reject configurations whose meanings cannot be pinned to the v1 schema."""

    with pytest.raises(ValueError, match=message):
        ScenarioSpec.FromDict(_TargetPayload() | overrides)


@pytest.mark.parametrize("key", ["kind", "version", "phases"])
def test_ParseRequiresScenarioKindVersionAndPhases(key):
    """Require explicit wire tags even though Python constructors default them."""

    payload = _TargetPayload()
    del payload[key]

    with pytest.raises(ValueError, match="missing required fields"):
        ScenarioSpec.FromDict(payload)


@pytest.mark.parametrize(("start", "message"), [
    ("2025-01-01T00:00:00", "ISO timezone-aware datetime"),
    ("2025-01-01T00:00:00.1234567Z", "microsecond precision"),
    ("2025-01-01T00:00:00+00:90", "ISO timezone-aware datetime"),
    ("2025-01-01T00:00:00+24:00", "ISO timezone-aware datetime"),
    ("2025-02-29T00:00:00Z", "not a valid ISO datetime"),
])
def test_ParseRejectsTimezoneAndPrecisionLoss(start, message):
    """Never infer a zone, normalize an invalid offset or truncate precision."""

    payload = _TargetPayload() | {"clock": {"kind": "regular", "start": start}}

    with pytest.raises(ValueError, match=message):
        ScenarioSpec.FromDict(payload)


def test_ParseRegularClockResolvesOmittedStart():
    """Use the canonical start when a tagged regular clock omits it."""

    payload = _TargetPayload() | {"clock": {"kind": "regular", "timeframe_seconds": 300}}
    assert ScenarioSpec.FromDict(payload).clock == RegularClockSpec(timeframe_seconds=300), "Regular clock default start changed"


def test_RunManifestSupportsExactAndPortablePlanValidation():
    """Preserve distinct plan and output digests through a run record."""

    spec = ScenarioSpec.FromDict(_TargetPayload())
    plan = CompileScenario(spec)
    digest = "a" * 64
    manifest = json.loads(json.dumps(CreatePlanManifest(plan, digest)))

    assert manifest["kind"] == "scenario_run" and manifest["manifest_version"] == 1, "Run schema tags changed"
    assert manifest["plan_fingerprint"] == plan.fingerprint and manifest["output_fingerprint"] == digest, "Run lost its separate digests"
    assert PlanFromManifest(manifest) == plan, "Run manifest changed inputs during reconstruction"

    portable = deepcopy(manifest)
    portable["environment"]["platform"] = "other"

    with pytest.raises(ValueError, match="environment differs"):
        PlanFromManifest(portable)

    assert PlanFromManifest(portable, strict_environment=False) == plan, "Portable validation changed the known plan"

    with pytest.raises(TypeError, match="requires a ScenarioPlan"):
        CreatePlanManifest(spec, digest)


@pytest.mark.parametrize("override", [None, 0, 1, ""])
def test_RunManifestRequiresAnExplicitBooleanEnvironmentOverride(override):
    """Prevent a false-like nonboolean from bypassing exact runtime identity."""

    manifest = CreatePlanManifest(CompileScenario(ScenarioSpec.FromDict(_TargetPayload())), "a" * 64)
    manifest["environment"]["platform"] = "other"

    with pytest.raises(TypeError, match="strict_environment must be a bool"):
        PlanFromManifest(manifest, strict_environment=override)


@pytest.mark.parametrize(("path", "value", "message"), [
    (("kind",), "scenario", "kind or version"),
    (("manifest_version",), True, "kind or version"),
    (("library_version",), "other", "library_version"),
    (("environment",), {}, "string-valued environment"),
    (("environment", "python"), 7, "string-valued environment"),
    (("plan_fingerprint",), "b" * 64, "plan identity"),
    (("output_fingerprint",), "bad", "output_fingerprint"),
    (("plan",), {}, "requires a complete plan"),
    (("plan", "model_version"), True, "plan identity"),
    (("plan", "draw_scheme"), "other", "plan identity"),
    (("plan", "extra"), float("nan"), "standard JSON"),
    (("plan", "configuration", "seed"), 20, "plan identity"),
])
def test_RunManifestRejectsTamperingEvenWithPortableValidation(path, value, message):
    """Keep every non-environment integrity check active for portable runs."""

    plan = CompileScenario(ScenarioSpec.FromDict(_TargetPayload()))
    manifest = CreatePlanManifest(plan, "a" * 64)
    target = manifest

    for key in path[:-1]:
        target = target[key]

    target[path[-1]] = value

    with pytest.raises(ValueError, match=message):
        PlanFromManifest(manifest, strict_environment=False)


def test_RunManifestRequiresCompleteCanonicalInputs():
    """Keep validated defaults out of the replay path for incomplete evidence."""

    plan = CompileScenario(ScenarioSpec.FromDict(_TargetPayload()))
    manifest = CreatePlanManifest(plan, "a" * 64)
    del manifest["plan"]["configuration"]["clock"]

    with pytest.raises(ValueError, match="plan identity"):
        PlanFromManifest(manifest)

    del manifest["output_fingerprint"]

    with pytest.raises(ValueError, match="fields must match"):
        PlanFromManifest(manifest)
