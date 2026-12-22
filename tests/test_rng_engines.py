"""Verify engine selection and replay for both regime RNG contracts."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import random

import numpy as np
import pandas as pd
import pytest

from pricegenerator import CreateManifest, Generate, GenerateChunks, GenerationConfig, ReadCSV, Replay
from pricegenerator.cli import Main
from pricegenerator.models import GenerateBatches, GenerateRows
from pricegenerator.monte_carlo import CreateEnsembleManifest, ReplayEnsemble, RunEnsemble


@pytest.mark.parametrize("engine,identity,scheme", [
    ("python", "python.random.Random/MT19937", "regime-python-interleaved-v1"),
    ("pcg64", "numpy.PCG64", "regime-pcg64-split-streams-v1"),
])
def test_EngineGenerationAndExactReplay(engine, identity, scheme):
    """Reproduce a seeded path across JSON and chunk boundaries for each engine."""

    python_state = random.getstate()
    numpy_state = np.random.get_state()
    config = GenerationConfig.FromDict({"seed": 0, "horizon": 31, "rng_engine": engine})
    data = Generate(config)
    manifest = json.loads(json.dumps(CreateManifest(config, data)))
    assert manifest["rng"] == identity
    assert manifest["draw_scheme"] == scheme
    pd.testing.assert_frame_equal(data, Replay(manifest), check_exact=True)

    for chunk_size in (1, 7, 100, 10**100):
        chunks = GenerateChunks(config, chunk_size=chunk_size)
        pd.testing.assert_frame_equal(data, pd.concat(chunks, ignore_index=True), check_exact=True)

    assert random.getstate() == python_state
    np.testing.assert_equal(np.random.get_state(), numpy_state)


def test_EnsembleUsesSelectedEngineWithEitherWorkerCount():
    """Record the PCG64 scheme and preserve path order in spawned workers."""

    config = GenerationConfig(seed=-42, horizon=27, rng_engine="pcg64")
    report = RunEnsemble(config, path_count=5)
    manifest = json.loads(json.dumps(CreateEnsembleManifest(report)))
    assert report.rng == manifest["rng"] == "numpy.PCG64"
    assert report.draw_scheme == manifest["draw_scheme"] == "regime-pcg64-split-streams-v1"
    assert ReplayEnsemble(manifest, workers=2) == report
    assert not Generate(replace(config, seed=42)).equals(Generate(config))

    for field, value in (("rng", "python.random.Random/MT19937"), ("draw_scheme", "unsupported")):
        with pytest.raises(ValueError, match=field):
            ReplayEnsemble({**manifest, field: value})


@pytest.mark.parametrize("engine", ["unsupported", "PCG64", False, None, []])
def test_UnknownEngineListsSupportedChoices(engine):
    """Reject unknown and malformed engine selectors during configuration validation."""

    with pytest.raises(ValueError, match="python, pcg64"):
        GenerationConfig(rng_engine=engine)


def test_CLIEngineAllowsJSONAndOverridesForBothCommands(tmp_path, capsys):
    """Use JSON PCG64 defaults, override on either command and list choices on error."""

    config = GenerationConfig(seed=0, horizon=11, rng_engine="pcg64")
    config_path, csv_path, report_path = (tmp_path / name for name in ("config.json", "bars.csv", "report.json"))
    config_path.write_text(json.dumps(config.ToDict()), encoding="utf-8")
    base_arguments = ["--config", str(config_path)]
    generate = ["generate", *base_arguments, "--output", str(csv_path)]
    ensemble = ["monte-carlo", *base_arguments, "--paths", "2", "--output", str(report_path)]

    for engine in ("pcg64", "python"):
        override = ["--rng-engine", engine] if engine == "python" else []
        assert Main([*generate, *override]) == 0
        assert Main([*ensemble, *override]) == 0
        pd.testing.assert_frame_equal(ReadCSV(csv_path), Generate(replace(config, rng_engine=engine)), check_exact=True)
        assert json.loads(report_path.read_text())["configuration"]["rng_engine"] == engine

    with pytest.raises(SystemExit) as error:
        Main([*generate, "--rng-engine", "unknown"])

    assert error.value.code == 2
    assert "{python,pcg64}" in capsys.readouterr().err


@pytest.mark.parametrize("model", ["regime_v2", "regime_v3"])
@pytest.mark.parametrize("changes", [
    {"price_floor": 99.99, "price_ceiling": 100.01, "volatility": 2, "regime_scale": 100,
     "regime_persistence": .4, "shock_probability": 1, "shock_scale": 100,
     "wick_outlier_probability": .7, "wick_outlier_scale": 100, "volume_ceiling": 1010},
    {"volatility": 0, "volume_sigma": 0, "volume_base": 2.5},
    {"volatility": 5e-324, "drift": 1, "volume_persistence": 1},
])
def test_PCG64BatchesMatchTheScalarEquationsExactly(model, changes):
    """Compare identical draws across shocks, reflection, persistence and volume rounding."""

    config = GenerationConfig(seed=-42, horizon=257, rng_engine="pcg64", model=model, **changes)
    scalar = np.asarray(list(GenerateRows(config)), dtype=np.float64)

    for size in (1, 16, 64, 129, 1_000):
        batches = list(GenerateBatches(config, batch_size=size))
        assert all(len(batch) <= size for batch in batches)
        np.testing.assert_array_equal(np.concatenate(batches), scalar)

    data = Generate(config)
    np.testing.assert_array_equal(data.iloc[:, 1:].to_numpy(), scalar)
    pd.testing.assert_frame_equal(Replay(CreateManifest(config, data)), data, check_exact=True)


@pytest.mark.parametrize("batch_size", [0, True, 1.5])
def test_InvalidBatchSizeFailsBeforeGeneration(batch_size):
    """Reject empty or ambiguous batch widths before allocating arrays."""

    with pytest.raises(ValueError, match="batch_size"):
        next(GenerateBatches(GenerationConfig(rng_engine="pcg64"), batch_size=batch_size))


def _LegacyDigest(prefix, identity):
    """Encode schema-one identities using the 2.2.1 JSON recipe."""

    serialized = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

    return hashlib.sha256(prefix + serialized.encode("ascii")).hexdigest()


def test_PreEngineManifestSchemasRemainReplayable():
    """Replay version-one shapes without accepting changed release or environment."""

    config = GenerationConfig(seed=0, horizon=30)
    data = Generate(config)
    scenario = CreateManifest(config, data, metadata={"profile_reference": "a" * 64})
    report = RunEnsemble(config, path_count=3)
    ensemble = CreateEnsembleManifest(report)

    for manifest in (scenario, ensemble):
        manifest["manifest_version"] = 1
        manifest["library_version"] = "2.2.1"
        del manifest["draw_scheme"]
        del manifest["configuration"]["rng_engine"]

    scenario_identity = {field: scenario[field] for field in (
        "manifest_version", "model", "rng", "library_version", "seed", "configuration", "environment",
    )}
    scenario_identity["profile_reference"] = "a" * 64
    scenario["scenario_fingerprint"] = _LegacyDigest(b"pricegenerator-scenario-fingerprint-v1\n", scenario_identity)
    ensemble_identity = {field: value for field, value in ensemble.items() if not field.endswith("_fingerprint")}
    ensemble["identity_fingerprint"] = _LegacyDigest(b"pricegenerator-ensemble-identity-v1\n", ensemble_identity)
    pd.testing.assert_frame_equal(Replay(scenario), data, check_exact=True)
    assert ReplayEnsemble(ensemble) == report

    for replay, manifest in ((Replay, scenario), (ReplayEnsemble, ensemble)):
        with pytest.raises(ValueError, match="library_version"):
            replay({**manifest, "library_version": "2.2.0"}, strict_environment=False)

        changed = deepcopy(manifest)
        changed["configuration"]["rng_engine"] = "pcg64"

        with pytest.raises(ValueError, match="complete generation configuration"):
            replay(changed)
