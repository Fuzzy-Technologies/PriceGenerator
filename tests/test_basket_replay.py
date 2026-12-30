"""Exercise the basket artifacts through an offline replay and adverse inputs."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pandas as pd
import pytest

from pricegenerator.io import ReadCSV
from pricegenerator.scenarios.basket import BasketEvent, BasketInstrument, BasketSpec
from pricegenerator.scenarios.basket_replay import ExportBasket, ReadBasket, ReplayBasket
from pricegenerator.scenarios.clock import ScenarioClock
from pricegenerator.scenarios.spec import SessionClockSpec, SessionWindow
from tools.basket_experiment import PairedReturns


def _Spec():
    """Use risky ID text and a real calendar closure in a small offline bundle."""

    start = datetime(2026, 2, 6, 13, tzinfo=timezone.utc)
    resume = start + timedelta(days=3)
    windows = (SessionWindow(start, start + timedelta(minutes=5)),
               SessionWindow(resume, resume + timedelta(minutes=5)))
    instruments = (BasketInstrument(instrument_id="zero/neutral", loading=0),
                   BasketInstrument(instrument_id="two", loading=-.8),
                   BasketInstrument(instrument_id="one", loading=.7))
    events = (BasketEvent(kind="market_factor", start_bar=3, bars=3, shift=2),
              BasketEvent(kind="instrument_return", instrument_id="one", start_bar=7, shift=.07))

    return BasketSpec(instruments=instruments, events=events, clock=ScenarioClock(SessionClockSpec(windows, 60), 10))


def _Bytes(directory):
    """Compare every artifact byte, including the manifest."""

    return {path.name: path.read_bytes() for path in directory.iterdir()}


def test_OfflineBasketReplayAcrossInputOrderAndChunkSizes(tmp_path):
    """Read separate aligned CSVs and reproduce the whole bundle in another directory."""

    spec = _Spec()
    source = tmp_path / "source"
    destination = tmp_path / "replay"
    exported = ExportBasket(spec, source, chunk_size=4)
    restored, manifest, frames = ReadBasket(source)
    reordered = replace(restored, instruments=restored.instruments[::-1], events=restored.events[::-1])
    replayed = ReplayBasket(source, destination, spec=reordered, chunk_size=7)

    assert restored == spec and replayed == exported == manifest
    assert _Bytes(source) == _Bytes(destination), "Reordered inputs or chunks changed artifact bytes"
    assert set(_Bytes(source)) == {"basket-manifest.json", *(f"instrument-{n:03}.csv" for n in range(3))}
    assert manifest["artifacts"]["zero/neutral"]["file"] == "instrument-002.csv"
    assert len(manifest["provenance"]["calendar_fingerprint"]) == 64
    assert set(manifest["provenance"]["streams"]["residual_seeds"]) == set(frames)

    for identifier, frame in frames.items():
        path = source / manifest["artifacts"][identifier]["file"]
        pd.testing.assert_frame_equal(ReadCSV(path), frame, check_exact=True)
        assert frame["datetime"].tolist() == [spec.clock.Instant(bar) for bar in range(10)]

    assert {len(values) for values in PairedReturns(spec, frames).values()} == {9}


def test_NeutralEventsUpdateIdentityAndKeepEveryCSV(tmp_path):
    """Record the two neutral events even though their candles equal control bytes."""

    scenario = _Spec()
    control = ExportBasket(replace(scenario, events=()), tmp_path / "control")
    neutral_spec = replace(scenario, events=tuple(replace(event, shift=0.0) for event in scenario.events))
    neutral = ExportBasket(neutral_spec, tmp_path / "neutral", chunk_size=2)

    assert neutral["identity_sha256"] != control["identity_sha256"], "Neutral events disappeared from provenance"
    assert neutral["artifacts"] == control["artifacts"], "Neutral events perturbed CSV fingerprints"

    for record in control["artifacts"].values():
        filename = record["file"]
        assert (tmp_path / "neutral" / filename).read_bytes() == (tmp_path / "control" / filename).read_bytes()


def test_ReplayRejectsChangedEventAndKeepsExistingOutput(tmp_path):
    """Fail closed on a changed user event and an occupied destination."""

    spec = _Spec()
    source = tmp_path / "source"
    destination = tmp_path / "untouched"
    ExportBasket(spec, source)
    previous = _Bytes(source)
    changed = replace(spec, events=(replace(spec.events[0], shift=3), spec.events[1]))

    with pytest.raises(ValueError, match="specification differs"):
        ReplayBasket(source, destination, spec=changed)

    assert not destination.exists(), "A changed specification created a partial replay"

    with pytest.raises(FileExistsError, match="already exists"):
        ReplayBasket(source, source)

    assert _Bytes(source) == previous, "Replay overwrote the original bundle"


@pytest.mark.parametrize("tamper,diagnostic", [
    ("raw_csv", "byte digest differs"),
    ("canonical_csv", "canonical OHLCV fingerprint differs"),
    ("event", "identity differs"),
    ("file_mapping", "invalid artifact record"),
    ("version", "unsupported"),
])
def test_ReplayRejectsTamperedArtifacts(tmp_path, tamper, diagnostic):
    """Detect artifact modification at the matching provenance or data boundary."""

    source = tmp_path / "source"
    target = tmp_path / "replay"
    manifest = ExportBasket(_Spec(), source, chunk_size=2)
    manifest_path = source / "basket-manifest.json"
    record = manifest["artifacts"]["one"]
    path = source / record["file"]

    if tamper in ("raw_csv", "canonical_csv"):
        body = path.read_bytes().replace(b",1000.0\n", b",1001.0\n", 1)
        path.write_bytes(body)

        if tamper == "canonical_csv":
            record["csv_sha256"] = sha256(body).hexdigest()

    elif tamper == "event":
        manifest["provenance"]["spec"]["events"][0]["shift"] = 0

    elif tamper == "file_mapping":
        record["file"] = "../outside.csv"

    else:
        manifest["manifest_version"] = True

    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match=diagnostic):
        ReplayBasket(source, target)

    assert not target.exists(), "Tampered input published a bundle"


def test_FailedGenerationLeavesNoPublishedFiles(tmp_path):
    """Clean staged chunks when a late event makes a price unrepresentable."""

    spec = _Spec()
    events = (*spec.events, BasketEvent(kind="instrument_return", instrument_id="one", start_bar=9, shift=10000))

    with pytest.raises(ValueError, match="price .* bar 9"):
        ExportBasket(replace(spec, events=events), tmp_path / "partial", chunk_size=2)

    assert not list(tmp_path.iterdir()), "A failed run leaked part of its CSV bundle"


@pytest.mark.parametrize("before,after,key", [
    ('{"artifacts":', '{"artifacts":null,"artifacts":', "artifacts"),
    ('"rows":10', '"rows":10,"rows":10', "rows"),
])
def test_ManifestRejectsRepeatedKeys(tmp_path, before, after, key):
    """Reject ambiguous root and nested fields before comparing provenance."""

    source = tmp_path / "source"
    ExportBasket(_Spec(), source)
    manifest = source / "basket-manifest.json"
    original = manifest.read_text(encoding="utf-8")
    edited = original.replace(before, after, 1)
    assert edited != original
    manifest.write_text(edited, encoding="utf-8")

    with pytest.raises(ValueError, match=f"duplicate basket manifest key: {key}"):
        ReplayBasket(source, tmp_path / "replay")

    assert not (tmp_path / "replay").exists()


def test_ManifestRejectsSymlink(tmp_path):
    """Require the original manifest inside the verified bundle directory."""

    source = tmp_path / "source"
    ExportBasket(_Spec(), source)
    manifest = source / "basket-manifest.json"
    external = manifest.rename(tmp_path / "external.json")

    try:
        manifest.symlink_to(external)

    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")

    with pytest.raises(ValueError, match="manifest must be a regular file"):
        ReplayBasket(source, tmp_path / "replay")

    assert not (tmp_path / "replay").exists()


def test_NumericalZeroVarianceRejectsCorrelation(tmp_path):
    """Reject a valid OHLCV file that provides no variation for a Pearson estimate."""

    source = tmp_path / "flat"
    spec = _Spec()
    assets = tuple(replace(asset, volatility=1e-300) if asset.instrument_id == "zero/neutral" else asset
                   for asset in spec.instruments)
    ExportBasket(replace(spec, instruments=assets), source, chunk_size=5)
    restored, _, frames = ReadBasket(source)

    with pytest.raises(ValueError, match="zero/neutral has zero realized return variance"):
        PairedReturns(restored, frames)
