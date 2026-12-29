"""Verify the frozen chronology, decision floors and independent path origin."""

from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest

from pricegenerator.scenarios.evaluation_protocol import (
    CheckHoldout, DateWindow, DecideEnsemble, DecideMetric, EvaluationProtocol,
    FiveYearDailyProtocol, FreezeTraining,
)
from pricegenerator.scenarios.history import ReadReference, ReferenceDescription


FIXTURE = Path(__file__).with_name("fixtures") / "scenario-evaluation"


def _Rows(window, opening):
    """Build a CPU-cheap synthetic daily source independently of the example."""

    start, stop = date.fromisoformat(window.start), date.fromisoformat(window.stop)

    return tuple(
        f"{start + timedelta(days=index)}T00:00:00Z,{opening},{opening + 6},{opening - 3},{opening + 4},100"
        for index in range((stop - start).days)
    )


def _Read(path, rows, description=None):
    """Load only the specified synthetic observations from a local CSV."""

    path.write_text("\n".join(("datetime,open,high,low,close,volume", *rows, "")), encoding="utf-8")

    return ReadReference(path, description=description)


def test_FrozenJSONIncludesFiveCompleteYearsAndIndependentRules():
    """Match the checked-in snapshot to the factory and preserve canonical identity."""

    protocol = FiveYearDailyProtocol()
    restored = EvaluationProtocol.FromJSON((FIXTURE / "protocol.json").read_text(encoding="utf-8"))

    assert restored == protocol and restored.Fingerprint() == protocol.Fingerprint()
    assert protocol.training == DateWindow("2020-01-01", "2024-01-01")
    assert protocol.holdout == DateWindow("2024-01-01", "2025-01-01")
    assert protocol.initialization == "last_training_close"
    assert protocol.shape_scope == "descriptive_fit_window" and protocol.statistical_scope == "independent_holdout"
    assert protocol.seeds == (0, 7, 42, 101, 2026, 4099, 65537, 1234567)
    assert protocol.block_sizes == (5, 20, 60)
    assert {item.id for item in protocol.baselines} == {"flat", "iid_training", "contiguous_training", "shuffle_control"}
    assert {rule.horizon for rule in protocol.metrics if rule.horizon is not None} == {1, 5, 20, 60}
    assert {rule.quantile for rule in protocol.metrics if rule.quantile is not None} == {.05, .5, .95}


def test_TrainingOriginIsUnaffectedByRadicallyDifferentHoldoutPrices(tmp_path):
    """Read both alternate evaluation paths only after freezing a training-only file."""

    protocol = FiveYearDailyProtocol()
    training_rows = _Rows(protocol.training, 70)
    training = _Read(tmp_path / "training.csv", training_rows)
    frozen = FreezeTraining(protocol, training)

    assert frozen.initial_price == 74 and frozen.training_rows == 1461
    assert frozen.training_source_sha256 == training.source_sha256

    for opening in (750, 2500):
        holdout = _Read(tmp_path / "holdout.csv", _Rows(protocol.holdout, opening))
        held_out = CheckHoldout(protocol, frozen, holdout)
        assert len(held_out) == 366 and held_out["open"].iloc[0] == opening
        assert frozen.initial_price == 74, "The origin must never be copied from the held-out first open."

    combined = _Read(tmp_path / "combined.csv", (*training_rows, *_Rows(protocol.holdout, 750)))

    with pytest.raises(ValueError, match="outside the preregistered window"):
        FreezeTraining(protocol, combined)

    with pytest.raises(ValueError, match="complete midnight-to-midnight windows"):
        FreezeTraining(protocol, _Read(tmp_path / "partial.csv", training_rows[:-1]))

    changed = replace(protocol, seeds=(*protocol.seeds, 42_001))

    with pytest.raises(ValueError, match="protocol changed"):
        CheckHoldout(changed, frozen, holdout)

    other_unit = _Read(tmp_path / "other-unit.csv", _Rows(protocol.holdout, 750),
                       description=ReferenceDescription(price_unit="USD/share"))

    with pytest.raises(ValueError, match="price conventions must match"):
        CheckHoldout(protocol, frozen, other_unit)


@pytest.mark.parametrize(("overrides", "diagnostic"), [
    ({"holdout": DateWindow("2023-12-01", "2025-01-01")}, "training must stop"),
    ({"minimum_holdout_rows": 367}, "minimum row count exceeds"),
    ({"seeds": (0, 0)}, "seeds must be distinct"),
    ({"block_sizes": (5, 1000)}, "training innovations"),
    ({"minimum_evaluable_seeds": 9}, "must fit the declared seed set"),
    ({"minimum_pass_fraction": 0}, "pass_fraction"),
])
def test_InvalidProtocolChangesFailBeforeAnyInputIsOpened(overrides, diagnostic):
    """Catch chronology, floors, seed and block errors at protocol creation."""

    with pytest.raises(ValueError, match=diagnostic):
        replace(FiveYearDailyProtocol(), **overrides)


def test_MachineProtocolRejectsAlteredFrozenConstants():
    """Do not restore JSON that substitutes the held-out opening price or drops keys."""

    payload = FiveYearDailyProtocol().ToDict()
    payload["initialization"] = "first_holdout_open"

    with pytest.raises(ValueError, match="altered frozen rules"):
        EvaluationProtocol.FromJSON(json.dumps(payload))

    with pytest.raises(ValueError, match="duplicate key"):
        EvaluationProtocol.FromJSON('{"schema_version": 1, "schema_version": 2}')


def test_MetricAndEnsembleDecisionsKeepAllDeclaredSeeds():
    """Use inclusive tolerances and explicit blockers before aggregating all seeds."""

    protocol = FiveYearDailyProtocol()
    rule = next(rule for rule in protocol.metrics if rule.requires_volume)
    passed = DecideMetric(rule, rule.tolerance, rule.minimum_count)
    failed = DecideMetric(rule, rule.tolerance * 2, rule.minimum_count)
    unavailable = DecideMetric(rule, None, rule.minimum_count, reason="volume unavailable or incomparable")
    short = DecideMetric(rule, 0, rule.minimum_count - 1)

    assert passed.status == "pass" and failed.status == "fail"
    assert unavailable.status == "not-evaluated" and "volume" in unavailable.reason
    assert short.status == "not-evaluated" and "floor" in short.reason

    outcomes = dict(zip(protocol.seeds, [passed] * 6 + [unavailable, failed], strict=True))
    assert DecideEnsemble(protocol, outcomes).status == "pass"

    outcomes[protocol.seeds[5]] = failed
    result = DecideEnsemble(protocol, outcomes)
    assert (result.status, result.seed_count, result.evaluated_count, result.pass_count) == ("fail", 8, 7, 5)

    outcomes.update({protocol.seeds[4]: unavailable, protocol.seeds[5]: unavailable})
    assert DecideEnsemble(protocol, outcomes).status == "not-evaluated"

    del outcomes[protocol.seeds[0]]

    with pytest.raises(ValueError, match="every declared seed"):
        DecideEnsemble(protocol, outcomes)


def test_SyntheticExampleRunsThroughPublicAPIs(tmp_path):
    """Run the standalone example from a clean directory without input data."""

    result = subprocess.run(
        [sys.executable, "-I", FIXTURE / "example.py"], cwd=tmp_path,
        capture_output=True, encoding="utf-8", timeout=30, check=False,
    )

    assert result.returncode == 0, result.stderr
    example = json.loads(result.stdout)
    assert example["protocol_sha256"] == FiveYearDailyProtocol().Fingerprint()
    assert (example["training_rows"], example["evaluation_rows"]) == (1461, 366)
    assert (example["independent_initial_price"], example["holdout_first_open"]) == (116, 200)
