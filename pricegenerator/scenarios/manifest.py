"""Record and verify the input provenance of a versioned scenario run."""

from collections.abc import Mapping
import re
from typing import Any

from pricegenerator._version import __version__
from pricegenerator.scenario import Environment
from pricegenerator.scenarios.plan import CompileScenario, ScenarioPlan, _CanonicalBytes
from pricegenerator.scenarios.spec import ScenarioSpec


_MANIFEST_FIELDS = {"kind", "manifest_version", "library_version", "environment", "plan", "plan_fingerprint", "output_fingerprint"}


def _Digest(value: object, name: str) -> str:
    """Require a full lowercase SHA-256 digest."""

    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{name} must be a SHA-256 digest")

    return value


def CreatePlanManifest(plan: ScenarioPlan, output_fingerprint: str) -> dict[str, Any]:
    """Package the complete plan and a digest supplied by its output producer."""

    if type(plan) is not ScenarioPlan:
        raise TypeError("CreatePlanManifest requires a ScenarioPlan")

    return {"kind": "scenario_run", "manifest_version": 1, "library_version": __version__,
            "environment": Environment(), "plan": plan.ToDict(), "plan_fingerprint": plan.fingerprint,
            "output_fingerprint": _Digest(output_fingerprint, "output_fingerprint")}


def PlanFromManifest(manifest: Mapping[str, Any], *, strict_environment: bool = True) -> ScenarioPlan:
    """Check run provenance and rebuild the exact plan before replay.

    The output producer verifies the reconstructed data against the recorded
    output fingerprint. The environment override only relaxes runtime equality.
    """

    if type(strict_environment) is not bool:
        raise TypeError("strict_environment must be a bool")

    if not isinstance(manifest, Mapping) or set(manifest) != _MANIFEST_FIELDS:
        raise ValueError("scenario run manifest fields must match the complete schema")

    if manifest["kind"] != "scenario_run" or type(manifest["manifest_version"]) is not int or manifest["manifest_version"] != 1:
        raise ValueError("unsupported scenario run manifest kind or version")

    if manifest["library_version"] != __version__:
        raise ValueError("scenario run manifest library_version differs from this runtime")

    runtime = Environment()
    environment = manifest["environment"]

    if not isinstance(environment, Mapping) or set(environment) != set(runtime) or not all(
        isinstance(value, str) for value in environment.values()
    ):
        raise ValueError("scenario run manifest requires a complete string-valued environment")

    if strict_environment and environment != runtime:
        raise ValueError("scenario run manifest environment differs from this runtime")

    _Digest(manifest["output_fingerprint"], "output_fingerprint")
    plan_fingerprint = _Digest(manifest["plan_fingerprint"], "plan_fingerprint")
    saved = manifest["plan"]

    if not isinstance(saved, Mapping) or "configuration" not in saved:
        raise ValueError("scenario run manifest requires a complete plan")

    plan = CompileScenario(ScenarioSpec.FromDict(saved["configuration"]))

    try:
        encoded = _CanonicalBytes(dict(saved))

    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("scenario run manifest plan must contain standard JSON values") from error

    if encoded != _CanonicalBytes(plan.ToDict()) or plan_fingerprint != plan.fingerprint:
        raise ValueError("scenario run manifest plan identity does not match the compiled inputs")

    return plan
