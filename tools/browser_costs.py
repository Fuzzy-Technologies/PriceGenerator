"""Prepare paired offline HTML and source fixtures for the browser cost study."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from threading import Event
from time import perf_counter

import numpy as np
import pandas as pd

from pricegenerator import GenerationConfig
from pricegenerator.rendering.api import PrepareChart
from pricegenerator.rendering.interactive import RenderInteractive
from pricegenerator.rendering.spec import ChartSeries
from pricegenerator.workbench.session import Cancelled, PrepareExport, RunExport
from tools.benchmark import Environment, PeakRss, SourceIdentity
from tools.multiscale_study import Fixture


ROW_WIDTH = 7
MAX_CASE = 1_000_000


def _Milliseconds(started: float) -> float:
    """Return elapsed milliseconds from the monotonic timer."""

    return (perf_counter() - started) * 1000


def _WriteJSON(path: Path, payload: dict) -> None:
    """Record one complete measurement without overwriting an earlier result."""

    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, allow_nan=False)
        handle.write("\n")


def _Source(path: Path, count: int) -> tuple[np.ndarray, float | None]:
    """Reuse a study prefix or create the exact seeded fixture in a new file."""

    created = None

    if not path.exists():
        started = perf_counter()
        fixture = Fixture(count)

        with path.open("xb") as handle:
            fixture.tofile(handle)

        created = _Milliseconds(started)

    size = path.stat().st_size
    width = ROW_WIDTH * np.dtype("<f8").itemsize

    if size % width or size < count * width:
        raise ValueError(f"{path} does not contain {count:,} full study rows")

    return np.memmap(path, dtype="<f8", mode="r", shape=(count, ROW_WIDTH)), created


def _Prepare(directory: Path, count: int, mode: str, input_path: Path | None) -> Path:
    """Measure ingestion, HTML rendering and writing as separate costs."""

    name = f"{mode}-{count}"
    html_path = directory / f"{name}.html"
    manifest_path = directory / f"{name}.json"

    if html_path.exists() or manifest_path.exists():
        raise FileExistsError("Choose a new output directory for each study run")

    source_path = input_path if input_path is not None else directory / "source.bin"

    if input_path is not None and not source_path.is_file():
        raise FileNotFoundError(source_path)

    source, source_create_ms = _Source(source_path, count)
    started = perf_counter()
    frame = pd.DataFrame(source[:, 1:6], columns=["open", "high", "low", "close", "volume"])
    frame.insert(0, "datetime", pd.to_datetime(source[:, 0].astype(np.int64), unit="ms", utc=True))
    sma = ChartSeries("source-sma", "Source SMA20", tuple(None if np.isnan(value) else value for value in source[:, 6]),
                      visible=True, group="Source indicators")
    spec = PrepareChart(frame, title="PriceGenerator · source minute candles", series=(sma,))
    prepare_ms = _Milliseconds(started)
    started = perf_counter()
    html = RenderInteractive(spec, multiscale=mode == "multiscale")
    render_ms = _Milliseconds(started)
    started = perf_counter()

    with html_path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(html)

    write_ms = _Milliseconds(started)
    _WriteJSON(manifest_path, {
        "rows": count, "mode": mode, "source": str(source_path.resolve()), "source_bytes": source.nbytes,
        "source_sha256": sha256(memoryview(source).cast("B")).hexdigest(), "source_create_ms": source_create_ms,
        "prepare_ms": prepare_ms, "render_html_ms": render_ms, "write_html_ms": write_ms,
        "html": html_path.name, "html_bytes": html_path.stat().st_size, "python_peak_rss_bytes": PeakRss(),
        "environment": Environment(), "implementation": SourceIdentity(), "tool_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
    })

    return manifest_path


def _CheckWorkbench(directory: Path) -> Path:
    """Exercise production cancellation and a competing writer without overwriting output."""

    config = GenerationConfig(horizon=64, seed=42, rng_engine="pcg64")
    previous = b"A complete earlier export\n"
    cancelled = Event()
    cancelled_job = PrepareExport(config, str(directory / "cancelled"), html=True)
    competing_job = PrepareExport(config, str(directory / "competing"), html=True)

    def CancelAfterGeneration(completed: int, total: int) -> None:
        """Request cancellation after generation but before publication."""

        if completed == total:
            cancelled.set()

    try:
        RunExport(cancelled_job, cancelled, CancelAfterGeneration)

    except Cancelled:
        pass

    else:
        raise RuntimeError("The workbench published a cancelled export")

    with competing_job.destinations[0].open("xb") as handle:
        handle.write(previous)

    try:
        RunExport(competing_job, Event(), lambda *_: None)

    except FileExistsError:
        pass

    else:
        raise RuntimeError("The workbench overwrote a competing export")

    if cancelled_job.destinations[0].exists() or competing_job.destinations[0].read_bytes() != previous or tuple(directory.glob(".pricegenerator-*")):
        raise RuntimeError("A failed export modified an output or left staged files")

    report = directory / "workbench-failures.json"
    _WriteJSON(report, {"cancelled_export_absent": True, "competing_export_preserved": True, "staging_removed": True})

    return report


def Main() -> None:
    """Create artifacts for one cohort or check workbench publication failures."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rows", type=int, default=MAX_CASE)
    parser.add_argument("--mode", choices=("ordinary", "multiscale"), default="multiscale")
    parser.add_argument("--source", type=Path, help="Use a prefix of an existing #242 packed Float64 file.")
    parser.add_argument("--check-workbench", action="store_true", help="Check cancellation and concurrent-write protection.")
    options = parser.parse_args()

    if not 1000 <= options.rows <= MAX_CASE:
        parser.error("The browser cost study supports 1,000 to one million source rows")

    options.output.mkdir(parents=True, exist_ok=True)
    manifest = (_CheckWorkbench(options.output) if options.check_workbench else
                _Prepare(options.output, options.rows, options.mode, options.source))
    print(manifest)


if __name__ == "__main__":
    Main()
