"""Check the optional storage experiment without adding Arrow to the core test gate."""

import json
import sys

import pandas as pd
import pytest

from pricegenerator import CreateManifest, Fingerprint, Generate, GenerationConfig, Replay
from pricegenerator.config import MAX_VOLUME_COUNT
from tools import benchmark_parquet as study


def test_MissingDependencyAndInvalidArguments(monkeypatch, capsys):
    """Report a missing research dependency only for a valid benchmark request."""

    monkeypatch.setattr("sys.argv", ["benchmark_parquet", "--repeats", "0"])

    with pytest.raises(SystemExit) as failure:
        study.Main()

    assert failure.value.code == 2
    assert "must be positive" in capsys.readouterr().err

    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)
    monkeypatch.setattr("sys.argv", ["benchmark_parquet"])

    with pytest.raises(SystemExit) as failure:
        study.Main()

    assert failure.value.code == 2
    assert "Install pyarrow" in capsys.readouterr().err


def test_ReportMatchesExistingReplay(monkeypatch, capsys):
    """Match the experiment's candles to the unmodified manifest and replay path."""

    pytest.importorskip("pyarrow.parquet")
    monkeypatch.setattr("sys.argv", ["benchmark_parquet", "--rows", "17", "--repeats", "1"])
    study.Main()
    report = json.loads(capsys.readouterr().out)
    manifest = CreateManifest(GenerationConfig.FromDict(report["config"]))
    assert report["fingerprint"] == manifest["fingerprint"] == Fingerprint(Replay(manifest))
    assert {row["format"] for row in report["samples"]} == {"csv", "parquet"}


@pytest.mark.parametrize("counts,volumes", [
    (True, [0, 1, MAX_VOLUME_COUNT]),
    (False, [0.0, 0.1, 123.00000000000001]),
])
def test_PairedStoragePreservesCanonicalValues(counts, volumes):
    """Exercise exact submicrosecond instants across the epoch and both volume types."""

    pytest.importorskip("pyarrow.parquet")
    frame = Generate(GenerationConfig(horizon=3))
    frame["datetime"] = pd.to_datetime([-1, 0, 1], unit="ns", utc=True)
    frame["volume"] = volumes
    original = frame.copy(deep=True)
    report = study.Measure(frame, counts, 2)
    pd.testing.assert_frame_equal(frame, original, check_exact=True)
    assert report["fingerprint"] == Fingerprint(original)
    assert [row["format"] for row in report["samples"]] == ["csv", "parquet", "parquet", "csv"]

    for row in report["samples"]:
        assert row["bytes"] > 0 and len(row["sha256"]) == 64
        assert row["read_seconds"] >= 0 and row["write_seconds"] >= 0


@pytest.mark.parametrize("volume", [0.5, MAX_VOLUME_COUNT + 1])
def test_CountExportRejectsLossyConversion(tmp_path, volume):
    """Reject an invalid count before writing a file."""

    pytest.importorskip("pyarrow.parquet")
    frame = Generate(GenerationConfig(horizon=1))
    frame["volume"] = volume
    path = tmp_path / "invalid.parquet"

    with pytest.raises(ValueError, match="Count volume"):
        study.WriteParquet(frame, path, True)

    assert not path.exists()


def test_ReaderRejectsPrecisionLossAndInvalidVolume(tmp_path):
    """Detect downgraded timestamps, mismatched storage and oversized counts."""

    pytest.importorskip("pyarrow.parquet")
    frame = Generate(GenerationConfig(horizon=2))
    path = tmp_path / "input.parquet"
    frame.to_parquet(path, engine="pyarrow", coerce_timestamps="us")

    with pytest.raises(ValueError, match="storage type"):
        study.ReadParquet(path, False)

    study.WriteParquet(frame, path, False)

    with pytest.raises(ValueError, match="storage type"):
        study.ReadParquet(path, True)

    frame["volume"] = MAX_VOLUME_COUNT + 1
    frame.to_parquet(path, engine="pyarrow", version="2.6")

    with pytest.raises(ValueError, match="exceeds"):
        study.ReadParquet(path, True)


def test_RoundTripMismatchAbortsMeasurement(monkeypatch):
    """Prevent reporting corrupted data as a successful timing sample."""

    frame = Generate(GenerationConfig(horizon=3))
    monkeypatch.setattr(study, "ReadCSV", lambda path: frame.iloc[:2])

    with pytest.raises(RuntimeError, match="changed the canonical fingerprint"):
        study.Measure(frame, True, 1)
