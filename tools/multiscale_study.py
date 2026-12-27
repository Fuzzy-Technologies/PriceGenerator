"""Measure an isolated zoom prototype with real OHLCV, source SMA and the existing Canvas harness."""

import argparse
import json
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from pricegenerator import Generate, GenerationConfig
from pricegenerator.indicators import SMA
from tools.benchmark import PeakRss


def Fixture(rows: int) -> np.ndarray:
    """Pack a regular minute series and a source-clock SMA without serializing an HTML chart."""

    frame = Generate(GenerationConfig(horizon=rows, timeframe_seconds=60, seed=42, rng_engine="pcg64"))
    timestamps = frame.datetime.to_numpy(dtype="datetime64[ms]").astype(np.int64)
    values = frame[["open", "high", "low", "close", "volume"]].to_numpy(dtype=np.float64)
    sma = np.asarray(SMA(frame.close, 20), dtype=np.float64)

    return np.column_stack((timestamps, values, sma)).astype("<f8", copy=False)


def Main() -> None:
    """Run the measured raster actions in a separate Node process and report both memory peaks."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    args = parser.parse_args()

    if args.rows < 10_000:
        parser.error("Use at least 10000 rows for a full-range and two distinct detail windows.")

    with TemporaryDirectory() as directory:
        path = Path(directory) / "source.bin"
        data = Fixture(args.rows)
        data.tofile(path)
        result = subprocess.run(
            ["node", str(Path(__file__).with_suffix(".cjs")), str(path)],
            capture_output=True, text=True, check=False,
        )

        if result.returncode:
            raise RuntimeError(result.stderr[-2000:])

        report = json.loads(result.stdout)
        report.update(python=platform.python_version(), numpy=np.__version__, python_peak_rss_bytes=PeakRss())
        print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    Main()
