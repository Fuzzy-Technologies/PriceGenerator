"""Verify paired metrics, deterministic output guards, and isolated workers."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from pricegenerator import GenerationConfig
from tools import benchmark_rng_compare as compare


def Observation(engine, scope):
    """Provide one well-formed transport observation with distinct RNG hashes."""

    digest = ("1" if engine == "python" else "2") * 64
    configuration = GenerationConfig(horizon=3, seed=42, timeframe_seconds=60, rng_engine=engine).ToDict()
    observation = {"configuration": configuration, "library_version": "test", "csv_sha256": digest, "csv_bytes": 100}

    if scope == "full":
        return dict(observation, generate_seconds=1, csv_seconds=2, dataframe_bytes=96,
                    generation_peak_rss_bytes=None, post_csv_peak_rss_bytes=None)

    return dict(observation, atomic_export_seconds=3, row_fingerprint=digest, export_peak_rss_bytes=None)


def test_TotalIsTheMedianOfPairedRuns():
    """Catch the different result from summing two independently sorted stage medians."""

    runs = [
        {"generate_seconds": 1, "csv_seconds": 10},
        {"generate_seconds": 10, "csv_seconds": 1},
        {"generate_seconds": 1, "csv_seconds": 1},
    ]
    assert compare.Summarize("full", runs) == {
        "generate_seconds": 1, "csv_seconds": 1, "generate_and_csv_seconds": 11,
    }, "Combined elapsed time lost the original pairing"


@pytest.mark.parametrize(("field", "value"), [
    ("configuration", {}),
    ("csv_sha256", "invalid"),
    ("row_fingerprint", ""),
    ("csv_bytes", False),
    ("export_peak_rss_bytes", -1),
    ("atomic_export_seconds", float("nan")),
])
def test_RejectCorruptWorkerEvidence(field, value, monkeypatch):
    """Refuse invalid JSON fields even when the subprocess returns success."""

    observation = dict(Observation("pcg64", "streamed"), **{field: value})
    completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(observation))
    monkeypatch.setattr(compare.subprocess, "run", Mock(return_value=completed))

    with pytest.raises(ValueError):
        compare.Run(Path(), "pcg64", "streamed", 3, 3)


@pytest.mark.parametrize(("engine", "field"), [
    ("python", "csv_sha256"), ("pcg64", "csv_sha256"), ("pcg64", "row_fingerprint"),
])
def test_RejectCrossRevisionOutputMismatch(engine, field):
    """Guard each RNG independently without equating unrelated random sequences."""

    cases = {
        scope: {
            name: {source: [Observation(name, scope)] for source in ("baseline", "candidate")}
            for name in compare.ENGINES
        }
        for scope in compare.SCOPES
    }
    compare.CheckOutputs(cases)

    changed = deepcopy(cases)
    changed["streamed"][engine]["candidate"][0][field] = "0" * 64

    with pytest.raises(ValueError, match=engine):
        compare.CheckOutputs(changed)


def test_WorkerFailureBecomesScopedComparisonError(monkeypatch, tmp_path):
    """Preserve the failing scope and omit the machine-specific command path."""

    failed = subprocess.TimeoutExpired([str(tmp_path / "private")], 1)
    monkeypatch.setattr(compare, "Run", Mock(side_effect=failed))

    with pytest.raises(ValueError, match="baseline python full run 1.*timeout") as error:
        compare.Compare(tmp_path, tmp_path, 3, 1, 3)

    assert str(tmp_path) not in str(error.value), "The failure exposed a machine-specific path"


def test_RealWorkersAgreeAcrossFullAndStreamedExport():
    """Run both public export paths using two nonidentical RNG sequences."""

    (compare.ROOT / "build").mkdir(exist_ok=True)

    for engine in compare.ENGINES:
        full = compare.Run(compare.ROOT, engine, "full", 3, 2)
        streamed = compare.Run(compare.ROOT, engine, "streamed", 3, 2)
        assert full["csv_sha256"] == streamed["csv_sha256"], f"The {engine} export paths emitted different CSV bytes"
