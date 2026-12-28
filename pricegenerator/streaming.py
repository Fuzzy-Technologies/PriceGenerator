"""Generate bounded-memory chunks and atomically exchange validated OHLCV CSV."""

from itertools import islice
import os
from pathlib import Path
import tempfile

import pandas as pd

from pricegenerator.config import COUNT_MODEL_ID, GenerationConfig
from pricegenerator.extended_models import (
    BootstrapConfig, ScriptedConfig, _BootstrapManifest, _BootstrapRows, _CheckManifest,
    _PositivePrices, _ScriptedManifest, _ScriptedRows,
)
from pricegenerator.scenario import Fingerprint, _ManifestFromFingerprint, _NewFingerprint, _ReplayConfig, _UpdateFingerprint
from pricegenerator.io import _CheckCountVolume, _WriteCanonicalCSV
from pricegenerator.market_data import OHLCV_COLUMNS, TimestampRange, ValidateOHLCV
from pricegenerator.models import GenerateBatches


def GenerateChunks(config, *, chunk_size=10_000, reference=None):
    """Yield canonical chunks preserving the exact complete-generation sequence.

    A single batch iterator owns all model and RNG state for this invocation.
    Chunk size changes memory use, never stochastic consumption or timestamps.
    Validation occurs when iteration begins, before the first chunk is emitted.
    """

    if type(chunk_size) is not int or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer, never a boolean")

    if isinstance(config, BootstrapConfig) != (reference is not None):
        raise ValueError("Bootstrap generation requires a reference. Other models reject it.")

    if isinstance(config, GenerationConfig):
        batches = GenerateBatches(config, batch_size=chunk_size)
        count = config.horizon

    elif isinstance(config, BootstrapConfig):
        rows = _BootstrapRows(reference, config, chunk_size)
        batches = _RowBatches(rows, min(chunk_size, config.count))
        count = config.count

    elif isinstance(config, ScriptedConfig):
        rows = _ScriptedRows(config)
        batches = _RowBatches(rows, min(chunk_size, config.count))
        count = config.count

    else:
        raise TypeError("GenerateChunks requires a GenerationConfig, BootstrapConfig or ScriptedConfig")

    offset = 0
    start_ns = pd.Timestamp(config.start).value

    for values in batches:
        frame = pd.DataFrame(values, columns=OHLCV_COLUMNS[1:], dtype="float64")

        if not isinstance(config, GenerationConfig):
            _PositivePrices(frame)

        start = pd.Timestamp(start_ns + offset * config.timeframe_seconds * 1_000_000_000, unit="ns", tz="UTC")
        frame.insert(0, "datetime", TimestampRange(start, len(values), config.timeframe_seconds))
        offset += len(values)

        yield ValidateOHLCV(frame, timeframe_seconds=config.timeframe_seconds, allow_gaps=False)

    if offset != count:
        raise RuntimeError("The generation model stopped before the configured horizon")


def _RowBatches(rows, chunk_size):
    """Partition a stateful extended model without restarting its iterator."""

    while batch := list(islice(rows, chunk_size)):
        yield batch


def WriteCSVChunks(chunks, destination, *, timeframe_seconds=None, allow_gaps=True, volume_as_count=False):
    """Atomically replace a CSV path after validating every chunk and boundary.

    An existing destination survives iteration, validation, writing, flushing,
    and replacement failures. A temporary file in the destination directory is
    removed on failure. The destination's parent directory must already exist.
    """

    path = Path(destination)
    temporary_path = None
    previous_timestamp = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            _WriteCanonicalCSV(ValidateOHLCV(pd.DataFrame(columns=OHLCV_COLUMNS)), stream)

            for chunk in chunks:
                canonical = ValidateOHLCV(
                    chunk, timeframe_seconds=timeframe_seconds, allow_gaps=allow_gaps,
                )

                if canonical.empty:
                    continue

                if previous_timestamp is not None:
                    boundary = canonical.iloc[:1].copy()
                    previous = boundary.copy()
                    previous.loc[previous.index[0], "datetime"] = previous_timestamp
                    ValidateOHLCV(
                        pd.concat([previous, boundary], ignore_index=True),
                        timeframe_seconds=timeframe_seconds, allow_gaps=allow_gaps,
                    )

                previous_timestamp = canonical.datetime.iloc[-1]
                _CheckCountVolume(canonical, volume_as_count)
                _WriteCanonicalCSV(canonical, stream, header=False, volume_as_count=volume_as_count)

            # Reject invalid policies even when the supplied iterator is empty.
            ValidateOHLCV(
                pd.DataFrame(columns=OHLCV_COLUMNS),
                timeframe_seconds=timeframe_seconds, allow_gaps=allow_gaps,
            )
            stream.flush()
            os.fsync(stream.fileno())

        os.replace(temporary_path, path)
        temporary_path = None

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _Stream(config, destination, chunk_size, reference, progress, *, expected=None, record=True):
    """Finish integrity checks inside the atomic writer, before publishing a path."""

    digest = _NewFingerprint() if record else None
    total = config.horizon if isinstance(config, GenerationConfig) else config.count

    def CheckedChunks():
        """Update progress only after the corresponding CSV rows have been written."""

        completed = 0

        for chunk in GenerateChunks(config, chunk_size=chunk_size, reference=reference):
            if digest is not None:
                _UpdateFingerprint(digest, chunk)

            yield chunk
            completed += len(chunk)

            if progress is not None:
                progress(completed, total)

        if completed != total:
            raise ValueError("Generated row count differs from the configured horizon")

        if expected is not None and digest.hexdigest() != expected:
            raise ValueError("replayed data fingerprint does not match the manifest")

    WriteCSVChunks(
        CheckedChunks(), destination, timeframe_seconds=config.timeframe_seconds, allow_gaps=False,
        volume_as_count=isinstance(config, GenerationConfig) and config.model == COUNT_MODEL_ID,
    )

    return digest.hexdigest() if digest is not None else None


def ExportScenario(config, destination, *, chunk_size=10_000, reference=None, progress=None):
    """Write one CSV atomically and return the manifest without retaining the series.

    Pass the training table only for BootstrapConfig. The optional callback receives
    completed and total candle counts. Raising cancels the pending replacement.
    """

    if isinstance(config, BootstrapConfig):
        if reference is None:
            raise ValueError("Bootstrap generation requires a reference")

        manifest = _BootstrapManifest(reference, config, "")

    elif isinstance(config, ScriptedConfig):
        manifest = _ScriptedManifest(config, "")

    elif isinstance(config, GenerationConfig):
        manifest = _ManifestFromFingerprint(config, "")

    else:
        raise TypeError("Unsupported scenario configuration")

    key = "fingerprint" if isinstance(config, GenerationConfig) else "output_fingerprint"
    manifest[key] = _Stream(config, destination, chunk_size, reference, progress)

    return manifest


def ReplayToCSV(manifest, destination, *, chunk_size=10_000, strict_environment=True, reference=None, progress=None):
    """Regenerate recorded data in chunks, preserving the destination on mismatch."""

    if not isinstance(manifest, dict):
        raise ValueError("manifest JSON must be an object")

    model = manifest.get("model")

    if model == "bootstrap_v1":
        manifest = _CheckManifest(manifest, model, "numpy.PCG64", strict_environment=strict_environment)

        if reference is None or Fingerprint(reference) != manifest["source_fingerprint"]:
            raise ValueError("Bootstrap reference differs from manifest")

        config = BootstrapConfig.FromDict(manifest["config"])
        expected = manifest["output_fingerprint"]

    elif model == "scripted_v1":
        manifest = _CheckManifest(manifest, model, "none", strict_environment=strict_environment)
        config = ScriptedConfig.FromDict(manifest["config"])
        expected = manifest["output_fingerprint"]

    else:
        config = _ReplayConfig(manifest, strict_environment=strict_environment)
        expected = manifest["fingerprint"]

    if not isinstance(expected, str) or len(expected) != 64:
        raise ValueError("Invalid output fingerprint")

    _Stream(config, destination, chunk_size, reference, progress, expected=expected)
