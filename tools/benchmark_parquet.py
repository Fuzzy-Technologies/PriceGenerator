"""Compare validated whole-frame CSV and optional Parquet I/O on identical candles."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pricegenerator
from pricegenerator import Fingerprint, Generate, GenerationConfig, ReadCSV, ValidateOHLCV, WriteCSV
from pricegenerator.config import COUNT_MODEL_ID, MAX_VOLUME_COUNT, REGIME_MODEL_VERSIONS
from pricegenerator.scenario import Environment


def WriteParquet(frame, path, counts):
    """Preserve UTC nanoseconds and choose volume storage by model contract."""

    import pyarrow as pa
    import pyarrow.parquet as pq

    canonical = ValidateOHLCV(frame)

    if counts:
        volume = canonical["volume"]

        if volume.gt(MAX_VOLUME_COUNT).any() or volume.mod(1).ne(0).any():
            raise ValueError("Count volume must be whole and at most 2**53 - 1")

        canonical["volume"] = volume.astype("int64")

    table = pa.Table.from_pandas(canonical, preserve_index=False, nthreads=1)
    pq.write_table(table, path, version="2.6", compression="snappy")


def ReadParquet(path, counts):
    """Reject timestamp or volume schema loss before canonical conversion."""

    import pyarrow as pa
    import pyarrow.parquet as pq

    with pq.ParquetFile(path) as source:
        table = source.read(use_threads=False)

    expected = pa.int64() if counts else pa.float64()

    if table.schema.field("datetime").type != pa.timestamp("ns", tz="UTC") or table.schema.field("volume").type != expected:
        raise ValueError("Unexpected timestamp or volume storage type")

    frame = table.to_pandas(use_threads=False)

    if counts and frame["volume"].gt(MAX_VOLUME_COUNT).any():
        raise ValueError("Count volume exceeds the exact model domain")

    return ValidateOHLCV(frame)


def Measure(frame, counts, repeats):
    """Time paired writes and immediate reads, checking every result outside timing."""

    if repeats < 1:
        raise ValueError("At least one repeat is required")

    fingerprint = Fingerprint(frame)
    samples = []

    with TemporaryDirectory() as folder:
        formats = (("csv", WriteCSV, ReadCSV), ("parquet", WriteParquet, ReadParquet))

        for trial in range(repeats):
            for name, write, read in (formats if trial % 2 == 0 else reversed(formats)):
                path = Path(folder) / f"candles.{name}"
                start = perf_counter()

                if name == "csv":
                    write(frame, path, volume_as_count=counts)

                else:
                    write(frame, path, counts)

                written = perf_counter()
                restored = read(path) if name == "csv" else read(path, counts)
                finished = perf_counter()

                if Fingerprint(restored) != fingerprint:
                    raise RuntimeError(f"{name} trial {trial + 1} changed the canonical fingerprint")

                with path.open("rb") as stream:
                    digest = file_digest(stream, "sha256").hexdigest()

                samples.append({"format": name, "sha256": digest, "trial": trial + 1, "bytes": path.stat().st_size,
                                "write_seconds": written - start, "read_seconds": finished - written})
                del restored
                path.unlink()

    return {"fingerprint": fingerprint, "samples": samples}


def Main():
    """Emit one JSON report for the requested model and workload."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--model", choices=REGIME_MODEL_VERSIONS, default=COUNT_MODEL_ID)
    args = parser.parse_args()

    if args.rows < 1 or args.repeats < 1:
        parser.error("rows and repeats must be positive")

    try:
        import pyarrow.parquet

    except ImportError:
        parser.error("Install pyarrow in a separate research environment for this benchmark")

    if Path(pricegenerator.__file__).resolve().parents[1] != Path(__file__).resolve().parents[1]:
        parser.error("Run this benchmark from the matching source checkout")

    config = GenerationConfig(horizon=args.rows, seed=42, model=args.model, timeframe_seconds=60, rng_engine="pcg64")
    frame = Generate(config)
    Measure(frame.head(16), config.model == COUNT_MODEL_ID, 1)
    result = Measure(frame, config.model == COUNT_MODEL_ID, args.repeats)
    print(json.dumps({"environment": Environment(), "pricegenerator": pricegenerator.__version__, "pyarrow": pyarrow.__version__, "config": config.ToDict(),
                      "parquet_version": "2.6", "compression": "snappy", **result}, allow_nan=False, indent=2))


if __name__ == "__main__":
    Main()
