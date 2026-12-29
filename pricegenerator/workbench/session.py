"""Adapt immutable scenario snapshots and canonical outputs to the terminal session."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
import json
from math import ceil
import os
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from threading import Event

import pandas as pd

from pricegenerator import streaming
from pricegenerator.cli import _ReadJSON
from pricegenerator.config import COUNT_MODEL_ID, GenerationConfig
from pricegenerator.generation import Generate
from pricegenerator.io import WriteCSV
from pricegenerator.rendering.api import Chart
from pricegenerator.scenario import CreateManifest
from pricegenerator.scenarios import ScenarioSpec
from pricegenerator.scenarios.plan import ScenarioPlan


PREVIEW_CANDLES = 48
LONG_RUN = 100_000
HTML_LIMIT = 25_000
CHUNK_SIZE = 10_000


class Cancelled(Exception):
    """Report a cooperative cancellation before output publication."""


@dataclass(frozen=True)
class Export:
    """Capture the settings and paths before starting a worker."""

    config: GenerationConfig | ScenarioPlan
    destinations: tuple[Path, ...]


def PrepareExport(config: GenerationConfig | ScenarioPlan, prefix: str, *, html: bool = False) -> Export:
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


def _PresetPath(filename: str | Path) -> Path:
    """Resolve an explicitly entered filename relative to the working directory."""

    name = str(filename)

    if not name.strip() or name.endswith(("/", "\\")):
        raise ValueError("Enter a preset filename")

    return Path(filename).expanduser().absolute()


def LoadPreset(filename: str | Path) -> GenerationConfig | ScenarioSpec:
    """Validate a local JSON configuration before it can replace the draft."""

    path = _PresetPath(filename)

    if not S_ISREG(path.stat().st_mode):
        raise ValueError("Preset must be a regular file")

    try:
        values = _ReadJSON(path)

    except RecursionError as error:
        raise ValueError("Preset JSON is nested too deeply") from error

    if not isinstance(values, dict):
        raise ValueError("Configuration JSON must be an object")

    try:
        if "kind" in values:
            return ScenarioSpec.FromDict(values)

        return GenerationConfig.FromDict(values)

    except OverflowError as error:
        raise ValueError("Preset values exceed the supported range") from error


def SavePreset(config: GenerationConfig | ScenarioSpec, filename: str | Path) -> Path:
    """Publish the complete CLI-compatible configuration under a new name only."""

    destination = _PresetPath(filename)

    if os.path.lexists(destination):
        raise FileExistsError(f"Preset already exists: {destination.name}. Choose a new filename.")

    if not destination.parent.is_dir():
        raise ValueError(f"Preset directory does not exist: {destination.parent}")

    serialized = json.dumps(config.ToDict(), indent=2, allow_nan=False) + "\n"

    with TemporaryDirectory(prefix=".pricegenerator-", dir=destination.parent) as folder:
        staged = Path(folder) / "preset.json"
        staged.write_text(serialized, encoding="utf-8")

        try:
            _Publish((staged,), (destination,))

        except FileExistsError as error:
            raise FileExistsError(f"Preset already exists: {destination.name}. Choose a new filename.") from error

    return destination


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
            if isinstance(config, ScenarioPlan):
                frames = []
                completed = 0

                for chunk in streaming.GenerateChunks(config, chunk_size=CHUNK_SIZE):
                    frames.append(chunk)
                    completed += len(chunk)
                    CheckProgress(completed, config.horizon)

                data = pd.concat(frames, ignore_index=True)

            else:
                data = Generate(config)
                CheckProgress(len(data), config.horizon)

            Chart(data, sources[0], view=False)

        else:
            if export_scenario is not None:
                manifest = export_scenario(config, sources[0], chunk_size=CHUNK_SIZE, progress=CheckProgress)

            else:
                if isinstance(config, ScenarioPlan):
                    raise RuntimeError("Wave exports require the streaming scenario API")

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


def MakePreview(config: GenerationConfig | ScenarioPlan) -> pd.DataFrame:
    """Consume only the first candles and retain the complete wave execution plan."""

    if isinstance(config, ScenarioPlan):
        chunks = streaming.GenerateChunks(config, chunk_size=min(config.horizon, PREVIEW_CANDLES))

        with closing(chunks):
            return next(chunks)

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
