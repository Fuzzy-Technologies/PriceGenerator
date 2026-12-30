"""Fit editable scenarios from local training data, keeping evidence separate."""

from collections import deque
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pricegenerator.scenarios import CompileScenario, ScenarioSpec
from pricegenerator.scenarios.blocks import BindSessionBlocks, SessionBlockPlan
from pricegenerator.scenarios.history import ReadReference, ReferenceHistory
from pricegenerator.scenarios.phase_estimates import FitPhaseStatistics, PhaseFitOptions
from pricegenerator.scenarios.shape import DetectPhases, RefitPhases, ShapeOptions
from pricegenerator.scenarios.targets import TargetRows


@dataclass(frozen=True, slots=True)
class FitResult:
    """Expose the editable inputs separately from read-only observations."""

    spec: ScenarioSpec | SessionBlockPlan
    _diagnostics: str

    def Diagnostics(self) -> dict:
        """Return detached standard JSON values for a report or editor."""

        return json.loads(self._diagnostics)


def FitScenario(
    reference: str | Path | ReferenceHistory, *, mode: Literal["statistical", "shape", "blocks"] = "statistical",
    seed: int = 0, granularity: float = .0035, minimum_bars: int = 12, boundaries: tuple[int, ...] | None = None,
    block_length: int | None = None, options: PhaseFitOptions = PhaseFitOptions(),
) -> FitResult:
    """Fit the supplied training interval, without opening any evaluation file.

    A regular OHLCV CSV is sufficient. Pass a validated ReferenceHistory for
    sessions, price-only sources or explicit units. The statistical and shape
    configurations are portable. Block paths always require the original data.
    The generation seed does not select phase boundaries or uncertainty draws.
    """

    if mode not in ("statistical", "shape", "blocks"):
        raise ValueError("mode must be statistical, shape or blocks")

    if type(seed) is not int:
        raise ValueError("generation seed must be an integer")

    if mode != "blocks" and block_length is not None:
        raise ValueError("block_length is only available in blocks mode")

    if mode != "statistical" and options != PhaseFitOptions():
        raise ValueError("phase estimation options require statistical mode")

    history = reference if isinstance(reference, ReferenceHistory) else ReadReference(reference)
    frame = history.Frame()
    shape = statistics = None

    if mode == "blocks":
        if boundaries is not None or granularity != .0035 or minimum_bars != 12:
            raise ValueError("blocks do not use phase controls")

        spec = BindSessionBlocks(history, seed=seed, block_length=1 if block_length is None else block_length)

    else:
        settings = ShapeOptions(granularity=granularity, minimum_bars=minimum_bars)
        shape = (DetectPhases(frame, options=settings) if boundaries is None
                 else RefitPhases(frame, boundaries, options=settings))

        if mode == "statistical":
            statistics = FitPhaseStatistics(history, shape.boundaries, options=options)
            phases = statistics.ToPhaseSpecs()

        else:
            phases = shape.ToPhaseSpecs()

        spec = ScenarioSpec(phases, initial_price=shape.initial_price, clock=history.clock, seed=seed,
                            instrument_id=history.description.instrument if mode == "statistical" else None)
        plan = CompileScenario(spec)

        if mode == "shape":
            # A finite target can still overflow its scripted wick or lose a
            # subnormal move. Check the actual recurrence without retaining bars.
            deque(TargetRows(plan), maxlen=0)

    diagnostics = {
        "kind": "scenario_fit", "version": 1, "mode": mode, "generation_seed": seed,
        "source_sha256": history.source_sha256, "calendar_fingerprint": history.calendar_fingerprint,
        "description": asdict(history.description), "observations": len(frame),
        "first_timestamp": frame["datetime"].iloc[0].isoformat(), "last_timestamp": frame["datetime"].iloc[-1].isoformat(),
        "shape": None if shape is None else asdict(shape),
        "statistics": None if statistics is None else statistics.ToDict(),
        "reference_required": mode == "blocks",
        "scope": "Descriptive fit of the supplied training data. No independent holdout assessment.",
    }

    return FitResult(spec, json.dumps(diagnostics, allow_nan=False, sort_keys=True))


def SaveFit(result: FitResult, output: Path, *, diagnostics: Path | None = None) -> None:
    """Publish complete files without replacing any pre-existing destination.

    Stage beside each destination. A same-filesystem hard link publishes a
    complete file exclusively, including when another writer wins the race.
    Publish the configuration last. Roll back only our own diagnostic link.
    """

    files = [(output, result.spec.ToDict())]

    if diagnostics is not None:
        files.insert(0, (diagnostics, result.Diagnostics()))

    staged = []
    published = []

    try:
        for destination, values in files:
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(f"fit output already exists: {destination}")

            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                    prefix=f".{destination.name}.", suffix=".tmp", delete=False) as stream:
                staged.append((Path(stream.name), destination))
                json.dump(values, stream, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())

        for source, destination in staged:
            os.link(source, destination)
            published.append((source, destination))

    except BaseException:
        for source, destination in published:
            if destination.exists() and not destination.is_symlink() and source.samefile(destination):
                destination.unlink()

        raise

    finally:
        for source, _ in staged:
            source.unlink(missing_ok=True)
