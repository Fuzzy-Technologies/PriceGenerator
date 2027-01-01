"""Check training-only moment estimation against hand-calculated candle paths."""

from datetime import datetime, timedelta, timezone
import json
import math
from statistics import correlation
import sys

import pytest

from pricegenerator.scenario import Fingerprint
from pricegenerator.scenarios import SessionClockSpec, SessionWindow
from pricegenerator.scenarios.history import ReadPriceHistory, ReadReference, ReferenceDescription
from pricegenerator.scenarios.profile import FitTrainingProfile, ProfileTrainingWindow


HEADER = "datetime,open,high,low,close,volume"
TRAINING = (
    "2026-01-05T09:00:00Z,8,32,4,16,0",
    "2026-01-05T10:00:00Z,16,32,4,8,2",
    "2026-01-06T09:00:00Z,16,64,8,32,3",
    "2026-01-06T10:00:00Z,32,64,16,32,7",
    "2026-01-07T09:00:00Z,16,128,8,64,9",
    "2026-01-07T10:00:00Z,64,128,16,32,13",
)
HOLDOUT = (
    "2026-01-08T09:00:00Z,16,32,8,16,12",
    "2026-01-08T10:00:00Z,16,32,8,32,20",
)


def _Write(path, *rows, header=HEADER):
    """Write a hand-defined local observation series."""

    path.write_text("\n".join((header, *rows, "")), encoding="utf-8")

    return path


def _SessionClock():
    """Declare the four separate two-bar sessions without inferring closures."""

    windows = tuple(
        SessionWindow(datetime(2026, 1, day, 9, tzinfo=timezone.utc), datetime(2026, 1, day, 11, tzinfo=timezone.utc))
        for day in range(5, 9)
    )

    return SessionClockSpec(windows)


def test_TrainingProfileSeparatesBodiesWicksAndScheduledOpeningGaps(tmp_path):
    """Check independent powers-of-two returns and paired activity statistics."""

    clock = _SessionClock()
    description = ReferenceDescription(instrument="TEST-001", volume_unit="trades")
    history = ReadReference(_Write(tmp_path / "source.csv", *TRAINING, *HOLDOUT), clock=clock, description=description)
    profile = FitTrainingProfile(history, holdout_fraction=.25)
    log_two = math.log(2)

    assert (profile.training_count, profile.holdout_count, profile.clock_kind, profile.timeframe_seconds) == (6, 2, "session", 3600)
    assert profile.training_start == "2026-01-05T09:00:00+00:00"
    assert profile.training_end == "2026-01-07T10:00:00+00:00"
    assert profile.training_fingerprint == Fingerprint(history.Frame().iloc[:6]), "The digest must cover only training rows."
    assert profile.body_log_return.count == 6 and profile.body_log_return.nonzero_count == 5
    assert profile.body_log_return.mean == pytest.approx(log_two / 3)
    assert profile.body_log_return.population_stddev == pytest.approx(math.sqrt(11) * log_two / 3)
    assert profile.close_log_return.count == 5
    assert profile.close_log_return.mean == pytest.approx(log_two / 5)
    assert profile.range_log_ratio.mean == pytest.approx(3 * log_two)
    assert profile.upper_wick_log_ratio.mean == pytest.approx(log_two)
    assert profile.lower_wick_log_ratio.mean == pytest.approx(log_two)
    assert profile.scheduled_opening_gap_log_return.count == 2 and profile.scheduled_opening_gap_log_return.nonzero_count == 2
    assert profile.scheduled_opening_gap_log_return.mean == pytest.approx(0, abs=1e-14)
    assert profile.scheduled_opening_gap_log_return.population_stddev == pytest.approx(log_two)
    assert profile.within_window_gap_log_return.count == 3 and profile.within_window_gap_log_return.mean == 0
    assert profile.volume.count == 6 and profile.volume.nonzero_count == 5 and profile.volume.unit == "trades"
    assert profile.volume.mean == pytest.approx(34 / 6)
    assert profile.consecutive_body_correlation.count == profile.consecutive_volume_correlation.count == 3
    assert profile.consecutive_body_correlation.estimate.value == pytest.approx(correlation([1, 1, 2], [-1, 0, -1]))
    assert profile.consecutive_volume_correlation.estimate.value == pytest.approx(correlation([0, 3, 9], [2, 7, 13]))
    assert profile.volume_abs_body_correlation.count == 6
    assert profile.volume_abs_body_correlation.estimate.value == pytest.approx(correlation([0, 2, 3, 7, 9, 13], [1, 1, 1, 0, 2, 1]))
    assert json.loads(json.dumps(profile.ToDict(), allow_nan=False))["schema_version"] == 1


@pytest.mark.parametrize("price_only", [False, True])
def test_HoldoutPricesAndVolumesNeverChangeTheTrainingEvidence(tmp_path, price_only):
    """Modify only unseen rows and verify identical fitted values and training identity."""

    source = tmp_path / "same-source.csv"
    clock = _SessionClock()
    def Read(rows):
        """Load the selected observation format through its public reader."""

        if price_only:
            stripped = (row.rsplit(",", 1)[0] for row in rows)

            return ReadPriceHistory(_Write(source, *stripped, header=HEADER.rsplit(",", 1)[0]), clock=clock)

        return ReadReference(_Write(source, *rows), clock=clock)

    original = Read((*TRAINING, *HOLDOUT))
    replacement = (
        "2026-01-07T10:00:00Z,64,256,32,256,4.2e100",
        "2026-01-08T09:00:00Z,1,1000,1,1000,2.1e200",
        "2026-01-08T10:00:00Z,2,2,0.01,0.02,0",
    )
    changed = Read((*TRAINING[:5], *replacement))
    # Stop inside the last training session so a valid next bar cannot enter the fitted lag pairs.
    fraction = .375
    before, after = (FitTrainingProfile(history, holdout_fraction=fraction) for history in (original, changed))

    assert original.source_sha256 != changed.source_sha256, "The fixture must change raw source provenance."
    assert before == after, "Holdout values changed training summaries, window or fingerprint."
    assert before.training_count == 5 and before.consecutive_body_correlation.count == 2

    changed_training = (TRAINING[0].replace(",16,0", ",32,0"), *TRAINING[1:5])
    trained_again = FitTrainingProfile(Read((*changed_training, *replacement)), holdout_fraction=fraction)

    assert trained_again.training_fingerprint != before.training_fingerprint
    assert trained_again.body_log_return.mean != before.body_log_return.mean


def test_PriceOnlyAndMeasuredZeroHaveDifferentObservationalMeaning(tmp_path):
    """Keep observed zero as data while reporting missing volume and dependence explicitly."""

    path = tmp_path / "regular.csv"
    rows = tuple(f"2026-01-05T0{index}:00:00Z,2,2,2,2,0" for index in range(4))
    measured = FitTrainingProfile(ReadReference(_Write(path, *rows)))
    price_only = tuple(row.rsplit(",", 1)[0] for row in rows)
    path = _Write(path, *price_only, header=HEADER.rsplit(",", 1)[0])
    missing = FitTrainingProfile(ReadPriceHistory(path))

    assert measured.volume.count == 3 and measured.volume.mean == measured.volume.population_stddev == 0
    assert measured.consecutive_volume_correlation.count == 2
    assert measured.consecutive_volume_correlation.estimate.value is None
    assert "nonconstant" in measured.consecutive_volume_correlation.estimate.reason
    assert missing.volume.count == 0 and missing.volume.mean is None and missing.volume.unit is None
    assert missing.volume_abs_body_correlation.count == 0
    assert missing.volume_abs_body_correlation.estimate.reason == "volume was not observed"
    assert missing.scheduled_opening_gap_log_return.count == 0 and missing.scheduled_opening_gap_log_return.reason
    assert measured.training_fingerprint != missing.training_fingerprint, "Absent activity and measured zero share an identity."


def test_ShortPairsAndFiniteExtremeActivityRemainExplicit(tmp_path):
    """Retain a known one-ULP return and avoid overflow when averaging maximum volumes."""

    path = tmp_path / "limits.csv"
    close = math.nextafter(100.0, math.inf)
    maximum = sys.float_info.max
    rows = (
        f"2026-01-05T00:00:00Z,100,{close},99,{close},{maximum}",
        f"2026-01-05T01:00:00Z,100,101,99,100,{maximum}",
        "2026-01-05T02:00:00Z,100,101,99,100,1",
    )
    history = ReadReference(_Write(path, *rows))
    profile = FitTrainingProfile(history)

    assert profile.training_count == 2 and profile.holdout_count == 1
    assert profile.body_log_return.mean == math.log1p((close - 100) / 100) / 2
    assert profile.volume.mean == maximum and profile.volume.population_stddev == 0
    assert profile.consecutive_body_correlation.count == 1
    assert "at least two valid pairs" in profile.consecutive_body_correlation.estimate.reason

    with pytest.raises(ValueError, match="two training candles"):
        FitTrainingProfile(history, holdout_fraction=.75)


@pytest.mark.parametrize("fraction", [False, 0, 1, -.25, "25%", float("nan")])
def test_InvalidHoldoutFractionsFailWithoutInspectingObservations(tmp_path, fraction):
    """Require a numeric chronological split strictly inside the source window."""

    history = ReadReference(_Write(tmp_path / "source.csv", *TRAINING, *HOLDOUT), clock=_SessionClock())

    with pytest.raises(ValueError, match="holdout_fraction"):
        FitTrainingProfile(history, holdout_fraction=fraction)


def test_DecimalSplitMatchesSeparatedTrainingInput(tmp_path):
    """Retain exactly two rows when 80% of ten observations are held out."""

    rows = tuple(f"2026-01-05T{hour:02d}:00:00Z,10,20,1,12,{hour}" for hour in range(10))
    combined = ReadReference(_Write(tmp_path / "combined.csv", *rows))
    separate = ReadReference(_Write(tmp_path / "training.csv", *rows[:2]))
    split = FitTrainingProfile(combined, holdout_fraction=.8)
    isolated = ProfileTrainingWindow(separate)

    assert (split.training_count, split.holdout_count) == (2, 8)
    assert (isolated.training_count, isolated.holdout_count) == (2, 0)
    assert split.training_fingerprint == isolated.training_fingerprint
    assert split.volume == isolated.volume and split.volume.mean == .5


@pytest.mark.parametrize("factor", [2.0, 3.0, .5, .25])
def test_GeometricPricesKeepConstantLogReturns(tmp_path, factor):
    """Scaling a price must not introduce volatility or correlation into a constant ratio."""

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []

    for index in range(31):
        opening, closing = factor ** index, factor ** (index + 1)
        instant = start + timedelta(days=index)
        rows.append(f"{instant.isoformat()},{opening},{max(opening, closing)},{min(opening, closing)},{closing},{index + 1}")

    profile = ProfileTrainingWindow(ReadReference(_Write(tmp_path / "geometric.csv", *rows)))
    assert profile.close_log_return.population_stddev == profile.body_log_return.population_stddev == 0
    assert profile.consecutive_body_correlation.estimate.value is None


@pytest.mark.parametrize("factor", (1.0, 1.5))
@pytest.mark.parametrize("direction", (1, -1))
def test_ExtremeConstantRatioPreservesZeroVolatility(tmp_path, direction, factor):
    """Compare two equal price ratios outside the normal binary64 range."""

    closes = [math.ldexp(factor ** index, power) for index, power in enumerate((-1070, -45, 980))][::direction]
    rows = [f"2026-01-0{day}T00:00:00Z,{price},{price},{price},{price},1"
            for day, price in enumerate(closes, 1)]
    profile = ProfileTrainingWindow(ReadReference(_Write(tmp_path / "extreme.csv", *rows)))
    assert profile.close_log_return.mean == pytest.approx(direction * (1025 * math.log(2) + math.log(factor)))
    assert profile.close_log_return.population_stddev == 0.0


def test_SubnormalThirdsHaveZeroDispersion(tmp_path):
    """Avoid rounding the halfway cutoff when the denominator has an odd significand."""

    closes = [factor * math.ulp(0.0) for factor in (9, 3, 1)]
    rows = [f"2026-01-0{day}T00:00:00Z,{price},{price},{price},{price},1"
            for day, price in enumerate(closes, 1)]
    profile = ProfileTrainingWindow(ReadReference(_Write(tmp_path / "thirds.csv", *rows)))
    assert profile.close_log_return.mean == pytest.approx(-math.log(3.0))
    assert profile.close_log_return.population_stddev == 0.0
