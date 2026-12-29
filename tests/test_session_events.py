"""Check intervention placement through real CLI, preview, export and replay paths."""

from datetime import datetime, timedelta, timezone
import json
import math
from threading import Event

import pandas as pd
import pytest

from pricegenerator.cli import Main
from pricegenerator.scenarios import CompileScenario, PhaseSpec, ScenarioSpec, SessionClockSpec, SessionWindow
from pricegenerator.scenarios.spec import WaveParameters
from pricegenerator.streaming import GenerateChunks
from pricegenerator.workbench.session import MakePreview, PrepareExport, RunExport


def _Inputs():
    """Close for a weekend at ordinal 15 and intervene at the next opening."""

    friday = datetime(2026, 1, 16, 10, tzinfo=timezone.utc)
    monday = friday + timedelta(days=3)
    clock = SessionClockSpec((
        SessionWindow(friday, friday + timedelta(minutes=15)),
        SessionWindow(monday, monday + timedelta(minutes=45)),
    ), timeframe_seconds=60)
    waves = WaveParameters(gap_probability=0, volume_return_coupling=0)
    baseline = ScenarioSpec((PhaseSpec(60, drift_log_return_per_bar=0, waves=waves),), clock=clock, seed=13)
    when = "2026-01-19T13:00:00+03:00"
    values = baseline.ToDict()
    values["events"] = [
        {"kind": "volume_multiplier", "at": when, "value": 4, "bars": 5},
        {"kind": "opening_gap", "at": when, "value": -.07},
        {"kind": "volatility_multiplier", "at": when, "value": 3, "bars": 20},
    ]

    return baseline, values


def test_ScheduledInterventionsExpireOnceAcrossInterfaces(tmp_path):
    """Check all event ordinals against independently computed candle ratios."""

    baseline, values = _Inputs()
    specification = ScenarioSpec.FromDict(values)
    plan = CompileScenario(specification)
    assert CompileScenario(ScenarioSpec.FromDict(specification.ToDict())) == plan
    normal = pd.concat(GenerateChunks(CompileScenario(baseline), chunk_size=37), ignore_index=True)
    actual = pd.concat(GenerateChunks(plan, chunk_size=7), ignore_index=True)
    assert actual.open.iat[15] / actual.close.iat[14] == pytest.approx(.93)
    assert actual.datetime.iat[15].isoformat() == "2026-01-19T10:00:00+00:00"

    for bar in range(60):
        if bar and bar != 15:
            assert actual.open.iat[bar] == actual.close.iat[bar - 1]

        move = math.log(actual.close.iat[bar] / actual.open.iat[bar])
        ordinary = math.log(normal.close.iat[bar] / normal.open.iat[bar])
        assert move == pytest.approx(ordinary * (3 if 15 <= bar < 35 else 1), abs=1e-13)
        assert actual.volume.iat[bar] / normal.volume.iat[bar] == pytest.approx(4 if 15 <= bar < 20 else 1)

    pd.testing.assert_frame_equal(MakePreview(plan), actual.iloc[:48], check_exact=True)
    preset, csv, replayed = tmp_path / "input.json", tmp_path / "cli.csv", tmp_path / "replay.csv"
    preset.write_text(json.dumps(values), encoding="utf-8")
    Main(["generate", "--config", str(preset), "--output", str(csv), "--chunk-size", "1"])

    for html in (False, True):
        RunExport(PrepareExport(plan, str(tmp_path / "editor"), html=html), Event(), lambda *_: None)

    run = tmp_path / "editor.json"
    manifest = json.loads(run.read_text())
    intervals = manifest["plan"]["event_intervals"]
    assert [(row["start_bar"], row["end_bar"]) for row in intervals] == [(15, 16), (15, 35), (15, 20)]
    assert intervals[1]["expires_at"] == "2026-01-19T10:20:00+00:00"
    Main(["replay", str(run), "--output", str(replayed), "--chunk-size", "48"])
    assert csv.read_bytes() == (tmp_path / "editor.csv").read_bytes() == replayed.read_bytes()
    chart = (tmp_path / "editor.html").read_text(encoding="utf-8")
    assert "opening_gap -7.00%" in chart and "volatility_multiplier ends" in chart


@pytest.mark.parametrize("at", [
    "2026-01-17T10:01:00Z", "2026-01-19T10:00:01Z", "2026-01-19T10:45:00Z", "2026-01-19T10:00:00",
])
def test_ClosedSessionOrMissingZoneNeverRollsForward(at):
    """Explicit dates must be exact scheduled starts within the requested path."""

    _, values = _Inputs()
    values["events"][0]["at"] = at

    with pytest.raises(ValueError, match="scheduled bar start|timezone-aware"):
        ScenarioSpec.FromDict(values)


def test_AmbiguousPlacementOrOverlappingControlsAreRejected():
    """Exactly one placement source is valid and one kind may never overlap itself."""

    _, values = _Inputs()
    values["events"][0]["start_bar"] = 15

    with pytest.raises(ValueError, match="exactly one"):
        ScenarioSpec.FromDict(values)

    del values["events"][0]["at"]
    values["events"].append({"start_bar": 19, "kind": "volume_multiplier", "value": 2})

    with pytest.raises(ValueError, match="overlapping"):
        ScenarioSpec.FromDict(values)
