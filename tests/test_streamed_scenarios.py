"""Verify public streaming equivalence, destination safety and CLI model coverage."""

import json
import math
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from pricegenerator.config import COUNT_MODEL_ID, GenerationConfig
from pricegenerator.extended_models import (
    Bootstrap, BootstrapConfig, CreateBootstrapManifest, CreateScriptedManifest,
    Scripted, ScriptedConfig, ScriptStep,
)
from pricegenerator.generation import Generate
from pricegenerator.io import ReadCSV, WriteCSV
from pricegenerator.scenario import CreateManifest, Fingerprint
from pricegenerator.streaming import ExportScenario, GenerateChunks, ReplayToCSV


MODELS = ("regime_v2", "regime_v3", "bootstrap_v1", "scripted_v1")
EXTENDED_MODELS = ("bootstrap_v1", "scripted_v1")
COUNT = 23
INTERVAL = 7
EXPORT_CHUNK = 7
REPLAY_CHUNK = 9
NANOSECOND_START = pd.Timestamp("2024-01-01T00:00:00.123456789+05:30")


def ModelInputs(model):
    """Choose deterministic configurations and distinguishable bootstrap source rows."""

    if model == "bootstrap_v1":
        reference = Generate(GenerationConfig(seed=11, horizon=12, model="regime_v2"))
        reference["volume"] = np.arange(len(reference)) + 20.25
        config = BootstrapConfig(seed=12, count=COUNT, block_length=4, start=NANOSECOND_START, timeframe_seconds=INTERVAL)

        return config, reference

    if model == "scripted_v1":
        config = ScriptedConfig(
            count=COUNT, start=NANOSECOND_START, timeframe_seconds=INTERVAL,
            steps=(ScriptStep(7, log_jump=math.log(2), drift=math.log(1.01), volume=0), ScriptStep(14, volume=13.5)),
        )

        return config, None

    config = GenerationConfig(
        seed=0, horizon=COUNT, model=model, start=NANOSECOND_START.floor("us").to_pydatetime(),
        timeframe_seconds=INTERVAL, regime_persistence=.4, shock_probability=.8, wick_outlier_probability=.7,
    )

    return config, None


def FullScenario(config, reference):
    """Build the DataFrame and its matching manifest through established full APIs."""

    if isinstance(config, BootstrapConfig):
        frame = Bootstrap(reference, config)

        return frame, CreateBootstrapManifest(reference, config, frame)

    if isinstance(config, ScriptedConfig):
        frame = Scripted(config)

        return frame, CreateScriptedManifest(config, frame)

    frame = Generate(config)

    return frame, CreateManifest(config, frame)


@pytest.mark.parametrize("model", MODELS)
def test_AllStreamedModelsMatchFullCSVManifestAndProgress(tmp_path, model):
    """Check exact values, timestamps, progress and CSV bytes across uneven partitions."""

    config, reference = ModelInputs(model)
    frame, expected_manifest = FullScenario(config, reference)
    full_path, export_path, replay_path = (tmp_path / name for name in ("full.csv", "export.csv", "replay.csv"))
    progress = []
    WriteCSV(frame, full_path, volume_as_count=model == COUNT_MODEL_ID)

    def Track(done, total):
        """Record successful chunk writes in their order of completion."""

        progress.append((done, total))

    manifest = ExportScenario(config, export_path, chunk_size=EXPORT_CHUNK, reference=reference, progress=Track)
    assert manifest == expected_manifest, "Streaming changed the scenario manifest"
    assert progress == [(7, COUNT), (14, COUNT), (21, COUNT), (COUNT, COUNT)], "Final partial chunk was omitted"
    progress.clear()
    ReplayToCSV(json.loads(json.dumps(manifest)), replay_path, chunk_size=REPLAY_CHUNK, reference=reference, progress=Track)
    assert progress == [(9, COUNT), (18, COUNT), (COUNT, COUNT)], "Replay progress ignored its own chunk size"
    assert export_path.read_bytes() == replay_path.read_bytes() == full_path.read_bytes(), "Streamed CSV differs from full CSV"

    chunks = list(GenerateChunks(config, reference=reference, chunk_size=EXPORT_CHUNK))
    assert [len(chunk) for chunk in chunks] == [7, 7, 7, 2], "Row partition lost its trailing candles"
    pd.testing.assert_frame_equal(pd.concat(chunks, ignore_index=True), frame, check_exact=True)
    actual = ReadCSV(replay_path, timeframe_seconds=INTERVAL, allow_gaps=False)
    pd.testing.assert_frame_equal(actual, frame, check_exact=True)
    assert actual.datetime.iloc[0] == config.start, "Streaming modified the exact start instant"
    assert actual.datetime.iloc[-1] == config.start + pd.Timedelta(seconds=(COUNT - 1) * INTERVAL)

    if model == COUNT_MODEL_ID:
        lines = export_path.read_text(encoding="utf-8").splitlines()
        assert lines.count("datetime,open,high,low,close,volume") == 1, "A second CSV header was written"
        assert all(line.rsplit(",", 1)[1].isdigit() for line in lines[1:]), "Count volume was serialized as a float"

    elif model == "scripted_v1":
        assert actual.datetime.iloc[0].nanosecond == 789, "CSV roundtrip lost nanosecond precision"
        assert actual.open.iloc[7] == pytest.approx(2 * actual.close.iloc[6]), "The boundary shock did not fire once"
        assert actual.open.iloc[8] == actual.close.iloc[7], "Opening shock persisted beyond one candle"
        assert actual.volume.iloc[7:14].eq(0).all() and actual.volume.iloc[14:].eq(13.5).all(), "Volume regime state was lost"

    elif model == "bootstrap_v1":
        # Each sampled candle needs a preceding close, so the first row only anchors the source.
        volumes = reference.volume.to_numpy()[1:]
        rng = np.random.Generator(np.random.PCG64(config.seed))
        starts = rng.integers(0, len(volumes) - config.block_length + 1, size=math.ceil(COUNT / config.block_length))
        indices = (starts[:, None] + np.arange(config.block_length)).ravel()[:COUNT]
        np.testing.assert_array_equal(actual.volume.to_numpy(), volumes[indices])


@pytest.mark.parametrize("model", MODELS)
def test_ProgressCancellationAndInvalidFingerprintPreserveDestination(tmp_path, model):
    """Reject cancellation and malformed or mismatched replay hashes before replacing data."""

    config, reference = ModelInputs(model)
    _, manifest = FullScenario(config, reference)
    destination = tmp_path / "existing.csv"
    destination.write_bytes(b"preserve this destination\n")

    def Cancel(done, total):
        """Cancel after a real chunk while observing the old destination."""

        assert (done, total) == (EXPORT_CHUNK, COUNT), "Progress did not begin after its first chunk"
        assert destination.read_bytes() == b"preserve this destination\n", "Partial CSV was exposed during the stream"

        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        ExportScenario(config, destination, chunk_size=EXPORT_CHUNK, reference=reference, progress=Cancel)

    assert destination.read_bytes() == b"preserve this destination\n" and list(tmp_path.iterdir()) == [destination]

    with pytest.raises(RuntimeError, match="cancelled"):
        ReplayToCSV(manifest, destination, chunk_size=EXPORT_CHUNK, reference=reference, progress=Cancel)

    assert destination.read_bytes() == b"preserve this destination\n" and list(tmp_path.iterdir()) == [destination]
    fingerprint_key = "fingerprint" if isinstance(config, GenerationConfig) else "output_fingerprint"

    for invalid in ("0" * 64, None):
        with pytest.raises(ValueError, match="fingerprint"):
            ReplayToCSV({**manifest, fingerprint_key: invalid}, destination, chunk_size=EXPORT_CHUNK, reference=reference)

        assert destination.read_bytes() == b"preserve this destination\n", "Replay wrote results before validating the fingerprint"
        assert list(tmp_path.iterdir()) == [destination], "Replay failure leaked a temporary CSV"


def test_BootstrapRejectsMissingAndChangedReferenceBeforeWriting(tmp_path):
    """Replay requires the exact fingerprint of its supplied training candles."""

    config, reference = ModelInputs("bootstrap_v1")
    _, manifest = FullScenario(config, reference)
    destination = tmp_path / "existing.csv"
    destination.write_bytes(b"existing\n")
    edited = reference.copy()
    edited.loc[edited.index[-1], "volume"] += .5

    for incorrect in (None, edited):
        with pytest.raises(ValueError, match="reference"):
            ReplayToCSV(manifest, destination, chunk_size=REPLAY_CHUNK, reference=incorrect)

        assert destination.read_bytes() == b"existing\n", "A different source replaced the prior CSV"
        assert list(tmp_path.iterdir()) == [destination], "Invalid source left temporary output"


@pytest.mark.parametrize("model", EXTENDED_MODELS)
def test_ExtendedReplayAllowsExplicitPortabilityAndStillValidatesEnvironment(tmp_path, model):
    """Separate a valid foreign identity from incomplete and non-string environment data."""

    config, reference = ModelInputs(model)
    original, destination = tmp_path / "source.csv", tmp_path / "existing.csv"
    manifest = ExportScenario(config, original, chunk_size=EXPORT_CHUNK, reference=reference)
    foreign = {**manifest["environment"], "platform": "A different supported platform"}
    altered = {**manifest, "environment": foreign}
    destination.write_bytes(b"existing\n")

    with pytest.raises(ValueError, match="environment|identity"):
        ReplayToCSV(altered, destination, chunk_size=REPLAY_CHUNK, reference=reference)

    assert destination.read_bytes() == b"existing\n", "Strict replay accepted a different environment"
    ReplayToCSV(altered, destination, chunk_size=REPLAY_CHUNK, reference=reference, strict_environment=False)
    assert destination.read_bytes() == original.read_bytes(), "Explicit portability changed replay output"

    missing = dict(foreign)
    del missing["platform"]

    for invalid in (None, missing, {**foreign, "platform": 42}, {**foreign, "extra": "unknown"}):
        with pytest.raises(ValueError, match="environment|identity"):
            ReplayToCSV({**manifest, "environment": invalid}, destination, reference=reference, strict_environment=False)

        assert destination.read_bytes() == original.read_bytes(), "Malformed environment replaced a validated output"

    with pytest.raises(ValueError, match="fingerprint"):
        ReplayToCSV({**altered, "output_fingerprint": "0" * 64}, destination, reference=reference, strict_environment=False)

    assert destination.read_bytes() == original.read_bytes(), "Portable replay published mismatched candles"
    assert set(tmp_path.iterdir()) == {original, destination}, "Portable replay left temporary files"


def RunCLI(*arguments):
    """Invoke the public module entry point and preserve diagnostics on failure."""

    result = subprocess.run([sys.executable, "-m", "pricegenerator", *map(str, arguments)],
                            check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("model", EXTENDED_MODELS)
def test_ExtendedModelsGenerateAndReplayViaCLI(tmp_path, model):
    """Generate and replay external configuration files through a fresh CLI process."""

    config, reference = ModelInputs(model)
    expected, manifest = FullScenario(config, reference)
    settings, prices, metadata, replay = (tmp_path / name for name in ("config.json", "prices.csv", "manifest.json", "replay.csv"))
    settings.write_text(json.dumps(config.ToDict()), encoding="utf-8")
    reference_flags = ()

    if reference is not None:
        source = tmp_path / "reference.csv"
        WriteCSV(reference, source)
        reference_flags = ("--reference", source)

    RunCLI("generate", "--model", model, "--config", settings, "--chunk-size", EXPORT_CHUNK,
           "--output", prices, "--manifest", metadata, *reference_flags)
    recorded = json.loads(metadata.read_text(encoding="utf-8"))
    assert recorded == manifest, "CLI manifest differs from full model manifest"
    assert Fingerprint(ReadCSV(prices)) == Fingerprint(expected), "CLI generated a different scenario"

    recorded["environment"]["platform"] = "A different supported platform"
    metadata.write_text(json.dumps(recorded), encoding="utf-8")
    RunCLI("replay", metadata, "--chunk-size", REPLAY_CHUNK, "--output", replay,
           "--allow-environment-change", *reference_flags)
    assert prices.read_bytes() == replay.read_bytes(), "CLI replay altered its precise CSV representation"
