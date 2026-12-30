"""Check installed PriceGenerator and FuzzyRoutines with an offline consumer."""

from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.metadata import distribution
from importlib.util import find_spec
import json
from math import isclose
from pathlib import Path
import re
import sys


_COLUMNS = ("datetime", "open", "high", "low", "close", "volume")
_START = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)
_STEP = 3600


def _Distribution(name: str, module: str) -> dict:
    """Reject editable impostors and describe the actual installed package."""

    actual = distribution(name)
    files = {str(entry): actual.locate_file(entry).resolve() for entry in actual.files or ()}
    resolved = find_spec(module)
    assert resolved and Path(resolved.origin).resolve() == files.get(f"{module}/__init__.py"), name
    return {"version": actual.version, "requires": actual.requires or [], "requires_python": actual.metadata["Requires-Python"]}


def _Requirements(metadata: dict) -> dict:
    """Index these distributions' known dependency declarations by normalized name."""

    result = {}
    for requirement in metadata["requires"]:
        name = re.match(r"^[a-z0-9._-]+", requirement.casefold()).group()
        result.setdefault(re.sub(r"[-_.]+", "-", name), []).append(requirement)

    return result


def _Standalone() -> dict:
    """Perform scalar membership inference with only FuzzyRoutines installed."""

    from fuzzyroutines import Triangle

    assert find_spec("pricegenerator") is None and find_spec("tksbrokerapi") is None
    installed = _Distribution("FuzzyRoutines", "fuzzyroutines")
    assert {"pricegenerator", "tksbrokerapi"}.isdisjoint(_Requirements(installed))
    membership = Triangle(0.0, 1.0, 2.0)
    values = [membership(x) for x in (-1.0, 0.5, 1.0, 1.5, 3.0)]
    assert values == [0, .5, 1, .5, 0]
    return {"fuzzyroutines": installed, "triangle_memberships": values}


def _Fixture():
    """Declare a simple, independently verifiable two-bar UTC OHLCV example."""

    from pricegenerator.scenarios import PhaseSpec, RegularClockSpec, ScenarioSpec

    clock = RegularClockSpec(start=_START, timeframe_seconds=_STEP)
    return ScenarioSpec((PhaseSpec(1, target_fraction=.1), PhaseSpec(1, target_fraction=-.1)),
                        seed=0, clock=clock, initial_price=100)


def _Consumer(frame, sink):
    """Map canonical rows to a local consumer with a fake callable destination."""

    assert tuple(frame.columns) == _COLUMNS
    for timestamp, opening, high, low, close, volume in frame.itertuples(index=False, name=None):
        assert timestamp.utcoffset() == timedelta(0)
        assert high >= max(opening, close) and low <= min(opening, close) and volume >= 0
        sink({"start_epoch_ns": timestamp.value, "open": opening, "high": high, "low": low,
              "close": close, "activity": volume})


def _Synthetic() -> tuple:
    """Validate named columns, boundary timestamps, price units and activity units."""

    from pandas import concat
    from pricegenerator.scenarios import CompileScenario
    from pricegenerator.streaming import GenerateChunks

    spec = _Fixture()
    candles = concat(GenerateChunks(CompileScenario(spec), chunk_size=1), ignore_index=True)
    consumed = []
    _Consumer(candles, consumed.append)
    epoch_ns = 1_767_258_000_000_000_000
    for number, (row, close) in enumerate(zip(consumed, (110.0, 99.0), strict=True)):
        assert row["start_epoch_ns"] == epoch_ns + number * 3_600_000_000_000
        assert isclose(row["close"], close, rel_tol=1e-10)
        assert row["activity"] == 1000.0

    return spec, candles, consumed


def _Tune(destination: Path) -> dict:
    """Produce a portable, successfully measured ordinary plan with the real extra."""

    from pricegenerator.fuzzy_diagnostics import DiagnoseRegime
    from pricegenerator.scenarios import CompileScenario, PhaseSpec, RegularClockSpec, ScenarioSpec
    from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets
    from pricegenerator.scenarios.fuzzy_trials import ControlBound, ControlChange, RunTuningExperiment
    from pricegenerator.scenarios.spec import WaveParameters
    from pricegenerator.streaming import ExportScenario

    assert "fuzzyroutines" not in sys.modules
    assert isclose(DiagnoseRegime(3.0, 3.0).score, .75, abs_tol=1e-12)
    assert "fuzzyroutines" in sys.modules
    phase = PhaseSpec(12, drift_log_return_per_bar=-.01,
                      waves=WaveParameters(volatility_log_return_per_bar=.001, volume_base=123.5))
    clock = RegularClockSpec(start=_START, timeframe_seconds=_STEP)
    spec = ScenarioSpec((phase,), clock=clock, seed=0, instrument_id="FIXTURE")
    targets = PhaseTargets((PhaseTarget(0, 1, 12, "pressure", .75, .75),), observation_window=1, reference_window=1)
    bound = ControlBound(0, "drift_log_return_per_bar", -.02, .02)
    choice = ControlChange(0, bound.field, .01)
    result = RunTuningExperiment(spec, targets, bounds=(bound,), proposals=((choice,),), trial_budget=2, chunk_size=3)
    assert result.selected_index == 1 and result.stop_reason == "target_met"
    assert isclose(result.trials[0].score.objective, 1.5, abs_tol=1e-12) and result.trials[1].score.objective == 0
    selected = result.selected_spec
    data_path = destination / "selected.csv"
    manifest = ExportScenario(CompileScenario(selected), data_path, chunk_size=1)
    assert manifest["output_fingerprint"] == result.trials[1].output_fingerprint
    assert manifest["plan_fingerprint"] == result.trials[1].plan_fingerprint
    for file, values in (("selected.json", selected.ToDict()), ("selected-manifest.json", manifest)):
        (destination / file).write_text(json.dumps(values, allow_nan=False), encoding="utf-8")

    return {"plan_fingerprint": manifest["plan_fingerprint"], "output_fingerprint": manifest["output_fingerprint"],
            "csv_sha256": sha256(data_path.read_bytes()).hexdigest()}


def _Replay(source: Path, destination: Path) -> dict:
    """Use a core-only environment to consume the preset and verify exact replay."""

    from pandas import concat
    from pricegenerator.io import ReadCSV
    from pricegenerator.scenario import Fingerprint
    from pricegenerator.scenarios import CompileScenario, ScenarioSpec
    from pricegenerator.streaming import GenerateChunks, ReplayToCSV

    spec = ScenarioSpec.FromDict(json.loads((source / "selected.json").read_bytes()))
    manifest = json.loads((source / "selected-manifest.json").read_bytes())
    plan = CompileScenario(spec)
    assert plan.model == "waves_v1" and plan.seed == 0 and plan.fingerprint == manifest["plan_fingerprint"]
    frame = concat(GenerateChunks(plan, chunk_size=37), ignore_index=True)
    result = []
    _Consumer(frame, result.append)
    assert Fingerprint(frame) == manifest["output_fingerprint"]
    first_ns = int(spec.clock.start.timestamp() * 1_000_000_000)
    assert [row["start_epoch_ns"] for row in result] == [first_ns + n * spec.clock.timeframe_seconds * 10**9 for n in range(plan.horizon)]
    assert any(not row["activity"].is_integer() for row in result)
    replay_path = destination / "replay.csv"
    ReplayToCSV(manifest, replay_path, chunk_size=7)
    canonical = ReadCSV(replay_path, timeframe_seconds=spec.clock.timeframe_seconds, allow_gaps=False)
    assert Fingerprint(canonical) == manifest["output_fingerprint"]
    assert replay_path.read_bytes() == (source / "selected.csv").read_bytes()
    return {"plan_fingerprint": plan.fingerprint, "candles": len(result),
            "csv_sha256": sha256(replay_path.read_bytes()).hexdigest()}


def _PriceGenerator(mode: str, destination: Path, source: Path | None) -> dict:
    """Check the optional dependency boundary around real installed entry points."""

    from pricegenerator.scenarios.fuzzy_targets import PhaseTarget, PhaseTargets, ScoreScenario

    installed = _Distribution("PriceGenerator", "pricegenerator")
    names = _Requirements(installed)
    assert "tksbrokerapi" not in names and find_spec("tksbrokerapi") is None
    optional = names["fuzzyroutines"]
    assert len(optional) == 1 and re.fullmatch(r'fuzzyroutines==2\.1\.0;\s*extra\s*==\s*["\']fuzzy["\']', optional[0], re.IGNORECASE)
    spec, candles, records = _Synthetic()
    assert "fuzzyroutines" not in sys.modules
    details = {"pricegenerator": installed, "consumer_example": records,
               "numpy": distribution("numpy").version, "pandas": distribution("pandas").version}

    if mode == "fuzzy":
        details["fuzzyroutines"] = _Distribution("FuzzyRoutines", "fuzzyroutines")
        assert {"pricegenerator", "tksbrokerapi"}.isdisjoint(_Requirements(details["fuzzyroutines"]))
        details["portable_handoff"] = _Tune(destination)
    else:
        assert find_spec("fuzzyroutines") is None
        details["portable_handoff"] = _Replay(source, destination)
        targets = PhaseTargets((PhaseTarget(1, 0, 1, "pressure", -.75, -.75),), observation_window=1, reference_window=1)
        try:
            ScoreScenario(spec, candles, targets)
        except ImportError as error:
            assert "Install the pricegenerator[fuzzy] extra" in str(error)
            details["explicit_fuzzy_request"] = str(error)
        else:
            raise AssertionError("explicit fuzzy scoring succeeded without the backend")

    return details


def Main() -> None:
    """Use Python isolated mode and standalone installed packages for each check."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("core", "fuzzy", "standalone"))
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source", type=Path, help="directory of portable handoff files for the core check")
    args = parser.parse_args()
    if not sys.flags.isolated or sys.flags.optimize:
        parser.error("use python -I with assertions enabled")
    if (args.mode == "core") != (args.source is not None):
        parser.error("only core mode requires --source")
    args.destination.mkdir(parents=True, exist_ok=True)
    details = _Standalone() if args.mode == "standalone" else _PriceGenerator(args.mode, args.destination, args.source)
    summary = {"kind": "offline_fuzzy_dependency_smoke", "version": 1, "mode": args.mode,
               "python": sys.version, "details": details}
    print(json.dumps(summary, indent=2, allow_nan=False))


if __name__ == "__main__":
    Main()
