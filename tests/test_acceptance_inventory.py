"""Compare the reviewed inventory with live interfaces and prove drift is detected."""

import argparse
import os
from dataclasses import dataclass, replace
from pathlib import Path
import subprocess
import sys

import pytest

import pricegenerator
from pricegenerator.cli import _Parser


@dataclass(frozen=True)
class Argument:
    """Describe observable parser behavior, grouping alternate spellings."""

    names: str
    dest: str
    kind: str
    converter: str | None
    required: bool
    default: object
    choices: tuple[str, ...]
    nargs: int | str | None


def Arg(names, converter=None, *, dest=None, kind="Store", required=False, default=None, choices=(), nargs=None):
    """Specify a reviewed argument with argparse's ordinary destination convention."""

    name = names.split()[-1].lstrip("-").replace("-", "_")

    return Argument(names, dest or name, kind, converter, required, default, choices, nargs)


COMMANDS = {
    "": (),
    "generate": (),
    "replay": (),
    "validate": (),
    "analyze": (),
    "compare": (),
    "chart": (),
    "monte-carlo": (),
    "replay-ensemble": (),
}
GENERATION = ("generate", "monte-carlo")
ENSEMBLE = ("monte-carlo", "replay-ensemble")
REPLAY = ("replay", "replay-ensemble")
REQUIRED_OUTPUT = ("generate", "replay")
ARGUMENT_GROUPS = (
    (tuple(COMMANDS), (Arg("-h --help", None, kind="Help", default=argparse.SUPPRESS, nargs=0),)),
    (GENERATION, (
        Arg("--config", "Path"), Arg("--seed", "int"), Arg("--rng-engine", choices=("python", "pcg64")),
        Arg("--horizon", "int"), Arg("--start"),
    )),
    ((*GENERATION, *REPLAY), (Arg("--chunk-size", "int", default=10_000),)),
    (GENERATION, (Arg("--manifest", "Path"),)),
    (ENSEMBLE, (Arg("--workers", "int", default=1), Arg("--chart", "Path"))),
    (REPLAY, (Arg("--allow-environment-change", None, kind="StoreTrue", default=False, nargs=0),)),
    (REQUIRED_OUTPUT, (Arg("--output", "Path", required=True), Arg("--reference", "Path"))),
    (("analyze", "compare", "chart", *ENSEMBLE), (Arg("--output", "Path"),)),
    (("replay", "validate", "analyze", "chart", "replay-ensemble"), (Arg("input", "Path", required=True),)),
    ((*GENERATION, "validate"), (Arg("--timeframe-seconds", "int"),)),
    (("generate",), (Arg("--model", choices=("regime_v2", "regime_v3", "scripted_v1", "bootstrap_v1")),)),
    (("validate",), (Arg("--timezone"), Arg("--no-gaps", None, kind="StoreTrue", default=False, nargs=0))),
    (("analyze",), (Arg("--acf-lags", "int", default=10),)),
    (("compare",), (
        Arg("reference", "Path", required=True), Arg("synthetic", "Path", required=True),
        Arg("--timeframe-seconds", "int", required=True), Arg("--tolerances", "Path"),
    )),
    (("chart",), (
        Arg("--format", choices=("html", "svg", "png", "jpeg")),
        Arg("--view", None, kind="StoreTrue", nargs=0),
        Arg("--no-view", None, dest="view", kind="StoreFalse", nargs=0),
        Arg("--analysis", None, kind="StoreTrue", default=False, nargs=0),
        Arg("--title", default="PriceGenerator"), Arg("--theme", default="dark", choices=("dark", "light")),
        Arg("--width", "int", default=1280), Arg("--height", "int", default=760),
        Arg("--quality", "int", default=90), Arg("--line", "Path", kind="Append", default=()),
        Arg("--markers", "Path"), Arg("--summary", kind="Append", default=()), Arg("--report", "Path"),
    )),
    (("monte-carlo",), (Arg("--paths", "int", required=True),)),
)


def CheckCLI(parser, cases):
    """Verify routes, aliases and parsed option semantics without running a command."""

    expected = {name: {} for name in COMMANDS}

    for commands, arguments in ARGUMENT_GROUPS:
        for command in commands:
            for argument in arguments:
                assert argument.names not in expected[command], f"CLI argument classified twice: {command} {argument.names}"
                expected[command][argument.names] = argument

    actual, options = {}, {}

    def Read(route, current, aliases=()):
        """Read a parser tree, preserving aliases grouped by the parser they share."""

        actual[route] = aliases
        options[route] = {}

        for action in current._actions:
            if isinstance(action, argparse._SubParsersAction):
                assert action.required and action.dest == "command", f"CLI dispatch changed at {route or 'root'}"
                subparsers = {}

                for name, child in action.choices.items():
                    subparsers.setdefault(child, []).append(name)

                for child, (name, *alternate) in subparsers.items():
                    child_route = f"{route} {name}".strip()
                    Read(child_route, child, tuple(alternate))

            else:
                names = " ".join(action.option_strings) or action.dest
                default = tuple(action.default) if isinstance(action.default, list) else action.default
                converter = action.type.__name__ if action.type else None
                kind = type(action).__name__.removeprefix("_").removesuffix("Action")
                options[route][names] = Argument(
                    names, action.dest, kind, converter, action.required, default,
                    tuple(action.choices or ()), action.nargs,
                )

    Read("", parser)
    changed_routes = sorted(route for route in actual.keys() | COMMANDS.keys() if actual.get(route) != COMMANDS.get(route))
    assert not changed_routes, f"CLI command paths or aliases changed: {', '.join(changed_routes)}"

    for route, arguments in options.items():
        reviewed = expected[route]
        positionals = tuple(name for name in arguments if not name.startswith("-"))
        assert positionals == tuple(name for name in reviewed if not name.startswith("-")), f"CLI positional order changed at {route}"
        changed = sorted(name for name in arguments.keys() | reviewed.keys() if arguments.get(name) != reviewed.get(name))
        assert not changed, f"CLI argument contract changed at {route or 'root'}: {', '.join(changed)}"

    covered = {action for case in cases if case.interface == "cli" and case.positive for action in case.actions}
    assert covered == actual.keys() - {""}, f"CLI command paths lack positive acceptance or have stale coverage: {covered ^ (actual.keys() - {''})}"


def CheckPython(cases):
    """Require the root API and documented scripted/bootstrap workflows in the inventory."""

    extended = {
        "BootstrapConfig", "Bootstrap", "CreateBootstrapManifest", "ReplayBootstrap",
        "ScriptedConfig", "ScriptStep", "Scripted", "CreateScriptedManifest", "ReplayScripted",
    }
    mapped = {action for case in cases if case.interface == "python" for action in case.actions}
    public = (set(pricegenerator.__all__) - {"__version__"}) | {f"extended_models.{name}" for name in extended}

    assert public <= mapped, f"Public Python capabilities lack acceptance cases: {sorted(public - mapped)}"


def test_LiveCLIAndPythonInterfacesMatchInventory(acceptance_inventory):
    """Require a functional case for each CLI command and reviewed Python capability."""

    CheckCLI(_Parser(), acceptance_inventory)
    CheckPython(acceptance_inventory)


def test_PythonInventoryRejectsMissingExtendedModelCapability(acceptance_inventory):
    """Prove that a module-qualified replay capability cannot silently lose its case."""

    action = "extended_models.ReplayScripted"
    modified = tuple(
        replace(case, actions=[name for name in case.actions if name != action])
        for case in acceptance_inventory
    )

    with pytest.raises(AssertionError, match=r"extended_models\.ReplayScripted"):
        CheckPython(modified)


def test_WorkbenchBindingsMatchInventory(acceptance_inventory):
    """Require a case for each keyboard action defined by the Workbench."""

    pytest.importorskip("textual")

    from pricegenerator.workbench.app import Workbench

    mapped = {
        action for case in acceptance_inventory if case.interface == "workbench"
        for action in case.actions if ":" in action
    }
    bindings = {f"{binding.key}:{binding.action}" for binding in Workbench.BINDINGS}
    assert bindings == mapped, f"Workbench keyboard action coverage changed: {bindings ^ mapped}"


@pytest.mark.parametrize("change", ["new command", "alias", "new option", "option semantics"])
def test_CLIInventoryRejectsSyntheticParserDrift(change, acceptance_inventory):
    """Mutate the actual parser and prove each class of drift fails inventory coverage."""

    parser = _Parser()
    commands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    generate = commands.choices["generate"]

    if change == "new command":
        commands.add_parser("uncovered")
        message = "command paths or aliases"

    elif change == "alias":
        commands.choices["gen"] = generate
        message = "command paths or aliases"

    elif change == "new option":
        generate.add_argument("--chunk-bytes", type=int)
        message = "argument contract changed at generate: --chunk-bytes"

    else:
        generate.set_defaults(chunk_size=123)
        message = "argument contract changed at generate: --chunk-size"

    with pytest.raises(AssertionError, match=message):
        CheckCLI(parser, acceptance_inventory)


@pytest.mark.parametrize(("selection", "diagnostic"), [
    (("--collect-only", "--deselect=tests/test_acceptance_cli.py::test_AnalysisAndOfflineChartFromCSV"),
     "required case not collected"),
    (("--setup-only", "-k", "AnalysisAndOfflineChartFromCSV"), "required case did not execute (call report missing)"),
])
def test_PytestReportsRejectListedCaseWithoutExecution(selection, diagnostic):
    """Prove collection and actual call completion are independently required."""

    root = Path(__file__).resolve().parents[1]
    environment = {name: value for name, value in os.environ.items() if not name.startswith("COV_CORE_")}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--acceptance", "--acceptance-profile=core", *selection],
        cwd=root, env=environment, capture_output=True, encoding="utf-8", timeout=45, check=False,
    )

    assert result.returncode == 1, f"Missing acceptance did not fail pytest: {result.stdout}\n{result.stderr}"
    assert f"cli.analyze-chart: {diagnostic}" in result.stdout, result.stdout
