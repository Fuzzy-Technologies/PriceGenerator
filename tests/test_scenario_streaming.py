"""Verify compiled scenarios through canonical chunking, CSV and exact replay."""

from datetime import datetime, timedelta, timezone
import json

import pandas as pd
import pytest

from pricegenerator.io import ReadCSV
from pricegenerator.market_data import OHLCVError
from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios import CompileScenario, EventSpec, PhaseSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.streaming import ExportScenario, GenerateChunks, ReplayToCSV


CHUNK_SIZES = (1, 37, 48, 10_000)


def _TargetPlan(lengths=(50, 100, 150)):
    """Compile the reference deterministic target scenario with explicit seed zero."""

    return CompileScenario(ScenarioSpec(tuple(
        PhaseSpec(length, target_fraction=target) for length, target in zip(lengths, (0.08, -0.06, 0), strict=True)
    ), seed=0))


def _SessionWavesPlan():
    """Prepare a session restart after a closure outside the first session's grid."""

    start = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)
    restart = start + timedelta(days=4, minutes=30)
    clock = SessionClockSpec((SessionWindow(start, start + timedelta(hours=37)),
                              SessionWindow(restart, restart + timedelta(hours=40))))
    phases = (PhaseSpec(37, drift_log_return_per_bar=0.005), PhaseSpec(21, drift_log_return_per_bar=-0.006),
              PhaseSpec(19, drift_log_return_per_bar=0))
    events = (EventSpec("opening_gap", 37, -0.07), EventSpec("volatility_multiplier", 37, 3, bars=20),
              EventSpec("volume_multiplier", 37, 2, bars=3))

    return CompileScenario(ScenarioSpec(phases, clock=clock, events=events, seed=0))


@pytest.mark.parametrize("plan_factory", [_TargetPlan, _SessionWavesPlan])
def test_ExportAndReplayAreByteIdenticalAcrossPlanChunkSizes(tmp_path, plan_factory):
    """Persist independent run evidence and compare every supported chunk geometry."""

    plan = plan_factory()
    source = tmp_path / "reference.csv"
    manifest = ExportScenario(plan, source)
    expected = source.read_bytes()
    frame = ReadCSV(source)

    assert manifest["kind"] == "scenario_run" and manifest["manifest_version"] == 1, "A plan was exported as a legacy manifest"
    assert manifest["plan_fingerprint"] == plan.fingerprint, "The run lost its compiled plan identity"
    assert manifest["plan"] == plan.ToDict(), "The run lost resolved inputs, clock or draws"
    assert manifest["output_fingerprint"] == Fingerprint(frame), "The run did not fingerprint its CSV candles"
    assert len(frame) == plan.horizon and str(frame["datetime"].dt.tz) == "UTC", "Export changed the horizon or timezone"

    for size in CHUNK_SIZES:
        destination = tmp_path / f"export-{size}.csv"
        other_manifest = ExportScenario(plan, destination, chunk_size=size)
        replay = tmp_path / f"replay-{size}.csv"
        ReplayToCSV(json.loads(json.dumps(manifest)), replay, chunk_size=size)

        assert other_manifest == manifest, f"Chunk size {size} changed run provenance"
        assert destination.read_bytes() == replay.read_bytes() == expected, f"CSV bytes changed at chunk size {size}"

    if plan.model == "scripted_v1":
        assert frame["close"].iloc[[49, 149, 299]].tolist() == pytest.approx((108, 101.52, 101.52), rel=1e-10)

    else:
        assert frame["datetime"].iloc[37] == plan.clock.windows[1].start, "The first post-closure bar changed"
        opening, previous_close = frame["open"].iloc[37], frame["close"].iloc[36]
        assert opening / previous_close == pytest.approx(0.93, rel=1e-12), "The gap failed at the session boundary"
        assert frame["open"].iloc[38] == frame["close"].iloc[37], "The opening gap continued into the next bar"


def test_BoundedPrefixMatchesExportAcrossTheFirstPhaseTransition(tmp_path):
    """Keep the phase cursor for the full plan when only preview bars are read."""

    plan = _TargetPlan((37, 21, 19))
    preview = GenerateChunks(plan, chunk_size=48)
    frame = next(preview)
    preview.close()
    output = tmp_path / "full.csv"
    ExportScenario(plan, output, chunk_size=37)

    assert len(frame) == 48 and plan.horizon == 77, "Preview changed the full horizon"
    assert frame["close"].iloc[36] == pytest.approx(108, rel=1e-10), "Preview missed the cumulative first phase close"
    assert frame["close"].iloc[37] < frame["close"].iloc[36], "Preview missed the falling phase transition"
    pd.testing.assert_frame_equal(frame, ReadCSV(output).iloc[:48], check_exact=True)


def test_LargePlanOnlyProducesRequestedPrefix(monkeypatch):
    """Verify the model consumes a bounded prefix rather than preparing the horizon."""

    from pricegenerator.models import GenerateWavesBatches

    plan = CompileScenario(ScenarioSpec((PhaseSpec(1_000_000, drift_log_return_per_bar=0),)))
    requests = []

    def TrackBatches(compiled, *, batch_size):
        """Track production to detect extra batches pulled during preview."""

        assert compiled is plan, "Streaming recompiled a smaller plan for its prefix"

        for batch in GenerateWavesBatches(compiled, batch_size=batch_size):
            requests.append(len(batch))

            yield batch

    monkeypatch.setattr("pricegenerator.streaming.GenerateWavesBatches", TrackBatches)
    preview = GenerateChunks(plan, chunk_size=17)
    frame = next(preview)
    preview.close()

    assert len(frame) == 17 and requests == [17], "Preview requested additional model rows"


@pytest.mark.parametrize("tamper", ["resolved clock", "draw scheme", "output"])
def test_ReplayRejectsTamperedEvidenceBeforeReplacingDestination(tmp_path, tamper):
    """Keep an existing CSV intact even when output verification fails at exhaustion."""

    plan = _SessionWavesPlan()
    existing = tmp_path / "existing.csv"
    manifest = ExportScenario(plan, existing, chunk_size=37)
    expected = existing.read_bytes()

    if tamper == "resolved clock":
        clock = manifest["plan"]["configuration"]["clock"]
        clock["windows"][1]["start"] = "2026-01-05T10:30:00+00:00"
        clock["windows"][1]["end"] = "2026-01-07T02:30:00+00:00"
        message = "plan identity"

    elif tamper == "draw scheme":
        manifest["plan"]["draw_scheme"] = "different"
        message = "plan identity"

    else:
        manifest["output_fingerprint"] = "1" * 64
        message = "replayed data fingerprint"

    with pytest.raises(ValueError, match=message):
        ReplayToCSV(manifest, existing, chunk_size=48, strict_environment=False)

    assert existing.read_bytes() == expected, "Unverified replay replaced the destination"
    assert set(tmp_path.iterdir()) == {existing}, "Failed replay left a temporary artifact"


@pytest.mark.parametrize("operation", ["export", "replay"])
def test_CancelledPlanWritesKeepTheExistingDestination(tmp_path, operation):
    """Cancel after a pending chunk and verify progress and filesystem cleanup."""

    plan = _TargetPlan((37, 21, 19))
    destination = tmp_path / "existing.csv"
    manifest = ExportScenario(plan, destination)
    expected = destination.read_bytes()
    progress = []

    def Cancel(completed, total):
        """Terminate while the old destination is still visible."""

        progress.append((completed, total))
        assert destination.read_bytes() == expected, "The partial run escaped its staging file"

        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        if operation == "export":
            ExportScenario(plan, destination, chunk_size=48, progress=Cancel)

        else:
            ReplayToCSV(manifest, destination, chunk_size=48, progress=Cancel)

    assert progress == [(48, 77)], "Cancellation callback observed the wrong progress"
    assert destination.read_bytes() == expected, "Cancelled run replaced the destination"
    assert set(tmp_path.iterdir()) == {destination}, "Cancelled run left a staging file"


def test_IncompletePlanRowsNeverPublish(tmp_path, monkeypatch):
    """Detect an early model stop before any series is committed."""

    plan = _SessionWavesPlan()
    destination = tmp_path / "missing.csv"

    def TruncatedBatches(compiled, *, batch_size):
        """Simulate a model that stops before its compiled horizon."""

        yield [(100, 101, 99, 100, 1000)]

    monkeypatch.setattr("pricegenerator.streaming.GenerateWavesBatches", TruncatedBatches)

    with pytest.raises(OHLCVError, match="missing row 2"):
        ExportScenario(plan, destination, chunk_size=37)

    assert not list(tmp_path.iterdir()), "Incomplete model output created a destination or left staging files"


def test_PlanStreamingRejectsAnUnrelatedReference(tmp_path):
    """Require only the compiled plan when exporting and replaying its own run."""

    plan = _TargetPlan((1, 1, 1))
    destination = tmp_path / "plan.csv"
    manifest = ExportScenario(plan, destination)
    reference = ReadCSV(destination)
    previous = destination.read_bytes()

    with pytest.raises(ValueError, match="Other models reject it"):
        next(GenerateChunks(plan, reference=reference))

    with pytest.raises(ValueError, match="Other models reject it"):
        ReplayToCSV(manifest, destination, reference=reference)

    assert destination.read_bytes() == previous, "An unsupported reference affected an existing run"
