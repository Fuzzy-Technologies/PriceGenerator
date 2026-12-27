"""Serialize deterministic input provenance and verify exact canonical replay."""

import hashlib
from importlib.metadata import version
import json
import platform
import re
from typing import Any, Mapping

import pandas as pd

from pricegenerator._version import __version__
from pricegenerator.config import GenerationConfig
from pricegenerator.generation import Generate
from pricegenerator.market_data import VALUE_COLUMNS
from pricegenerator.rng import GetRNGEngine


MANIFEST_VERSION = 2
_PRE_ENGINE_MANIFEST_VERSION = 1
_PRE_ENGINE_LIBRARY_VERSION = "2.2.1"


def Environment() -> dict[str, str]:
    """Identify the implementation environment in which exact replay was recorded."""

    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "pandas": version("pandas"),
        "numpy": version("numpy"),
    }


def Fingerprint(data: pd.DataFrame) -> str:
    """Hash canonical UTC nanoseconds and exact binary64 OHLCV values.

    The versioned wire representation uses one compact JSON array per row and
    a trailing newline. Integers encode UTC nanoseconds; float.hex avoids locale,
    decimal-rounding, and pandas serialization dependencies.
    """

    from pricegenerator.market_data import ValidateOHLCV

    canonical = ValidateOHLCV(data)
    digest = _NewFingerprint()
    _UpdateFingerprint(digest, canonical)

    return digest.hexdigest()


def _NewFingerprint():
    """Start the canonical digest once per series, regardless of chunk count."""

    return hashlib.sha256(b"pricegenerator-ohlcv-fingerprint-v1\n")


def _UpdateFingerprint(digest, canonical):
    """Append the exact wire representation of an already validated chunk."""

    instants = canonical["datetime"].array.asi8
    columns = (canonical[name] for name in VALUE_COLUMNS)

    for instant, opening, high, low, close, volume in zip(instants, *columns):
        # Integer nanoseconds and finite float.hex() tokens need no JSON escaping.
        serialized = f'[{instant},"{opening.hex()}","{high.hex()}","{low.hex()}","{close.hex()}","{volume.hex()}"]\n'
        digest.update(serialized.encode("ascii"))


def _ScenarioFingerprint(manifest: Mapping[str, Any]) -> str:
    """Hash full deterministic inputs separately from potentially identical output."""

    metadata = manifest["metadata"]
    profile_reference = metadata.get("profile_reference")

    if "profile_reference" in metadata and (not isinstance(profile_reference, str) or re.fullmatch(r"[0-9a-f]{64}", profile_reference) is None):
        raise ValueError("manifest profile_reference must be a SHA-256 digest")

    identity = {name: manifest[name] for name in (
        "manifest_version", "model", "rng", "library_version", "seed", "configuration", "environment",
    )}

    if manifest["manifest_version"] == MANIFEST_VERSION:
        identity["draw_scheme"] = manifest["draw_scheme"]

    identity["profile_reference"] = profile_reference
    serialized = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

    return hashlib.sha256(b"pricegenerator-scenario-fingerprint-v1\n" + serialized.encode("ascii")).hexdigest()


def CreateManifest(config: GenerationConfig, data: pd.DataFrame | None = None, *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Record complete deterministic identity and a separate canonical output hash."""

    if not isinstance(config, GenerationConfig):
        raise TypeError("CreateManifest requires a GenerationConfig")

    manifest = _ManifestFromFingerprint(config, "", metadata=metadata)
    generated = Generate(config) if data is None else data
    manifest["fingerprint"] = Fingerprint(generated)

    return manifest


def _ManifestFromFingerprint(config: GenerationConfig, fingerprint: str, *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Record scenario identity with a fingerprint obtained during generation or export."""

    if metadata is not None and not isinstance(metadata, Mapping):
        raise ValueError("manifest metadata must be a JSON object")

    provenance = json.loads(json.dumps(dict(metadata or {}), allow_nan=False))
    engine = GetRNGEngine(config.rng_engine)
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "model": config.model,
        "rng": engine.identity,
        "draw_scheme": engine.draw_scheme,
        "library_version": __version__,
        "seed": config.seed,
        "configuration": config.ToDict(),
        "environment": Environment(),
        "metadata": provenance,
        "fingerprint": fingerprint,
    }
    manifest["scenario_fingerprint"] = _ScenarioFingerprint(manifest)

    return manifest


def _ManifestVersion(manifest: Mapping[str, Any], name: str) -> int:
    """Require either the current schema and release or the 2.2.1 legacy schema."""

    if not isinstance(manifest, Mapping):
        raise ValueError(f"{name} fields are incomplete or unsupported")

    schema_version = manifest.get("manifest_version")
    versions = {_PRE_ENGINE_MANIFEST_VERSION: _PRE_ENGINE_LIBRARY_VERSION, MANIFEST_VERSION: __version__}

    if type(schema_version) is not int or schema_version not in versions:
        raise ValueError(f"{name} manifest_version is incompatible with this runtime")

    if manifest.get("library_version") != versions[schema_version]:
        raise ValueError(f"{name} library_version is incompatible with this runtime")

    return schema_version


def _ManifestConfiguration(manifest: Mapping[str, Any], schema_version: int, name: str) -> GenerationConfig:
    """Reconstruct complete inputs and verify the adapter agrees with their provenance."""

    configuration = manifest["configuration"]
    expected_fields = set(GenerationConfig().ToDict())

    if schema_version == _PRE_ENGINE_MANIFEST_VERSION:
        expected_fields.remove("rng_engine")

    if not isinstance(configuration, Mapping) or set(configuration) != expected_fields:
        raise ValueError(f"{name} must contain the complete generation configuration")

    values = {**configuration, "rng_engine": "python"} if schema_version == _PRE_ENGINE_MANIFEST_VERSION else configuration
    config = GenerationConfig.FromDict(values)
    engine = GetRNGEngine(config.rng_engine)

    if manifest["rng"] != engine.identity:
        raise ValueError(f"{name} rng does not match its configuration")

    if schema_version == MANIFEST_VERSION and manifest["draw_scheme"] != engine.draw_scheme:
        raise ValueError(f"{name} draw_scheme is incompatible with its rng")

    return config


def _ReplayConfig(manifest: Mapping[str, Any], *, strict_environment: bool = True) -> GenerationConfig:
    """Return replay inputs after validating the schema, identity and environment."""

    schema_version = _ManifestVersion(manifest, "manifest")
    required = {"manifest_version", "model", "rng", "library_version", "seed", "configuration", "environment", "fingerprint", "scenario_fingerprint", "metadata"}

    if schema_version == MANIFEST_VERSION:
        required.add("draw_scheme")

    if set(manifest) != required:
        raise ValueError("manifest fields are incomplete or unsupported")

    if type(manifest["seed"]) is not int:
        raise ValueError("manifest seed must be an integer")

    if not isinstance(manifest["metadata"], Mapping):
        raise ValueError("manifest metadata must be a JSON object")

    try:
        json.dumps(manifest, allow_nan=False)

    except (TypeError, ValueError) as error:
        raise ValueError("manifest must contain standard JSON values") from error

    runtime = Environment()
    environment = manifest["environment"]

    if not isinstance(environment, Mapping) or set(environment) != set(runtime) or not all(isinstance(value, str) for value in environment.values()):
        raise ValueError("manifest environment must contain the complete string-valued runtime identity")

    config = _ManifestConfiguration(manifest, schema_version, "manifest")

    if manifest["model"] != config.model:
        raise ValueError("manifest model does not match its configuration")

    if manifest["seed"] != config.seed:
        raise ValueError("manifest seed does not match its configuration")

    if manifest["scenario_fingerprint"] != _ScenarioFingerprint(manifest):
        raise ValueError("scenario identity fingerprint does not match the manifest")

    if strict_environment and environment != runtime:
        raise ValueError("manifest environment differs; use strict_environment=False to verify portable replay")

    return config


def Replay(manifest: Mapping[str, Any], *, strict_environment: bool = True) -> pd.DataFrame:
    """Reconstruct a recorded scenario and reject changed identity or output.

    Environment equality is required by default. Disabling that precondition is
    explicit portability verification: the output fingerprint must still match.
    """

    config = _ReplayConfig(manifest, strict_environment=strict_environment)
    data = Generate(config)

    if Fingerprint(data) != manifest["fingerprint"]:
        raise ValueError("replayed data fingerprint does not match the manifest")

    return data
