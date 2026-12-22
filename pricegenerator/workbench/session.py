"""Adapt immutable scenario snapshots and canonical outputs to the terminal session."""

from collections.abc import Callable
from dataclasses import dataclass, replace
import json
from math import ceil
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import pandas as pd

from pricegenerator import streaming
from pricegenerator.config import COUNT_MODEL_ID, GenerationConfig
from pricegenerator.generation import Generate
from pricegenerator.io import WriteCSV
from pricegenerator.rendering.api import Chart
from pricegenerator.scenario import CreateManifest


PREVIEW_CANDLES = 48
LONG_RUN = 100_000
HTML_LIMIT = 25_000
CHUNK_SIZE = 10_000


class Cancelled(Exception):
    """Report a cooperative cancellation before output publication."""


@dataclass(frozen=True)
class Export:
    """Capture the settings and paths before starting a worker."""

    config: GenerationConfig
    destinations: tuple[Path, ...]


def PrepareExport(config: GenerationConfig, prefix: str, *, html: bool = False) -> Export:
    """Check the requested destinations without modifying the filesystem."""

    if not prefix.strip() or prefix.endswith(("/", "\\")):
        raise ValueError("Enter an output prefix ending in a filename")

    path = Path(prefix).expanduser()

    if not path.name or path.is_dir():
        raise ValueError("Enter an output prefix ending in a filename")

    if not path.parent.is_dir():
        raise ValueError(f"Output directory does not exist: {path.parent}")

    if html and config.horizon > HTML_LIMIT:
        raise ValueError(f"The prototype charts at most {HTML_LIMIT:,} candles. Use F3 for full CSV and manifest.")

    extensions = (".html",) if html else (".csv", ".json")
    destinations = tuple(path.with_name(path.name + suffix).absolute() for suffix in extensions)

    for destination in destinations:
        if os.path.lexists(destination):
            raise FileExistsError(f"Output already exists: {destination.name}")

    return Export(config, destinations)


def _Publish(sources: tuple[Path, ...], destinations: tuple[Path, ...]) -> None:
    """Publish complete files exclusively and report a failure after partial publication."""

    linked = []

    try:
        for source, destination in zip(sources, destinations):
            # A hard link in the same filesystem creates the name exclusively.
            os.link(source, destination)
            linked.append(destination.name)

    except OSError as error:
        # The published name may already belong to another writer. Leave it alone.
        if linked:
            reason = error.strerror or str(error)
            raise OSError(f"Partial output. Published {', '.join(linked)}. Could not create {destination.name}: {reason}") from error

        raise


def RunExport(job: Export, cancelled: Event, progress: Callable[[int, int], None]) -> str:
    """Generate in a sibling staging directory and publish only complete outputs."""

    config = job.config

    def CheckProgress(completed: int, total: int) -> None:
        """Observe cancellation at a chunk boundary before notifying the UI."""

        if cancelled.is_set():
            raise Cancelled

        progress(completed, total)

    CheckProgress(0, config.horizon)

    with TemporaryDirectory(prefix=".pricegenerator-", dir=job.destinations[0].parent) as folder:
        sources = tuple(Path(folder) / destination.name for destination in job.destinations)
        export_scenario = getattr(streaming, "ExportScenario", None)

        if len(sources) == 1:
            data = Generate(config)
            CheckProgress(len(data), config.horizon)
            Chart(data, sources[0], view=False)

        else:
            if export_scenario is not None:
                manifest = export_scenario(config, sources[0], chunk_size=CHUNK_SIZE, progress=CheckProgress)

            else:
                # Allow ordinary scenarios in a standalone prototype checkout before #208.
                if config.horizon >= LONG_RUN:
                    raise RuntimeError("Long exports require the streaming scenario API")

                data = Generate(config)
                CheckProgress(len(data), config.horizon)
                WriteCSV(data, sources[0], volume_as_count=config.model == COUNT_MODEL_ID)
                manifest = CreateManifest(config, data)

            sources[1].write_text(json.dumps(manifest, allow_nan=False, indent=2) + "\n", encoding="utf-8")

        if cancelled.is_set():
            raise Cancelled

        _Publish(sources, job.destinations)

    return ", ".join(destination.name for destination in job.destinations)


def MakePreview(config: GenerationConfig) -> pd.DataFrame:
    """Generate only the leading candles, even if the draft describes a huge run."""

    return Generate(replace(config, horizon=min(config.horizon, PREVIEW_CANDLES)))


def DrawCandles(data: pd.DataFrame, columns: int, rows: int) -> str:
    """Render a compact, monochrome OHLC preview with distinct up/down bodies."""

    label_width = 10
    visible = data.tail(max(columns - label_width, 1))
    high, low = visible.high.max(), visible.low.min()
    span = high - low
    grid = [[" "] * len(visible) for _ in range(rows)]

    def Level(price: float) -> int:
        """Map one price to a row counting down from the highest wick."""

        return round((high - price) / span * (rows - 1)) if span else rows // 2

    for column, candle in enumerate(visible.itertuples()):
        for row in range(Level(candle.high), Level(candle.low) + 1):
            grid[row][column] = "│"

        body = "█" if candle.close > candle.open else "░" if candle.close < candle.open else "─"
        levels = sorted((Level(candle.open), Level(candle.close)))

        for row in range(levels[0], levels[1] + 1):
            grid[row][column] = body

    lines = []

    for row, pixels in enumerate(grid):
        label = f"{high - span * row / (rows - 1):.3g}" if row in {0, rows - 1, ceil(rows / 2)} else ""
        lines.append(f"{label:<{label_width - 1}} " + "".join(pixels))

    view = f"Last {len(visible)} of first {len(data)} candles" if len(visible) < len(data) else f"First {len(data)} candles"

    return "\n".join((view, *lines, "█ up  ░ down  ─ flat"))
