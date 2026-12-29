"""Adapt explicit generation, replay, validation, analysis, comparison and charts."""

import argparse
import json
from pathlib import Path
from typing import Any

from pricegenerator.config import GenerationConfig
from pricegenerator.rng import RNG_ENGINE_CHOICES


def _JSONPairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON members instead of silently replacing input values."""

    result = {}

    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate JSON object member: {name}")

        result[name] = value

    return result


def _JSONConstant(value: str) -> None:
    """Reject nonstandard JSON floating constants before configuration handling."""

    raise ValueError(f"Nonstandard JSON constant: {value}")


def _ReadJSON(path: Path) -> Any:
    """Read strict JSON inputs with no duplicate members or nonfinite constants."""

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_JSONPairs, parse_constant=_JSONConstant)


def _DistinctPaths(inputs: list[Path | None], outputs: list[Path | None]) -> None:
    """Prevent adapters from overwriting inputs or two outputs sharing one file."""

    sources = [path.resolve() for path in inputs if path is not None]
    destinations = [path.resolve() for path in outputs if path is not None]

    for index, destination in enumerate(destinations):
        for previous in [*sources, *destinations[:index]]:
            if destination == previous or (destination.exists() and previous.exists() and destination.samefile(previous)):
                raise ValueError("output paths must be distinct and must not overwrite any input")


def _WriteJSON(value: Any, destination: Path | None) -> None:
    """Serialize standard JSON to the requested output or standard output."""

    serialized = json.dumps(value, indent=2, allow_nan=False) + "\n"

    if destination is None:
        print(serialized, end="")

    else:
        destination.write_text(serialized, encoding="utf-8")


class _PhaseSource(argparse.Action):
    """Prevent argparse from silently replacing a previous phase source."""

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        """Store exactly one input, even if a flag is repeated."""

        if namespace.config is not None or namespace.waves is not None:
            parser.error("provide only one --waves or --config input")

        setattr(namespace, self.dest, values)


def _GenerationArguments(parser: argparse.ArgumentParser, *, single_path: bool = False) -> None:
    """Expose the same generation options for single paths and ensembles."""

    if single_path:
        parser.add_argument("--config", type=Path, action=_PhaseSource,
                            help="JSON scenario or legacy configuration. Only legacy fields accept overrides.")
        parser.add_argument("--waves", action=_PhaseSource, help="Direction and bars, e.g. up:50,down:100,sideways:150.")

    else:
        parser.add_argument("--config", type=Path, help="JSON GenerationConfig. Explicit flags override fields.")

    parser.add_argument("--seed", type=int)
    parser.add_argument("--rng-engine", choices=RNG_ENGINE_CHOICES, help="Random engine (default: python).")
    parser.add_argument("--horizon", type=int)
    parser.add_argument("--start", help="Timezone-aware ISO timestamp.")
    parser.add_argument("--timeframe-seconds", type=int)


def _ConfigurationValues(arguments: argparse.Namespace) -> dict[str, Any]:
    """Read one snapshot for both format detection and validation."""

    configuration = {} if arguments.config is None else _ReadJSON(arguments.config)

    if not isinstance(configuration, dict):
        raise ValueError("configuration JSON must be an object")

    return configuration


def _ReadConfiguration(arguments: argparse.Namespace, configuration: dict[str, Any]) -> GenerationConfig:
    """Load a legacy regime configuration with explicit command-line overrides."""

    for name in ("seed", "horizon", "start", "timeframe_seconds", "rng_engine"):
        if getattr(arguments, name) is not None:
            configuration[name] = getattr(arguments, name)

    if getattr(arguments, "model", None):
        configuration["model"] = arguments.model

    return GenerationConfig.FromDict(configuration)


def _EnsembleOutputArguments(parser: argparse.ArgumentParser) -> None:
    """Define identical report and chart destinations for generation and replay."""

    parser.add_argument("--workers", type=int, default=1, help="Number of worker processes (default: 1).")
    parser.add_argument("--output", type=Path, help="Write the JSON report here instead of stdout.")
    parser.add_argument("--chart", type=Path, help="Export path-zero candles and pointwise quantiles; choose format by suffix.")


def _Parser() -> argparse.ArgumentParser:
    """Describe the intentional v2 commands without historical flag aliases."""

    parser = argparse.ArgumentParser(prog="pricegenerator", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="Generate canonical OHLCV from explicit reproducible inputs.")
    _GenerationArguments(generate, single_path=True)
    generate.add_argument("--output", type=Path, required=True)
    generate.add_argument("--manifest", type=Path)
    generate.add_argument("--model", choices=("regime_v2", "regime_v3", "scripted_v1", "bootstrap_v1"))
    generate.add_argument("--reference", type=Path, help="Original source CSV for bootstrap or session blocks.")
    fit = commands.add_parser("fit", help="Fit an editable scenario from local training candles.")
    fit.add_argument("--reference", type=Path, required=True, help="Regular OHLCV training CSV.")
    fit.add_argument("--output", type=Path, required=True, help="New scenario JSON. Existing files are preserved.")
    fit.add_argument("--diagnostics", type=Path, help="Separate fit evidence and parameter origins.")
    fit.add_argument("--mode", choices=("statistical", "shape", "blocks"), default="statistical")
    fit.add_argument("--seed", type=int, default=0, help="Generation seed, independent of estimation (default: 0).")
    fit.add_argument("--granularity", type=float, help="Log-price split penalty scale (default: 0.0035).")
    fit.add_argument("--minimum-bars", type=int, help="Minimum phase length (default: 12).")
    fit.add_argument("--block-length", type=int, help="Maximum contiguous block length in blocks mode.")
    replay = commands.add_parser("replay", help="Verify a manifest and reproduce canonical OHLCV.")
    replay.add_argument("input", type=Path)
    replay.add_argument("--reference", type=Path, help="Original source CSV for bootstrap or session blocks.")
    replay.add_argument("--output", type=Path, required=True)
    replay.add_argument("--allow-environment-change", action="store_true", help="Still require exact fingerprint equality.")
    validate = commands.add_parser("validate", help="Validate canonical CSV and print structural evidence.")
    validate.add_argument("input", type=Path)
    validate.add_argument("--timezone", help="Explicit timezone for imported naive timestamps.")
    validate.add_argument("--timeframe-seconds", type=int)
    validate.add_argument("--no-gaps", action="store_true")
    analyze = commands.add_parser("analyze", help="Calculate nonmutating diagnostics for canonical CSV.")
    analyze.add_argument("input", type=Path)
    analyze.add_argument("--output", type=Path)
    analyze.add_argument("--acf-lags", type=int, default=10)
    compare = commands.add_parser("compare", help="Compare two canonical OHLCV series at a shared interval.")
    compare.add_argument("reference", type=Path)
    compare.add_argument("synthetic", type=Path)
    compare.add_argument("--timeframe-seconds", type=int, required=True, help="Shared candle interval in whole seconds.")
    compare.add_argument("--tolerances", type=Path, help="JSON object of predeclared absolute tolerances by metric.")
    compare.add_argument("--output", type=Path, help="Write the JSON report here instead of stdout.")
    chart = commands.add_parser("chart", help="Render canonical CSV with the optional chart adapter.")
    chart.add_argument("input", type=Path)
    chart.add_argument("--output", type=Path)
    chart.add_argument("--format", choices=("html", "svg", "png", "jpeg"))
    view = chart.add_mutually_exclusive_group()
    view.add_argument("--view", dest="view", action="store_true")
    view.add_argument("--no-view", dest="view", action="store_false")
    chart.set_defaults(view=None)
    chart.add_argument("--analysis", action="store_true", help="Attach statistics and financial indicator overlays.")
    chart.add_argument("--title", default="PriceGenerator")
    chart.add_argument("--theme", choices=("dark", "light"), default="dark")
    chart.add_argument("--width", type=int, default=1280)
    chart.add_argument("--height", type=int, default=760)
    chart.add_argument("--quality", type=int, default=90)
    chart.add_argument("--line", type=Path, action="append", default=[])
    chart.add_argument("--markers", type=Path)
    chart.add_argument("--summary", action="append", default=[])
    chart.add_argument("--report", type=Path)
    monte_carlo = commands.add_parser("monte-carlo", help="Summarize a reproducible synthetic path ensemble.")
    _GenerationArguments(monte_carlo)
    _EnsembleOutputArguments(monte_carlo)
    monte_carlo.add_argument("--paths", type=int, required=True)
    monte_carlo.add_argument("--manifest", type=Path, help="Save the experiment inputs and result fingerprints for replay.")
    replay_ensemble = commands.add_parser("replay-ensemble", help="Replay and verify a recorded synthetic path ensemble.")
    _EnsembleOutputArguments(replay_ensemble)
    replay_ensemble.add_argument("input", type=Path)
    replay_ensemble.add_argument("--allow-environment-change", action="store_true", help="Still require exact fingerprint equality.")

    for command in (generate, replay, monte_carlo, replay_ensemble):
        command.add_argument("--chunk-size", type=int, default=10_000, help="Candles per working chunk (default: 10000).")

    return parser


def _ScenarioConfiguration(arguments: argparse.Namespace, values: dict[str, Any]):
    """Compile one complete tagged input or a shorthand regular-clock scenario."""

    from pricegenerator.scenarios import CompileScenario, ScenarioSpec
    from pricegenerator.scenarios.spec import _ClockFromDict
    from pricegenerator.scenarios.waves import ParseWaves

    if any(value is not None for value in (arguments.model, arguments.rng_engine, arguments.reference)):
        raise ValueError("scenarios do not accept --model, --rng-engine or --reference")

    if arguments.waves is None:
        spec = ScenarioSpec.FromDict(values)

        if any(value is not None for value in (arguments.start, arguments.timeframe_seconds, arguments.seed, arguments.horizon)):
            raise ValueError("edit the scenario JSON instead of overriding its clock, seed or horizon")

    else:
        clock = {"kind": "regular"}

        for field in ("start", "timeframe_seconds"):
            if getattr(arguments, field) is not None:
                clock[field] = getattr(arguments, field)

        spec = ScenarioSpec(
            ParseWaves(arguments.waves), clock=_ClockFromDict(clock), horizon=arguments.horizon,
            seed=0 if arguments.seed is None else arguments.seed,
        )

    return CompileScenario(spec)


def _GenerateBlocks(arguments: argparse.Namespace, supplied: dict[str, Any]) -> None:
    """Bind the matching training input once before generating a block path."""

    from pricegenerator.scenarios.blocks import ExportBlocks, LoadBlockPlan
    from pricegenerator.scenarios.history import ReadReference

    if arguments.reference is None:
        raise ValueError("session blocks require --reference with the original training CSV")

    if any(getattr(arguments, name) is not None for name in (
        "model", "rng_engine", "waves", "seed", "start", "timeframe_seconds", "horizon",
    )):
        raise ValueError("session blocks do not accept generation overrides")

    training = ReadReference(arguments.reference)
    plan = LoadBlockPlan(supplied, training)
    manifest = ExportBlocks(plan, training, arguments.output, chunk_size=arguments.chunk_size)

    if arguments.manifest is not None:
        _WriteJSON(manifest, arguments.manifest)


def _SeriesConfiguration(arguments, supplied=None):
    """Keep named empirical and scripted inputs separate from regime settings."""

    from pricegenerator.extended_models import BootstrapConfig, ScriptedConfig

    if supplied is None:
        supplied = _ConfigurationValues(arguments)

    if arguments.waves is not None or "kind" in supplied:
        return _ScenarioConfiguration(arguments, supplied)

    if arguments.model not in ("bootstrap_v1", "scripted_v1"):
        return _ReadConfiguration(arguments, supplied)

    if arguments.rng_engine is not None or (arguments.seed is not None and arguments.model == "scripted_v1"):
        raise ValueError("The selected model does not support this RNG override")

    model = BootstrapConfig if arguments.model == "bootstrap_v1" else ScriptedConfig
    values = model().ToDict()

    values.update(supplied)

    for name in ("seed", "start", "timeframe_seconds", "horizon"):
        value = getattr(arguments, name)

        if value is not None:
            values["count" if name == "horizon" else name] = value

    return model.FromDict(values)


def _Execute(arguments: argparse.Namespace) -> None:
    """Perform an already parsed operation using the public feature boundaries."""

    from pricegenerator.io import ReadCSV

    if arguments.command == "fit":
        from pricegenerator.scenarios.fit import FitScenario, SaveFit

        _DistinctPaths([arguments.reference], [arguments.output, arguments.diagnostics])
        options = {name: getattr(arguments, name) for name in ("granularity", "minimum_bars", "block_length")
                   if getattr(arguments, name) is not None}

        if arguments.mode == "blocks" and options.keys() & {"minimum_bars", "granularity"}:
            raise ValueError("blocks do not use --granularity or --minimum-bars")

        result = FitScenario(arguments.reference, mode=arguments.mode, seed=arguments.seed, **options)
        SaveFit(result, arguments.output, diagnostics=arguments.diagnostics)

    elif arguments.command == "generate":
        from pricegenerator.streaming import ExportScenario, _Stream

        _DistinctPaths([arguments.config, arguments.reference], [arguments.output, arguments.manifest])
        supplied = _ConfigurationValues(arguments)

        if supplied.get("kind") == "session_blocks":
            _GenerateBlocks(arguments, supplied)

            return

        config = _SeriesConfiguration(arguments, supplied)
        reference = ReadCSV(arguments.reference) if arguments.reference else None

        if arguments.manifest is not None:
            manifest = ExportScenario(config, arguments.output, chunk_size=arguments.chunk_size, reference=reference)
            _WriteJSON(manifest, arguments.manifest)

        else:
            _Stream(config, arguments.output, arguments.chunk_size, reference, None, record=False)

    elif arguments.command == "replay":
        from pricegenerator.streaming import ReplayToCSV

        _DistinctPaths([arguments.input, arguments.reference], [arguments.output])
        manifest = _ReadJSON(arguments.input)

        if isinstance(manifest, dict) and manifest.get("kind") == "session_blocks_run":
            from pricegenerator.scenarios.blocks import ReplayBlocks
            from pricegenerator.scenarios.history import ReadReference

            if arguments.reference is None:
                raise ValueError("session block replay requires --reference with the original training CSV")

            ReplayBlocks(manifest, ReadReference(arguments.reference), arguments.output, chunk_size=arguments.chunk_size,
                         strict_environment=not arguments.allow_environment_change)

            return

        ReplayToCSV(
            manifest, arguments.output, chunk_size=arguments.chunk_size,
            strict_environment=not arguments.allow_environment_change,
            reference=ReadCSV(arguments.reference) if arguments.reference else None,
        )

    elif arguments.command == "validate":
        from pricegenerator.scenario import Fingerprint

        data = ReadCSV(arguments.input, assume_timezone=arguments.timezone, timeframe_seconds=arguments.timeframe_seconds, allow_gaps=not arguments.no_gaps)
        _WriteJSON({"rows": len(data), "fingerprint": Fingerprint(data), "valid": True}, None)

    elif arguments.command == "analyze":
        from pricegenerator.analysis import Analyze

        _DistinctPaths([arguments.input], [arguments.output])
        _WriteJSON(Analyze(ReadCSV(arguments.input), acf_lags=arguments.acf_lags).ToDict(), arguments.output)

    elif arguments.command == "compare":
        from pricegenerator.evaluation import Compare

        _DistinctPaths([arguments.reference, arguments.synthetic, arguments.tolerances], [arguments.output])
        tolerances = {} if arguments.tolerances is None else _ReadJSON(arguments.tolerances)

        if not isinstance(tolerances, dict):
            raise ValueError("tolerances JSON must be an object")

        interval = arguments.timeframe_seconds
        reference = ReadCSV(arguments.reference, timeframe_seconds=interval, allow_gaps=False)
        synthetic = ReadCSV(arguments.synthetic, timeframe_seconds=interval, allow_gaps=False)

        if len(reference) < 2 or len(synthetic) < 2:
            raise ValueError("each series needs at least two candles to verify its interval")

        try:
            report = Compare(reference, synthetic, tolerances=tolerances)

        except OverflowError as error:
            raise ValueError("comparison values exceed the supported numeric range") from error

        _WriteJSON({"schema_version": 1, "timeframe_seconds": interval, **report.ToDict()}, arguments.output)

    elif arguments.command == "chart":
        import pandas as pd

        from pricegenerator.rendering.api import Chart

        _DistinctPaths([arguments.input, arguments.markers, *arguments.line], [arguments.output, arguments.report])
        options: dict[str, Any] = {
            "title": arguments.title, "theme": arguments.theme, "width": arguments.width, "height": arguments.height,
            "analysis": arguments.analysis,
        }

        if arguments.line:
            options["lines"] = [pd.read_csv(path) for path in arguments.line]

        if arguments.markers is not None:
            options["markers"] = pd.read_csv(arguments.markers, keep_default_na=False, dtype=str)

        if arguments.summary:
            options["summary"] = tuple(arguments.summary)

        if arguments.report is not None:
            options["markdown_report"] = arguments.report

        Chart(ReadCSV(arguments.input), arguments.output, format=arguments.format, view=arguments.view, quality=arguments.quality, **options)

    elif arguments.command == "monte-carlo":
        from pricegenerator.monte_carlo import ChartEnsemble, CreateEnsembleManifest, RunEnsemble

        _DistinctPaths([arguments.config], [arguments.output, arguments.manifest, arguments.chart])
        report = RunEnsemble(_ReadConfiguration(arguments, _ConfigurationValues(arguments)),
                             path_count=arguments.paths, workers=arguments.workers, chunk_size=arguments.chunk_size)

        if arguments.chart is not None:
            ChartEnsemble(report, arguments.chart)

        if arguments.manifest is not None:
            _WriteJSON(CreateEnsembleManifest(report), arguments.manifest)

        _WriteJSON(report.ToDict(), arguments.output)

    elif arguments.command == "replay-ensemble":
        from pricegenerator.monte_carlo import ChartEnsemble, ReplayEnsemble

        _DistinctPaths([arguments.input], [arguments.output, arguments.chart])
        report = ReplayEnsemble(
            _ReadJSON(arguments.input), workers=arguments.workers, chunk_size=arguments.chunk_size,
            strict_environment=not arguments.allow_environment_change,
        )

        if arguments.chart is not None:
            ChartEnsemble(report, arguments.chart)

        _WriteJSON(report.ToDict(), arguments.output)


def Main(argv: list[str] | None = None) -> int:
    """Run a v2 command and report expected input or I/O errors through argparse."""

    parser = _Parser()
    arguments = parser.parse_args(argv)

    try:
        _Execute(arguments)

    except (ValueError, TypeError, OSError, ImportError) as error:
        parser.error(str(error))

    return 0
