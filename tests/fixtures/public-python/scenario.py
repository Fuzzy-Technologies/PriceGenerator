"""Generate, save and replay a reproducible OHLCV scenario using public APIs."""

import argparse
from datetime import datetime
from importlib.metadata import version
import json
from pathlib import Path
import sys

import pandas as pd

import pricegenerator
from pricegenerator import (
    CreateManifest, Fingerprint, Generate, GenerateChunks, GenerationConfig,
    ReadCSV, Replay, ValidateOHLCV, WriteCSV, WriteCSVChunks,
)
from pricegenerator.market_data import OHLCVError


def Main():
    """Run the same seven-candle scenario as the console fixture for each engine."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-version")
    options = parser.parse_args()
    installed = version("pricegenerator")
    assert installed == pricegenerator.__version__, "Distribution and public runtime versions differ."

    if options.installed_version is not None:
        assert installed == options.installed_version, "The script imported a different candidate version."
        assert Path(pricegenerator.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), "Import escaped the installed environment."

    start = datetime.fromisoformat("2026-01-03T03:00:00+03:00")
    expected_times = pd.date_range("2026-01-03T00:00:00Z", periods=7, freq="min").as_unit("ns")
    engines = {"python": "python.random.Random/MT19937", "pcg64": "numpy.PCG64"}

    for engine, identity in engines.items():
        config = GenerationConfig(seed=0, horizon=7, start=start, timeframe_seconds=60, rng_engine=engine)
        config_before = config.ToDict()
        prices = Generate(config)
        original = prices.copy(deep=True)
        pd.testing.assert_frame_equal(ValidateOHLCV(prices, timeframe_seconds=60, allow_gaps=False), prices, check_exact=True)
        assert pd.DatetimeIndex(prices["datetime"]).equals(expected_times), "Generation changed UTC start, cadence or row count."
        assert prices["open"].iloc[1:].tolist() == prices["close"].iloc[:-1].tolist(), "Open/previous-close continuity broke."

        complete = Path(f"{engine} Python prices.csv")
        streamed = Path(f"{engine} Python streamed.csv")
        manifest_path = Path(f"{engine} Python manifest.json")
        cli = Path(f"{engine} café prices.csv")
        WriteCSV(prices, complete, volume_as_count=True)
        pd.testing.assert_frame_equal(ReadCSV(complete), prices, check_exact=True)

        chunks = tuple(GenerateChunks(config, chunk_size=3))
        assert tuple(map(len, chunks)) == (3, 3, 1), "The final partial chunk was lost."
        WriteCSVChunks(chunks, streamed, timeframe_seconds=60, allow_gaps=False, volume_as_count=True)
        assert complete.read_bytes() == streamed.read_bytes(), "Streamed CSV changed the candle values."
        assert complete.read_bytes() == cli.read_bytes(), f"Candidate CLI CSV differs from the {engine} Python output."

        manifest = CreateManifest(config, prices)
        manifest_path.write_text(json.dumps(manifest, allow_nan=False), encoding="utf-8")
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert saved["rng"] == identity and saved["seed"] == 0, "Manifest lost engine identity or seed zero."
        assert saved["fingerprint"] == Fingerprint(prices) and saved["library_version"] == installed
        pd.testing.assert_frame_equal(Replay(saved), prices, check_exact=True)

        protected = complete.read_bytes()

        try:
            WriteCSV(prices.assign(high=prices.low - 1), complete)

        except OHLCVError as error:
            assert "geometric bounds" in str(error), "The invalid candle did not explain its violated contract."

        else:
            raise AssertionError("Invalid high/low geometry was accepted.")

        assert complete.read_bytes() == protected, "Invalid input truncated the prior CSV."
        WriteCSV(prices, complete, volume_as_count=True)
        assert complete.read_bytes() == protected, "A valid retry changed the original candles."
        assert config.ToDict() == config_before, "Generation or replay changed caller configuration."
        pd.testing.assert_frame_equal(prices, original, check_exact=True)


if __name__ == "__main__":
    Main()
