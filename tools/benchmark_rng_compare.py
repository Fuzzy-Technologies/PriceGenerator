"""Compare generation and export across local revisions in isolated workers."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import perf_counter

from tools.benchmark import ROOT, CanonicalJson, Environment, PeakRss
from tools.benchmark_rng import _CPUModel, _Measure


ENGINES = ("python", "pcg64")
SCOPES = {"full": ("generate_seconds", "csv_seconds"), "streamed": ("atomic_export_seconds",)}
COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def Git(*arguments):
    """Run a local Git read without changing the checkout."""

    return subprocess.run(
        ("git", *map(str, arguments)), cwd=ROOT, check=True, stdout=subprocess.PIPE,
        text=True, timeout=30,
    ).stdout.strip()


def FileHash(path):
    """Calculate SHA-256 using a bounded read."""

    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def Recipe():
    """Identify all checked-in modules that contribute to the measurement."""

    return {name: FileHash(ROOT / "tools" / name) for name in ("benchmark.py", "benchmark_rng.py", "benchmark_rng_compare.py")}


def Source(source, revision):
    """Identify the exact package source bytes and their base Git commit."""

    files = sorted((source / "pricegenerator").rglob("*.py"))
    hashes = {path.relative_to(source).as_posix(): FileHash(path) for path in files}

    return {"git_commit": revision, "python_source_sha256": hashlib.sha256(CanonicalJson(hashes).encode("ascii")).hexdigest()}


def MeasureStream(source, engine, rows, chunk_size):
    """Time the real atomic exporter with manifest hashing, flush, and replace."""

    sys.path.insert(0, str(source))
    import pricegenerator
    from pricegenerator import GenerationConfig
    from pricegenerator.streaming import ExportScenario

    if Path(pricegenerator.__file__).resolve().parents[1] != source:
        raise RuntimeError("The requested source was not imported")

    options = {"seed": 42, "timeframe_seconds": 60, "rng_engine": engine}
    config = GenerationConfig(horizon=rows, **options)

    with TemporaryDirectory(dir=ROOT / "build") as directory:
        staging = Path(directory)
        ExportScenario(GenerationConfig(horizon=16, **options), staging / "warmup.csv", chunk_size=chunk_size)
        destination = staging / "candles.csv"
        started = perf_counter()
        manifest = ExportScenario(config, destination, chunk_size=chunk_size)
        elapsed = perf_counter() - started
        peak_rss = PeakRss()
        digest = hashlib.sha256()
        lines = 0

        with destination.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
                lines += block.count(b"\n")

        if lines != rows + 1:
            raise RuntimeError("The streamed export row count differs from the requested size")

        return {
            "configuration": config.ToDict(),
            "library_version": pricegenerator.__version__,
            "atomic_export_seconds": elapsed,
            "export_peak_rss_bytes": peak_rss,
            "csv_bytes": destination.stat().st_size,
            "csv_sha256": digest.hexdigest(),
            "row_fingerprint": manifest["fingerprint"],
        }


def Worker(source, engine, scope, rows, chunk_size):
    """Reuse the original full measurement and verify the actual default RNG."""

    result = _Measure(source, engine, rows) if scope == "full" else MeasureStream(source, engine, rows, chunk_size)
    from pricegenerator import GenerationConfig

    if GenerationConfig().rng_engine != "python":
        raise RuntimeError("The actual default RNG differs from the measured Python baseline")

    return result


def Run(source, engine, scope, rows, chunk_size):
    """Collect and validate a single timed observation from a fresh interpreter."""

    command = [
        sys.executable, "-m", "tools.benchmark_rng_compare", "--worker", scope,
        "--source", str(source), "--engine", engine, "--rows", str(rows), "--chunk-size", str(chunk_size),
    ]
    completed = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, timeout=300)

    if completed.returncode:
        raise ValueError(f"Worker exited with status {completed.returncode}")

    observation = json.loads(completed.stdout)

    if not isinstance(observation, dict) or not isinstance(observation.get("configuration"), dict):
        raise ValueError("Worker result lacks a configuration object")

    CanonicalJson(observation)
    config = observation.get("configuration", {})
    expected = {"rng_engine": engine, "horizon": rows, "seed": 42, "model": "regime_v3", "timeframe_seconds": 60}

    if any(type(config.get(name)) is not type(value) or config[name] != value for name, value in expected.items()):
        raise ValueError("Worker configuration does not match the requested case")

    identity = ("csv_sha256", "row_fingerprint") if scope == "streamed" else ("csv_sha256",)

    if any(not SHA256.fullmatch(observation.get(name, "")) for name in identity) or type(observation.get("csv_bytes")) is not int or observation["csv_bytes"] <= 0:
        raise ValueError("Worker output size or hash is invalid")

    if not isinstance(observation.get("library_version"), str) or not observation["library_version"]:
        raise ValueError("Worker library version is invalid")

    for name in SCOPES[scope]:
        value = observation.get(name)

        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("Worker timing is invalid")

    counters = ("dataframe_bytes", "generation_peak_rss_bytes", "post_csv_peak_rss_bytes") if scope == "full" else ("export_peak_rss_bytes",)

    for name in counters:
        value = observation[name]

        if value is None and name != "dataframe_bytes":
            continue

        if type(value) is not int or value < 0:
            raise ValueError("Worker memory measurement is invalid")

    return observation


def Summarize(scope, observations):
    """Keep per-stage medians and the median total from paired measurements."""

    timings = SCOPES[scope]
    medians = {name: median(run[name] for run in observations) for name in timings}

    if scope == "full":
        medians["generate_and_csv_seconds"] = median(sum(run[name] for name in timings) for run in observations)

    return medians


def CheckOutputs(cases):
    """Require a stable scenario and exact output across revisions for each RNG."""

    for engine in ENGINES:
        baseline = cases["full"][engine]["baseline"][0]

        for scope in SCOPES:
            for name, observations in cases[scope][engine].items():
                first = observations[0]

                for run in observations:
                    if any(run[name] != baseline[name] for name in ("configuration", "csv_bytes", "csv_sha256")):
                        raise ValueError(f"The {engine} CSV or scenario differs across repeats, revisions, or scopes")

                    if run["library_version"] != first["library_version"] or run.get("row_fingerprint") != first.get("row_fingerprint"):
                        raise ValueError(f"The {engine} runtime identity or fingerprint differs across repeats")

                if first["library_version"] != cases["full"][engine][name][0]["library_version"]:
                    raise ValueError(f"The {engine} library version differs between full and streamed measurement")

        streams = cases["streamed"][engine]

        if streams["baseline"][0]["row_fingerprint"] != streams["candidate"][0]["row_fingerprint"]:
            raise ValueError(f"The {engine} streamed row fingerprint differs across revisions")


def Compare(baseline, candidate, rows, repeat, chunk_size):
    """Measure both sources sequentially on one host, reversing the run order."""

    sources = {"baseline": baseline, "candidate": candidate}
    cases = {scope: {engine: {name: [] for name in sources} for engine in ENGINES} for scope in SCOPES}

    for index in range(repeat):

        for scope in SCOPES:
            for engine in ENGINES:
                for name in (sources if index % 2 == 0 else reversed(sources)):
                    try:
                        cases[scope][engine][name].append(Run(sources[name], engine, scope, rows, chunk_size))

                    except (ValueError, KeyError, TypeError, OverflowError, OSError, subprocess.SubprocessError) as error:
                        raise ValueError(f"{name} {engine} {scope} run {index + 1}: {ErrorMessage(error)}") from error

    CheckOutputs(cases)

    return {
        scope: {
            engine: {
                name: {"medians": Summarize(scope, observations), "observations": observations}
                for name, observations in revisions.items()
            }
            for engine, revisions in engines.items()
        }
        for scope, engines in cases.items()
    }


def ErrorMessage(error):
    """Describe failed runs without including machine-specific paths."""

    if isinstance(error, subprocess.TimeoutExpired):
        return "A benchmark or Git subprocess exceeded its operation timeout"

    if isinstance(error, subprocess.CalledProcessError):
        return f"Git exited with status {error.returncode}"

    if isinstance(error, tarfile.TarError):
        return "Failed to extract the archived baseline package"

    if isinstance(error, OSError):
        return error.strerror or type(error).__name__

    return str(error)


def Main(argv=None):
    """Run a manual comparison and mark invalid measurements as failed."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-commit", help="Exact locally available baseline commit SHA.")
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--chunk-size", type=int, default=10_000)
    parser.add_argument("--output", type=Path, help="Record the comparison as JSON.")
    parser.add_argument("--worker", choices=SCOPES, help=argparse.SUPPRESS)
    parser.add_argument("--source", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--engine", choices=ENGINES, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if min(args.rows, args.repeat, args.chunk_size) < 1:
        parser.error("Rows, repeat, and chunk size must be positive")

    if args.worker is not None:
        print(CanonicalJson(Worker(args.source, args.engine, args.worker, args.rows, args.chunk_size)))

        return 0

    if args.baseline_commit is None or COMMIT.fullmatch(args.baseline_commit) is None:
        parser.error("Supply the exact 40-character baseline commit SHA")

    if args.output is None:
        parser.error("Supply --output for the JSON report")

    (ROOT / "build").mkdir(exist_ok=True)
    report = {
        "schema_version": 1, "rows": args.rows, "repetitions": args.repeat, "chunk_size": args.chunk_size,
        "baseline_commit": args.baseline_commit, "environment": {**Environment(), "cpu_model": _CPUModel()},
        "measurement": {
            "full": "Generate and WriteCSV timed separately; combined time is the sum for each run before taking its median.",
            "streamed": "ExportScenario including manifest fingerprint, flush, and atomic replacement.",
            "peak_rss": "Separate process-lifetime readings per stage including imports and warmup; null if unavailable.",
            "outside_timers": "Setup, warmup, memory sampling, output checks and file SHA-256.",
        },
        "recipe_sha256": Recipe(),
        "status": "error",
    }

    try:
        if Git("rev-parse", "--verify", f"{args.baseline_commit}^{{commit}}") != args.baseline_commit:
            raise ValueError("The baseline SHA does not identify a commit")

        candidate_revision = Git("rev-parse", "HEAD")

        with TemporaryDirectory() as temporary:
            baseline = Path(temporary).resolve()
            archive = baseline / "baseline.tar"
            Git("archive", "--format=tar", f"--output={archive}", args.baseline_commit, "pricegenerator")

            with tarfile.open(archive) as source:
                source.extractall(baseline, filter="data")

            report["sources"] = {"baseline": Source(baseline, args.baseline_commit), "candidate": Source(ROOT, candidate_revision)}
            results = Compare(baseline, ROOT, args.rows, args.repeat, args.chunk_size)

            if Source(ROOT, Git("rev-parse", "HEAD")) != report["sources"]["candidate"]:
                raise ValueError("Candidate source changed during measurement")

            if Recipe() != report["recipe_sha256"]:
                raise ValueError("Benchmark recipe changed during measurement")

            report["results"] = results
            report["status"] = "ok"

    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        report["error"] = {"type": type(error).__name__, "message": ErrorMessage(error)}

    try:
        with TemporaryDirectory(dir=args.output.parent) as temporary:
            pending = Path(temporary) / "report.json"
            pending.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            pending.replace(args.output)

    except OSError as error:
        report["status"] = "error"
        report["output_error"] = {"type": type(error).__name__, "message": ErrorMessage(error)}
        print(json.dumps(report, indent=2, allow_nan=False))

    return int(report["status"] != "ok")


if __name__ == "__main__":
    sys.exit(Main())
