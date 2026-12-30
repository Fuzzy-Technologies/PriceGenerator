"""Measure isolated scenario stages and verify the actual work done for F2."""

from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch


def _Plan(mode, rows, seed):
    """Match origin, hourly schedule, initial price, horizon and seed."""

    if mode == "legacy":
        from pricegenerator import GenerationConfig

        return GenerationConfig(horizon=rows, seed=seed)

    from pricegenerator.scenarios import CompileScenario, PhaseSpec, ScenarioSpec

    width = rows if mode == "single" else 1_000
    phases = tuple(PhaseSpec(min(rows - start, width), drift_log_return_per_bar=0 if mode == "single"
                             else (-1) ** (start // width) * .00001) for start in range(0, rows, width))

    return CompileScenario(ScenarioSpec(phases, seed=seed))


def _Consumed(plan, mode):
    """Observe the real producer in a second, untimed preview with no artificial cap."""

    from pricegenerator.workbench.session import MakePreview

    consumed = 0

    if mode == "legacy":
        from pricegenerator import generation

        producer = generation.GenerateRows

        def Counted(config):
            """Count each row consumed by the ordinary Python generator."""

            nonlocal consumed

            for row in producer(config):
                consumed += 1

                yield row

        observer = patch.object(generation, "GenerateRows", Counted)

    else:
        from pricegenerator.rng import WavesRNG

        draw = WavesRNG.DrawBatch

        def Measured(rng, size):
            """Count every stochastic draw row, including discarded overproduction."""

            nonlocal consumed
            values = draw(rng, size)
            consumed += len(values)

            return values

        observer = patch.object(WavesRNG, "DrawBatch", Measured)

    with observer:
        observed = MakePreview(plan)

    if consumed != min(48, plan.horizon) or len(observed) != consumed:
        raise RuntimeError(f"unbounded preview consumed {consumed} bars for {len(observed)} visible candles")

    return consumed


def _Peak():
    """Return process peak resident bytes, including imports and materialized frames."""

    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            """Map PROCESS_MEMORY_COUNTERS for a local Windows process."""

            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak", ctypes.c_size_t),
                        ("remaining", ctypes.c_size_t * 7)]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)

        if not ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError()

        return counters.peak

    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def Sample(mode, rows, seed, root):
    """Time one warm-import run in a fresh process, keeping I/O outside generation."""

    import numpy as np
    import pandas as pd

    from pricegenerator import streaming
    from pricegenerator.workbench.session import MakePreview

    if Path(streaming.__file__).resolve() != root / "pricegenerator/streaming.py":
        raise RuntimeError("The package does not match --source-root")

    if mode != "legacy":
        __import__("pricegenerator.scenarios.clock")

    start = perf_counter()
    plan = _Plan(mode, rows, seed)
    compiled = perf_counter()
    preview = MakePreview(plan)
    previewed = perf_counter()
    consumed = _Consumed(plan, mode)
    start_generation = perf_counter()
    frames = list(streaming.GenerateChunks(plan, chunk_size=10_000))
    generated = perf_counter()

    if sum(map(len, frames)) != rows or not preview.equals(frames[0].iloc[:len(preview)]):
        raise RuntimeError("generated output does not match its F2 prefix and horizon")

    with TemporaryDirectory() as folder:
        destination = Path(folder) / "scenario.csv"
        start_csv = perf_counter()
        streaming.WriteCSVChunks(iter(frames), destination)
        written = perf_counter()
        digest = sha256()

        with destination.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)

        source = sha256()

        for path in sorted((root / "pricegenerator").rglob("*.py")):
            source.update(path.relative_to(root).as_posix().encode() + b"\0" + sha256(path.read_bytes()).digest())

        return {
            "mode": mode, "rows": rows, "seed": seed, "phases": len(getattr(plan, "phases", ())),
            "python": platform.python_version(), "os": platform.platform(), "numpy": np.__version__, "pandas": pd.__version__,
            "package_source_sha256": source.hexdigest(), "csv_sha256": digest.hexdigest(), "csv_bytes": destination.stat().st_size,
            "consumed_bars": consumed, "compile_s": compiled - start, "preview_s": previewed - compiled,
            "generation_s": generated - start_generation, "csv_s": written - start_csv, "peak_rss_bytes": _Peak(),
        }


def Repeated(script, mode, rows, seed, root, repetitions):
    """Run isolated trials and return every observation, median and median absolute deviation."""

    if repetitions < 2 or rows < 1:
        raise ValueError("use at least two trials and a positive horizon")

    command = [sys.executable, str(script), "--source-root", str(root), "--scenario-sample", mode,
               "--sizes", str(rows), "--seed", str(seed)]
    samples = [json.loads(subprocess.check_output(command, timeout=600)) for _ in range(repetitions)]
    record = dict(samples[0])

    for key in ("compile_s", "preview_s", "generation_s", "csv_s", "peak_rss_bytes"):
        values = [sample.pop(key) for sample in samples]
        center = median(values)
        record[key] = {"samples": values, "median": center, "mad": median(abs(value - center) for value in values)}

    if any(entry != samples[0] for entry in samples[1:]):
        raise RuntimeError("identity or output changed across matching trials")

    return record
