"""Verify replay of untouched extended-model manifests from the 2.2.1 wheel."""

import json
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest

from pricegenerator import Fingerprint, ReadCSV
from pricegenerator import extended_models
from pricegenerator.streaming import ReplayToCSV


RELEASE_FIXTURES = Path(__file__).parent / "fixtures" / "extended-replay-2.2.1"
REFERENCE = RELEASE_FIXTURES / "reference.csv"
MODELS = ("bootstrap_v1", "scripted_v1")


def ReadManifest(model):
    """Load the selected release manifest with its original provenance."""

    return json.loads((RELEASE_FIXTURES / f"{model}.json").read_text(encoding="utf-8"))


def ReplayModel(manifest, model):
    """Use the full-frame Python entry point for the selected model."""

    if model == "bootstrap_v1":
        return extended_models.ReplayBootstrap(manifest, ReadCSV(REFERENCE))

    return extended_models.ReplayScripted(manifest)


def ReplayCLI(manifest, destination, model, chunk_size, *, portable=False):
    """Run the public CLI with a real manifest file and optional bootstrap reference."""

    command = [sys.executable, "-m", "pricegenerator", "replay", str(manifest),
               "--output", str(destination), "--chunk-size", str(chunk_size)]

    if model == "bootstrap_v1":
        command.extend(("--reference", str(REFERENCE)))

    if portable:
        command.append("--allow-environment-change")

    return subprocess.run(command, check=False, capture_output=True, text=True)


@pytest.mark.parametrize("model", MODELS)
def test_ReplayReleasedManifestInPython(model, monkeypatch):
    """Check exact candles for the unmodified manifest in its recorded environment."""

    manifest = ReadManifest(model)

    # Simulate the recorded runtime identity for the strict API on other CI platforms.
    monkeypatch.setattr(extended_models, "Environment", lambda: manifest["environment"])
    data = ReplayModel(manifest, model)
    expected = ReadCSV(RELEASE_FIXTURES / f"{model}.csv")
    pd.testing.assert_frame_equal(data, expected, check_exact=True)
    assert Fingerprint(data) == manifest["output_fingerprint"], "Replay changed the 2.2.1 output fingerprint"


@pytest.mark.parametrize("model", MODELS)
def test_ReplayReleasedManifestViaCLIAtDifferentChunkSizes(tmp_path, model):
    """Compare exact CSVs against one-shot release output across different boundaries."""

    manifest = RELEASE_FIXTURES / f"{model}.json"
    expected = (RELEASE_FIXTURES / f"{model}.csv").read_text(encoding="utf-8").encode("utf-8")

    for chunk_size in (1, 7, 100):
        output = tmp_path / f"replay-{chunk_size}.csv"
        result = ReplayCLI(manifest, output, model, chunk_size, portable=True)
        assert result.returncode == 0, result.stderr
        assert output.read_bytes() == expected, "Chunked CLI replay changed the original release's CSV"


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("field", "altered", "error"), (
    ("library_version", "2.2.0", "library_version"),
    ("library_version", "2.2.2", "library_version"),
    ("library_version", "2.2.1+local", "library_version"),
    ("manifest_version", 2, "identity"),
    ("model_version", 2, "identity"),
    ("model", "regime_v3", "identity"),
    ("rng", "unknown", "identity"),
    ("output_fingerprint", "0" * 64, "fingerprint"),
))
def test_ReleasedManifestIdentityChecksRemainStrict(model, field, altered, error, monkeypatch):
    """Keep unknown releases and edited v1 model identities outside the replay contract."""

    manifest = ReadManifest(model)
    monkeypatch.setattr(extended_models, "Environment", lambda: manifest["environment"])

    with pytest.raises(ValueError, match=error):
        ReplayModel({**manifest, field: altered}, model)


@pytest.mark.parametrize("model", MODELS)
def test_ReleasedManifestRejectsEnvironmentMismatchInPythonAndCLI(tmp_path, model):
    """Exercise strict environment equality even for a supported older release."""

    manifest = ReadManifest(model)
    foreign = {**manifest, "environment": {**manifest["environment"], "platform": "foreign"}}

    with pytest.raises(ValueError, match="identity"):
        ReplayModel(foreign, model)

    modified = tmp_path / "manifest.json"
    modified.write_text(json.dumps(foreign), encoding="utf-8")
    output = tmp_path / "replay.csv"
    result = ReplayCLI(modified, output, model, 7)
    assert result.returncode == 2 and "identity" in result.stderr, result.stderr
    assert not output.exists(), "A foreign environment produced an output CSV"

    # Malformed environment data stay invalid when portability is explicitly requested.
    reference = ReadCSV(REFERENCE) if model == "bootstrap_v1" else None
    malformed = {**manifest, "environment": {"platform": "foreign"}}

    with pytest.raises(ValueError, match="environment"):
        ReplayToCSV(malformed, output, reference=reference, strict_environment=False)


def test_ReleasedBootstrapRejectsChangedSource(tmp_path, monkeypatch):
    """Bind the legacy bootstrap replay to the exact original training data."""

    manifest = ReadManifest("bootstrap_v1")
    monkeypatch.setattr(extended_models, "Environment", lambda: manifest["environment"])
    reference = ReadCSV(REFERENCE)
    reference.loc[0, "volume"] += 1
    output = tmp_path / "replay.csv"

    with pytest.raises(ValueError, match="reference"):
        extended_models.ReplayBootstrap(manifest, reference)

    with pytest.raises(ValueError, match="reference"):
        ReplayToCSV(manifest, output, reference=reference, chunk_size=7)

    assert not output.exists(), "A changed source produced an output CSV"


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("changes", "error"), (
    ({"library_version": "2.2.2"}, "library_version"),
    ({"output_fingerprint": "0" * 64}, "fingerprint"),
))
def test_FailedReleasedReplayDoesNotReplaceCLIOutput(tmp_path, model, changes, error):
    """Keep the original file and clean temporary chunks when exact verification fails."""

    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({**ReadManifest(model), **changes}), encoding="utf-8")
    output = tmp_path / "replay.csv"
    output.write_bytes(b"existing destination\n")
    result = ReplayCLI(manifest, output, model, 7, portable=True)

    assert result.returncode == 2 and error in result.stderr, result.stderr
    assert output.read_bytes() == b"existing destination\n", "A failed replay overwrote the prior output"
    assert set(tmp_path.iterdir()) == {manifest, output}, "A failed replay leaked temporary output"
