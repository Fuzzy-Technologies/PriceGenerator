"""Verify joint block observations independently of chunk and path scheduling."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pandas as pd
import pytest

from pricegenerator.scenarios import RegularClockSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.blocks import BindSessionBlocks, ExportBlocks, GenerateBlockChunks, LoadBlockPlan, ReplayBlocks
from pricegenerator.scenarios.history import ConstantVolume, ReadPriceHistory, ReadReference


def _History(tmp_path, *, price_only=False, regular=False):
    """Use volume as a row ID and double each opening price after every closure."""

    start = datetime(2026, 3, 5, 9, tzinfo=timezone.utc)
    clock = RegularClockSpec(start) if regular else SessionClockSpec(tuple(
        SessionWindow(start + timedelta(days=d), start + timedelta(days=d, hours=4)) for d in range(3)
    ))
    lines = ["datetime,open,high,low,close" + ("" if price_only else ",volume")]
    previous = 100

    for i in range(12):
        instant = start + (timedelta(hours=i) if regular else timedelta(days=i // 4, hours=i % 4))
        opening = previous * (2 if not regular and i in (4, 8) else 1)
        previous = opening + i
        line = f"{instant.isoformat()},{opening},{previous + 4},{opening - 3},{previous}"
        lines.append(line if price_only else f"{line},{i}")

    source = tmp_path / "training.csv"
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return (ReadPriceHistory if price_only else ReadReference)(source, clock=clock)


def test_AlignedJointObservationsAcrossClosuresAndChunks(tmp_path):
    """Reconstruct each chosen source candle from its unique volume and prior close."""

    history = _History(tmp_path)
    source = history.Frame()
    plan = BindSessionBlocks(history, block_length=3, seed=7)
    assert plan.initial_price == source.close.iat[-1]

    for size in (1, 2, 5, 37):
        path = pd.concat(GenerateBlockChunks(plan, history, chunk_size=size), ignore_index=True)
        assert path.datetime.equals(source.datetime)
        previous = plan.initial_price

        for i, row in enumerate(path.itertuples()):
            index = int(row.volume)
            assert 0 < index < len(source)
            assert (index in (4, 8)) == (i in (4, 8)), "A closure was sampled at an ordinary transition"

            for name in ("open", "high", "low", "close"):
                expected = source[name].iat[index] / source.close.iat[index - 1]
                assert getattr(row, name) / previous == pytest.approx(expected)

            previous = row.close

        if size == 1:
            baseline = path

        else:
            pd.testing.assert_frame_equal(path, baseline, check_exact=True)


def test_PathOrderAndBlockLength(tmp_path):
    """A path index is independent of request order, while blocks retain adjacency."""

    history = _History(tmp_path, regular=True)

    def Sample(index, size):
        plan = BindSessionBlocks(history, seed=0, path_index=index, horizon=103, block_length=size)

        return tuple(v for group in GenerateBlockChunks(plan, history, chunk_size=17) for v in group.volume)

    def Adjacent(path):
        return sum(b == a + 1 for a, b in zip(path, path[1:]))

    ordered = {i: Sample(i, 5) for i in range(4)}
    assert ordered == {i: Sample(i, 5) for i in reversed(range(4))}
    assert len(set(ordered.values())) == 4
    assert min(map(Adjacent, ordered.values())) > max(Adjacent(Sample(i, 1)) for i in ordered)


def test_BlockManifestChecksSourceAndOutputBeforeReplacement(tmp_path):
    """Preserve old contents on drift, cancellation, tampering and source replacement."""

    history = _History(tmp_path)
    plan = BindSessionBlocks(history, seed=0, block_length=4)
    output = tmp_path / "result.csv"
    manifest = json.loads(json.dumps(ExportBlocks(plan, history, output, chunk_size=1)))
    data = output.read_bytes()
    ReplayBlocks(manifest, history, output, chunk_size=5)
    assert output.read_bytes() == data

    for field in ("reference_sha256", "profile_fingerprint", "training_fingerprint", "reference_calendar", "clock", "model"):
        with pytest.raises(ValueError, match="identity"):
            LoadBlockPlan(dict(manifest["plan"], **{field: "other"}), history)

    output.write_bytes(b"old")

    for field in ("plan_fingerprint", "output_fingerprint", "library_version"):
        with pytest.raises(ValueError):
            ReplayBlocks(dict(manifest, **{field: "0" * 64}), history, output)

    with pytest.raises(ValueError, match="identity"):
        ReplayBlocks(manifest, replace(history, source_sha256="b" * 64), output)

    def Cancel(done, total):
        assert done == 2 and total == 12

        raise InterruptedError

    with pytest.raises(InterruptedError):
        ExportBlocks(plan, history, output, progress=Cancel, chunk_size=2)

    assert output.read_bytes() == b"old"
    assert not list(tmp_path.glob(".*.tmp"))


def test_NoImplicitActivityAndNoFabricatedClosure(tmp_path):
    """Missing volume requires explicit units and a closure needs observed evidence."""

    history = _History(tmp_path, price_only=True, regular=True)

    with pytest.raises(ValueError, match="volume"):
        BindSessionBlocks(history)

    plan = BindSessionBlocks(history, volume_policy=ConstantVolume(42, "simulated counts"))
    assert next(GenerateBlockChunks(plan, history)).volume.eq(42).all()
    sessions = _History(tmp_path)

    with pytest.raises(ValueError, match="matching transition"):
        list(GenerateBlockChunks(replace(plan, clock=sessions.clock), history))

    with pytest.raises(ValueError, match="identity"):
        LoadBlockPlan(plan.ToDict(), history, clock=sessions.clock)


@pytest.mark.parametrize(("start", "end"), [(1e-300, 1e300), (1e300, 1e-300)])
@pytest.mark.parametrize("factor", [1., 2.])
def test_RepresentablePriceDespiteExtremeIntermediateRatio(tmp_path, start, end, factor):
    """The actual quote can be representable even when the ratio alone is not."""

    source = tmp_path / "large move.csv"
    source.write_text(
        "datetime,open,high,low,close,volume\n"
        f"2025-01-01T00:00:00Z,{start},{start},{start},{start},1\n"
        f"2025-01-02T00:00:00Z,{end},{end},{end},{end},2\n",
        encoding="utf-8",
    )
    history = ReadReference(source)
    plan = BindSessionBlocks(history, horizon=1, initial_price=start * factor)
    first = next(GenerateBlockChunks(plan, history))

    assert first.close.iat[0] == pytest.approx(end * factor, rel=1e-15, abs=0)
