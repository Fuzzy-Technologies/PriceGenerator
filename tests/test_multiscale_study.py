"""Check the packed study data against the actual source clock and indicator."""

from datetime import datetime, timezone

import numpy as np
import pytest

from pricegenerator import Generate, GenerationConfig
from tools.multiscale_study import Fixture


def test_MultiscaleSource() -> None:
    """Preserve each minute, exact OHLCV and full-series moving average before decimation."""

    source = Fixture(61)
    original = Generate(GenerationConfig(horizon=61, seed=42, rng_engine="pcg64", timeframe_seconds=60))
    assert source.shape == (61, 7) and source.dtype == "<f8"
    assert source[0, 0] == datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp() * 1000
    assert (np.diff(source[:, 0]) == 60_000).all()
    np.testing.assert_array_equal(source[:, 1:6], original[["open", "high", "low", "close", "volume"]].to_numpy())
    assert np.isnan(source[:19, 6]).all(), "SMA warmup must stay unavailable"
    assert source[-1, 6] == pytest.approx(original.close.iloc[-20:].mean(), rel=1e-14)
