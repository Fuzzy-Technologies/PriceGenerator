"""Check that each public scenario spelling has one execution identity."""

from datetime import datetime, timezone
import json

import pytest

from pricegenerator.cli import Main, _Parser, _SeriesConfiguration
from pricegenerator.config import GenerationConfig
from pricegenerator.scenarios import CompileScenario, PhaseSpec, RegularClockSpec, ScenarioSpec


WORDS = "up:50,down:100,sideways:150"
SYMBOLS = r"/:50,\:100,-:150"


def _Resolve(*options):
    """Exercise the actual parser and dispatch with a non-writing destination."""

    arguments = _Parser().parse_args(["generate", "--output", "ignored.csv", *options])

    return _SeriesConfiguration(arguments)


def test_PhaseInputsResolveToOneIdentity(tmp_path):
    """Use literal log drift values as the independent Python oracle."""

    specification = ScenarioSpec((
        PhaseSpec(50, drift_log_return_per_bar=.001),
        PhaseSpec(100, drift_log_return_per_bar=-.001),
        PhaseSpec(150, drift_log_return_per_bar=0),
    ), seed=0, clock=RegularClockSpec(datetime(2025, 6, 1, tzinfo=timezone.utc), 60))
    expected = CompileScenario(specification)
    location = tmp_path / "input scenario.json"
    location.write_text(json.dumps(specification.ToDict()), encoding="utf-8")
    settings = ["--start", "2025-06-01T05:30:00+05:30", "--timeframe-seconds", "60", "--seed", "0"]

    for plan in (
        _Resolve("--config", str(location)),
        _Resolve("--waves", WORDS, *settings),
        _Resolve("--waves", SYMBOLS, "--horizon", "300", *settings),
    ):
        assert plan.ToDict() == expected.ToDict()
        assert plan.fingerprint == expected.fingerprint
        assert plan.seed == 0 and plan.horizon == 300


def test_LegacyOverridesRemainAvailable(tmp_path):
    """Keep the original untagged regime dispatch, including an explicit zero."""

    source = tmp_path / "legacy.json"
    source.write_text(json.dumps(GenerationConfig(seed=5, horizon=10).ToDict()), encoding="utf-8")

    assert _Resolve("--config", str(source), "--horizon", "4", "--seed", "0") == GenerationConfig(seed=0, horizon=4)


@pytest.mark.parametrize("options", [
    ["--waves", WORDS, "--waves", SYMBOLS],
    ["--waves", WORDS, "--config", "another.json"],
    ["--config", "a.json", "--config", "b.json"],
    ["--waves", WORDS, "--horizon", "299"],
    ["--waves", WORDS, "--rng-engine", "pcg64"],
    ["--waves", WORDS, "--reference", "source.csv"],
    ["--waves", WORDS, "--model", "regime_v3"],
    ["--waves", WORDS, "--timeframe-seconds", "0"],
    ["--waves", WORDS, "--start", "2025-01-01"],
    ["--waves", "up:1,unknown:3"],
])
def test_InvalidShorthandPreservesPriorExports(tmp_path, options):
    """Fail before opening either destination or loading a rejected reference."""

    output = tmp_path / "saved.csv"
    manifest = tmp_path / "run.json"
    output.write_bytes(b"old")
    manifest.write_bytes(b"previous run")

    with pytest.raises(SystemExit) as failure:
        Main(["generate", "--output", str(output), "--manifest", str(manifest), *options])

    assert failure.value.code == 2
    assert output.read_bytes() == b"old" and manifest.read_bytes() == b"previous run"


@pytest.mark.parametrize(("contents", "extra", "reason"), [
    ('{"kind":"scenario","kind":"scenario"}', [], "Duplicate"),
    ('{"kind":"scenario","version":1,"phases":[{"bars":2,"bars":3}]}', [], "Duplicate"),
    ('{"kind":"scenario","version":2,"phases":[]}', [], "unsupported"),
    ('{"kind":"scenario_run","version":1,"phases":[]}', [], "unsupported"),
    ('{"kind":"scenario","version":1,"phases":[{"bars":1,"target_fraction":0}]}', ["--seed", "0"], "overriding"),
    ('{"kind":"scenario","version":1,"phases":[]}', ["--model", "bootstrap_v1"], "do not accept"),
    ('{"kind":"scenario","version":1,"phases":[]}', ["--reference", "file.csv"], "do not accept"),
])
def test_TaggedInputNeverFallsBackToRegime(tmp_path, contents, extra, reason):
    """A bad tag, repeated member or disallowed override must be visible."""

    source = tmp_path / "input.json"
    source.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match=reason):
        _Resolve("--config", str(source), *extra)


def test_WaveDefaultsFollowScenarioContract():
    """A one-bar shorthand inherits the documented scenario defaults."""

    assert _Resolve("--waves", "n:1") == CompileScenario(ScenarioSpec((PhaseSpec(1, drift_log_return_per_bar=0),)))
