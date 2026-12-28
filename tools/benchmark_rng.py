"""Compare complete validated OHLCV generation and CSV writing in fresh processes."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from tools.benchmark import ROOT, CanonicalJson, Environment, PeakRss, SourceIdentity


def _Measure(source: Path, engine: str, rows: int) -> dict:
    """Warm up the selected runtime, time each operation and verify the CSV shape."""

    sys.path.insert(0, str(source))
    import pricegenerator
    from pricegenerator import Generate, GenerationConfig, WriteCSV

    if Path(pricegenerator.__file__).resolve().parents[1] != source:
        raise RuntimeError(f"The requested runtime was not imported from {source}")

    if engine == "release" and pricegenerator.__version__ != "2.2.1":
        raise RuntimeError("The baseline must be the released PriceGenerator 2.2.1 package")

    options = {"seed": 42, "timeframe_seconds": 60}

    if engine != "release":
        options["rng_engine"] = engine

    config = GenerationConfig(horizon=rows, **options)

    with TemporaryDirectory(dir=ROOT / "build") as directory:
        staging = Path(directory)
        warmup = Generate(GenerationConfig(horizon=16, **options))
        WriteCSV(warmup, staging / "warmup.csv", volume_as_count=True)
        destination = staging / "candles.csv"
        started = perf_counter()
        candles = Generate(config)
        generated = perf_counter()
        generation_peak_rss = PeakRss()
        csv_started = perf_counter()
        WriteCSV(candles, destination, volume_as_count=True)
        csv_elapsed = perf_counter() - csv_started
        csv_peak_rss = PeakRss()
        digest = hashlib.sha256()
        lines = 0

        with destination.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
                lines += block.count(b"\n")

        if len(candles) != rows or lines != rows + 1:
            raise RuntimeError("The generated or exported row count differs from the requested size")

        return {
            "configuration": config.ToDict(),
            "library_version": pricegenerator.__version__,
            "generate_seconds": generated - started,
            "csv_seconds": csv_elapsed,
            "generation_peak_rss_bytes": generation_peak_rss,
            "post_csv_peak_rss_bytes": csv_peak_rss,
            "dataframe_bytes": int(candles.memory_usage(deep=True).sum()),
            "csv_bytes": destination.stat().st_size,
            "csv_sha256": digest.hexdigest(),
        }


def _Summary(observations: list[dict]) -> dict:
    """Calculate the per-stage medians and lifetime peak RSS over fresh processes."""

    first = observations[0]
    invariant_fields = ("configuration", "library_version", "dataframe_bytes", "csv_bytes", "csv_sha256")

    if any(run[field] != first[field] for run in observations for field in invariant_fields):
        raise RuntimeError("Measurements disagree on deterministic output or runtime identity")

    summary = {field: first[field] for field in invariant_fields}
    summary["median_generate_seconds"] = median(run["generate_seconds"] for run in observations)
    summary["median_csv_seconds"] = median(run["csv_seconds"] for run in observations)
    summary["median_candles_per_second"] = first["configuration"]["horizon"] / summary["median_generate_seconds"]

    for field in ("generation_peak_rss_bytes", "post_csv_peak_rss_bytes"):
        summary[field] = max((run[field] for run in observations if run[field] is not None), default=None)

    return summary


def _CPUModel() -> str:
    """Report the CPU model from Linux when available."""

    cpuinfo = Path("/proc/cpuinfo")

    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition(":")

            if name.strip() == "model name":
                return value.strip()

    return platform.processor() or platform.machine()


def _Compare(rows: int, repeat: int, released: Path | None) -> dict:
    """Run the public APIs on matched inputs and retain each observation."""

    source_identity = SourceIdentity()
    recipe_path = Path(__file__)
    recipe = recipe_path.read_bytes()
    variants = {"python": ROOT, "pcg64": ROOT}

    if released is not None:
        variants = {"release": released, **variants}

    results: dict[str, list[dict]] = {engine: [] for engine in variants}

    for _ in range(repeat):
        for engine, source in variants.items():
            command = [sys.executable, "-m", "tools.benchmark_rng", "--rows", str(rows), "--worker", engine, "--source", str(source)]
            run = subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True, timeout=300)
            results[engine].append(json.loads(run.stdout))

    summaries = {label: _Summary(observations) for label, observations in results.items()}

    if released is not None and summaries["release"]["csv_sha256"] != summaries["python"]["csv_sha256"]:
        raise RuntimeError("The checkout's Python engine differs from the released CSV")

    if SourceIdentity() != source_identity or recipe_path.read_bytes() != recipe:
        raise RuntimeError("The source or benchmark recipe changed during measurement")

    observation_fields = ("generate_seconds", "csv_seconds", "generation_peak_rss_bytes", "post_csv_peak_rss_bytes")

    for label, summary in summaries.items():
        summary["observations"] = [{field: run[field] for field in observation_fields} for run in results[label]]

    return {
        "rows": rows,
        "repetitions": repeat,
        "measurement": {
            "generation": "Generate, including construction and validation of the complete canonical DataFrame",
            "csv": "WriteCSV, including validation, integer volume formatting and buffered local file write through close",
            "peak_rss": "Maximum process lifetime resident memory across repeats at the end of each stage, including imports and warmup",
            "outside_timers": "Imports, configuration, 16-candle warmup, row-count checks and CSV checksums",
        },
        "environment": {**Environment(), "cpu_model": _CPUModel()},
        "source": {
            "base_commit": source_identity["git_commit"],
            "measured_source_sha256": hashlib.sha256(CanonicalJson(source_identity["source_sha256"]).encode("ascii")).hexdigest(),
            "recipe_sha256": hashlib.sha256(recipe).hexdigest(),
        },
        "results": summaries,
    }


def Main() -> None:
    """Run the default five measurements per engine or one isolated child."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--released-package-path", type=Path, help="Directory containing the installed 2.2.1 wheel contents.")
    parser.add_argument("--output", type=Path, help="Write the complete JSON evidence here.")
    parser.add_argument("--worker", choices=("release", "python", "pcg64"), help=argparse.SUPPRESS)
    parser.add_argument("--source", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.rows < 1 or args.repeat < 1:
        parser.error("Rows and repeat must be positive")

    if args.worker is not None:
        print(CanonicalJson(_Measure(args.source, args.worker, args.rows)))

        return

    (ROOT / "build").mkdir(exist_ok=True)
    released = None if args.released_package_path is None else args.released_package_path.resolve()

    if released is not None and (released == ROOT or not (released / "pricegenerator" / "__init__.py").is_file()):
        parser.error("Supply a separate directory containing the installed 2.2.1 wheel contents")

    report = _Compare(args.rows, args.repeat, released)
    rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"

    if args.output is None:
        print(rendered, end="")

    else:
        args.output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    Main()
