"""Check the exact phase values and source coordinates used by paste and CLI."""

import pytest

from pricegenerator.scenarios import PhaseSpec, ScenarioSpec
from pricegenerator.scenarios.waves import ParseWaves, WaveSyntaxError


@pytest.mark.parametrize("source", [
    "up:50,down:100,sideways:150",
    r"/:50,\:100,-:150",
    "  u : 50, d:100, no:150 ",
    "up:50,  down:100,n:150",
])
def test_WaveEquivalence(source):
    """Match a hand-built scenario without keeping syntax in its inputs."""

    expected = (
        PhaseSpec(50, drift_log_return_per_bar=0.001),
        PhaseSpec(100, drift_log_return_per_bar=-0.001),
        PhaseSpec(150, drift_log_return_per_bar=0.0),
    )
    scenario = ScenarioSpec(ParseWaves(source), seed=0)
    assert scenario == ScenarioSpec(expected, seed=0), "Shorthand changed effective generation parameters"
    assert scenario.PhaseIntervals() == ((0, 50), (50, 150), (150, 300)), "Wave horizon was truncated"


@pytest.mark.parametrize(("source", "ordinal", "span"), [
    ("", 1, (0, 0)),
    (" ,up:1", 1, (0, 1)),
    ("up:1,,down:3", 2, (5, 5)),
    ("up:1,down:1,", 3, (12, 12)),
    ("up:1, ↗:2 ,down:1", 2, (5, 10)),
    ("up:1,down", 2, (5, 9)),
    ("up:1,down:2:4", 2, (5, 13)),
    (r"/:1,\\:1", 2, (4, 8)),
    ("up:1,sideways:0", 2, (5, 15)),
    ("up:1,down:1.5", 2, (5, 13)),
    ("up:1,down:-1", 2, (5, 12)),
    ("up:1,down:２", 2, (5, 11)),
    ("up:1,down:+2", 2, (5, 12)),
    ("up:1,down:1_0", 2, (5, 13)),
    ("up:1,down:9223372036854775808", 2, (5, 29)),
    ("up:9223372036854775807,down:1", 2, (23, 29)),
    ("up:" + "1" * 5000, 1, (0, 5003)),
])
def test_PasteIsAtomic(source, ordinal, span):
    """Preserve the previous draft and point to the exact rejected segment."""

    draft = ParseWaves("up:1")
    original = draft

    with pytest.raises(WaveSyntaxError, match=f"phase {ordinal}") as failure:
        draft = ParseWaves(source)

    assert draft is original, "Invalid paste partially replaced the current phases"
    assert failure.value.phase == ordinal and failure.value.span == span, "Incorrect paste error location"


def test_RequireText():
    """Reject an implicit string conversion at the parser boundary."""

    with pytest.raises(TypeError, match="text"):
        ParseWaves(None)


def test_LeadingZerosDoNotDependOnInterpreterDigitLimit():
    """Interpret significant digits only, even when a paste includes padding."""

    assert ParseWaves("up:" + "0" * 5000 + "1") == ParseWaves("up:1"), "Padding changed the number of bars"
