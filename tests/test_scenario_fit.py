"""Verify the parameter-only workflow and the separate reference-bound mode."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from pricegenerator.cli import Main
from pricegenerator.scenarios import CompileScenario, ScenarioSpec
from pricegenerator.scenarios.fit import FitScenario, SaveFit
from pricegenerator.scenarios.history import ReadPriceHistory
from pricegenerator.streaming import ExportScenario


@pytest.fixture
def history(tmp_path):
    """Use a short training path with deterministic turns and variable activity."""

    first = datetime(2026, 4, 17, tzinfo=timezone.utc)
    rows = ["datetime,open,high,low,close,volume"]
    prior = 100

    for index in range(60):
        start = first + timedelta(minutes=index)
        close = prior + (1 if index < 19 else -1 if index < 43 else 0)
        rows.append(f"{start.isoformat()},{prior},{max(prior, close) + 1},{min(prior, close) - 1},{close},{index + 10}")
        prior = close

    path = tmp_path / "training set.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    return path


@pytest.mark.parametrize("mode", ["shape", "statistical"])
def test_PortableParameterOnlyScenario(history, tmp_path, monkeypatch, mode):
    """Move only the preset outside its source directory and require matching CSV."""

    direct = FitScenario(history, mode=mode)
    options = [] if mode == "statistical" else ["--mode", "shape"]
    saved = tmp_path / "preset.json"
    evidence = tmp_path / "evidence.json"
    assert Main(["fit", "--reference", str(history), "--output", str(saved), "--diagnostics", str(evidence), *options]) == 0
    expected = CompileScenario(direct.spec)
    assert expected.seed == 0 and expected.horizon == 60 and expected.initial_price == 100
    assert CompileScenario(ScenarioSpec.FromDict(json.loads(saved.read_text()))) == expected
    assert json.loads(evidence.read_text()) == direct.Diagnostics()
    assert direct.Diagnostics()["reference_required"] is False
    assert str(history) not in saved.read_text()
    assert "source_sha256" not in saved.read_text()

    folder = tmp_path / "portable"
    folder.mkdir()
    history.unlink()
    saved.rename(folder / saved.name)
    monkeypatch.chdir(folder)
    assert list(folder.iterdir()) == [folder / saved.name]
    Main(["generate", "--config", saved.name, "--output", "new.csv", "--manifest", "run.json", "--chunk-size", "37"])
    ExportScenario(expected, "direct.csv", chunk_size=1)
    Main(["replay", "run.json", "--output", "again.csv"])
    assert Path("new.csv").read_bytes() == Path("direct.csv").read_bytes() == Path("again.csv").read_bytes()


def test_EstimationAndGenerationSeedsAreIndependent(history):
    """Changing the path seed preserves estimates and edited boundaries."""

    first = FitScenario(history, seed=0, boundaries=(0, 20, 40, 60))
    second = FitScenario(history, seed=42, boundaries=(0, 20, 40, 60))

    assert first.spec.seed != second.spec.seed
    assert first.spec.phases == second.spec.phases
    assert first.Diagnostics()["statistics"] == second.Diagnostics()["statistics"]
    assert first.Diagnostics()["shape"]["boundaries"] == [0, 20, 40, 60]


def test_BlocksRequireIdenticalTraining(history, tmp_path):
    """Never fall back to another generator when training inputs are absent or edited."""

    saved = str(tmp_path / "bound.json")
    destination = tmp_path / "test.csv"
    run = str(tmp_path / "run.json")
    Main(["fit", "--mode", "blocks", "--block-length", "7", "--reference", str(history), "--output", saved])
    generate = ["generate", "--config", saved, "--output", str(destination), "--manifest", run]
    replay = ["replay", run, "--output", str(destination)]
    reference = ["--reference", str(history)]
    Main([*generate, *reference, "--chunk-size", "1"])
    data = destination.read_bytes()
    Main([*replay, *reference, "--chunk-size", "37"])
    assert destination.read_bytes() == data

    history.write_text(history.read_text().replace(",10\n", ",1000\n"))
    destination.write_bytes(b"old")

    for options in (generate, replay, [*generate, *reference], [*replay, *reference], [*generate, *reference, "--seed", "0"]):
        with pytest.raises(SystemExit) as failure:
            Main(options)

        assert failure.value.code == 2 and destination.read_bytes() == b"old"


def test_FitNeverOverwritesOrPublishesPartialFiles(history, tmp_path, monkeypatch):
    """Simulate another process claiming the output between staging and publication."""

    from pricegenerator.scenarios import fit

    target = tmp_path / "market.json"
    report = tmp_path / "observations.json"
    answer = FitScenario(history, mode="shape")
    original_link = fit.os.link

    def Race(source, destination):
        if destination == target:
            target.write_bytes(b"another writer")

        original_link(source, destination)

    monkeypatch.setattr(fit.os, "link", Race)

    with pytest.raises(FileExistsError):
        SaveFit(answer, target, diagnostics=report)

    assert target.read_bytes() == b"another writer"
    assert not report.exists() and not list(tmp_path.glob(".*.tmp"))

    with pytest.raises(FileExistsError):
        SaveFit(answer, target)

    with pytest.raises(SystemExit):
        Main(["fit", "--reference", str(history), "--output", str(history)])

    history.write_bytes(b"invalid CSV")

    with pytest.raises(SystemExit):
        Main(["fit", "--reference", str(history), "--output", str(report)])

    assert not report.exists()


def test_MissingVolumeIsNotReportedAsAnObservation(history):
    """Retain explicitly absent volume in the report and identify assumed controls."""

    rows = [line.rsplit(",", 1)[0] for line in history.read_text().splitlines()]
    history.write_text("\n".join(rows) + "\n")
    result = FitScenario(ReadPriceHistory(history))
    statistics = result.Diagnostics()["statistics"]

    assert statistics["volume_unit"] is None

    for phase in statistics["phases"]:
        controls = [control for control in phase["controls"] if control["name"].startswith("volume_")]

        assert controls and all(item["source"] == "fixed" and item["reason"] for item in controls)


def test_ImpossibleScriptedWickCannotProduceABrokenPreset(history, tmp_path):
    """Reject finite observations whose deterministic upper wick would overflow."""

    import sys

    rows = history.read_text().splitlines()
    maximum = sys.float_info.max
    extreme = [line.split(",")[0] + f",{maximum},{maximum},{maximum},{maximum},1" for line in rows[1:13]]
    history.write_text("\n".join([rows[0], *extreme]) + "\n")
    output = tmp_path / "invalid.json"

    with pytest.raises(ValueError, match="price or wick"):
        FitScenario(history, mode="shape")

    with pytest.raises(SystemExit) as failure:
        Main(["fit", "--mode", "shape", "--reference", str(history), "--output", str(output)])

    assert failure.value.code == 2 and not output.exists()
