"""Enforce acceptance inventory coverage using ordinary pytest collection and reports."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from importlib.util import find_spec
import json
from pathlib import Path
from runpy import run_path
from shlex import join

import pytest


INVENTORY = Path(__file__).with_name("acceptance.json")
REPORTING = run_path(str(INVENTORY.parents[1] / "tools" / "acceptance_reporting.py"))
PROFILE_MODULES = {
    "export": ("resvg_py", "PIL"),
    "terminal": ("textual",),
    "terminal-png": ("resvg_py", "PIL", "textual", "textual_image"),
    "fuzzy": ("fuzzyroutines",),
}
PROFILES = {
    "core": {"base", "core"},
    "export": {"base", "export"},
    "terminal": {"base", "terminal"},
    "terminal-png": {"base", "export", "terminal", "terminal-png"},
    "fuzzy": {"base", "fuzzy"},
    "workbench": {"base", "export", "terminal", "terminal-png", "fuzzy"},
    "source": {"base", "export", "terminal"},
}


@dataclass(frozen=True)
class Case:
    """Bind a reviewed user action and oracle to its exact executable evidence."""

    id: str
    interface: str
    profile: str
    actions: list[str]
    inputs: str
    expected: str
    nodes: list[str]
    positive: bool = True


def LoadCases(path=INVENTORY):
    """Read the reviewed inventory and reject ambiguous or incomplete entries."""

    data = json.loads(path.read_text(encoding="utf-8"))
    cases = tuple(Case(**record) for record in data["cases"])
    counts = Counter(case.id for case in cases)
    counts.update(data["deferred"].keys())
    duplicates = sorted(name for name, count in counts.items() if count > 1)

    if duplicates:
        raise pytest.UsageError(f"Duplicate acceptance case IDs: {', '.join(duplicates)}")

    for case in cases:
        if case.profile not in {"base", "core", *PROFILE_MODULES} or case.interface not in {"cli", "python", "workbench", "contract"}:
            raise pytest.UsageError(f"Unknown acceptance profile or interface for {case.id}")

        if not all((case.id, case.actions, case.inputs, case.expected, case.nodes)):
            raise pytest.UsageError(f"Incomplete acceptance inventory case: {case.id}")

        if len(set(case.nodes)) != len(case.nodes):
            raise pytest.UsageError(f"Duplicate pytest node IDs in acceptance case: {case.id}")

    return cases


class AcceptanceRun:
    """Require the selected acceptance nodes to collect and complete successfully."""

    def __init__(self, config, cases):
        """Resolve the required cases for this invocation."""

        self.only = config.getoption("acceptance")
        self.collect_only = config.getoption("collectonly")
        profile = config.getoption("acceptance_profile")
        interface = config.getoption("acceptance_interface")
        requested = set(config.getoption("acceptance_case"))
        self.profile = profile or "source"
        self.artifact = config.getoption("acceptance_artifact")
        self.output = config.getoption("acceptance_report")
        self.root = config.rootpath
        self.all_cases = cases
        self.rows = []
        roots = {config.rootpath, INVENTORY.parent}
        collection_roots = {Path(config.invocation_params.dir, arg).resolve() for arg in config.args}
        self.complete = self.only or bool(requested or interface) or (
            not (config.getoption("keyword") or config.getoption("markexpr")) and bool(roots & collection_roots)
        )
        available = {
            group for group, modules in PROFILE_MODULES.items()
            if all(find_spec(module) is not None for module in modules)
        }

        if profile == "source":
            groups = PROFILES[profile] | available

        elif profile is not None:
            groups = PROFILES[profile]

        elif self.complete:
            groups = PROFILES["source"] | available

        else:
            groups = {"base"} | available

        self.cases = tuple(case for case in cases if case.profile in groups and (interface is None or case.interface == interface)
                           and (not requested or case.id in requested))

        if requested - {case.id for case in self.cases}:
            unexpected = ", ".join(sorted(requested - {case.id for case in self.cases}))
            raise pytest.UsageError(f"Unknown acceptance case or incompatible profile: {unexpected}")

        self.nodes = {node for case in self.cases for node in case.nodes}
        self.files = {config.rootpath / node.split("::", 1)[0] for node in self.nodes}
        self.collected = set()
        self.reports = defaultdict(dict)
        self.problems = []

    def pytest_ignore_collect(self, collection_path):
        """Keep focused acceptance independent of unrelated developer test files."""

        if (self.only and collection_path.suffix == ".py" and collection_path.is_relative_to(INVENTORY.parent)
                and collection_path not in self.files):
            return True

        return None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        """Select acceptance evidence only when explicitly requested."""

        if self.only:
            deselected = [item for item in items if item.nodeid not in self.nodes]
            items[:] = [item for item in items if item.nodeid in self.nodes]
            config.hook.pytest_deselected(items=deselected)

    def pytest_collection_finish(self, session):
        """Record actual pytest collection after all deselection hooks."""

        self.collected = {item.nodeid for item in session.items}

    def pytest_runtest_logreport(self, report):
        """Record pytest's real setup, call and teardown outcomes."""

        if report.nodeid in self.nodes:
            self.reports[report.nodeid][report.when] = report

    def pytest_sessionfinish(self, session, exitstatus):
        """Fail on collection or execution gaps without replacing existing failures."""

        for case in self.cases:
            required = set(case.nodes)

            if not self.complete:
                required &= self.collected

            for node in sorted(required):
                problem = self.NodeProblem(node)

                if problem:
                    self.problems.append(f"{case.id}: {problem}: {node}")

        if self.problems and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

        if self.complete or self.output:
            self.rows = self.ResultRows()

        if self.output:
            kind = "installed" if self.artifact else "source"
            metadata = REPORTING["Metadata"](self.root, kind, self.profile, self.artifact)
            REPORTING["SaveReport"](self.output, metadata, self.rows, session.exitstatus)

    def NodeProblem(self, node):
        """Require one completed, passing test in every pytest phase."""

        if node not in self.collected:
            return "required case not collected"

        if self.collect_only:
            return None

        for phase in ("setup", "call", "teardown"):
            report = self.reports[node].get(phase)

            if report is None:
                return f"required case did not execute ({phase} report missing)"

            if report.skipped or hasattr(report, "wasxfail"):
                return f"unexpected skip or xfail ({phase}): {report.longrepr}"

            if report.failed:
                return f"failed ({phase})"

        return None

    def ResultRows(self):
        """Convert observed node phases into a checklist without marking partial runs as passed."""

        kind = "installed" if self.artifact else "source"
        rows = []

        for case in self.all_cases:
            scope = {node for node in case.nodes if node in self.collected}
            nodes = set(case.nodes) if self.complete else scope
            case_profile = self.profile if case in self.cases else ("source" if case.profile == "base" else case.profile)
            command = join(("python", "-m", "pytest", "-q", "--acceptance", f"--acceptance-profile={case_profile}",
                            f"--acceptance-case={case.id}"))
            seconds = sum(report.duration for node in scope for report in self.reports[node].values())
            status, reason = "SKIP", "Outside the selected installation profile or case scope"

            if case in self.cases:
                gaps = [problem for node in sorted(nodes) if (problem := self.NodeProblem(node)) is not None]

                if gaps:
                    status, reason = "FAIL", "; ".join(gaps)

                elif self.collect_only:
                    reason = "Collection only; no test phases executed"

                elif scope == set(case.nodes):
                    status, reason = "PASS", ""

                else:
                    reason = "Selected test paths did not run every required node"

            rows.append(REPORTING["Row"](case.id, case.interface, self.profile, kind, status, seconds, reason, command))

        if kind == "source" and self.profile == "source":
            deferred = json.loads(INVENTORY.read_text(encoding="utf-8"))["deferred"]

            for case_id, reason in deferred.items():
                rows.append(REPORTING["Row"](case_id, case_id.split(".", 1)[0], "manual", "manual", "SKIP", 0, reason, ""))

        return rows

    def pytest_terminal_summary(self, terminalreporter):
        """Report gaps through the existing pytest terminal summary."""

        if self.rows:
            terminalreporter.section("Functional acceptance")

            for line in REPORTING["TerminalLines"](self.rows):
                terminalreporter.write_line(line)

        if self.problems:
            terminalreporter.section("Acceptance inventory gaps")

            for problem in self.problems:
                terminalreporter.write_line(problem)


def pytest_addoption(parser):
    """Expose the same inventory for a focused run and an explicit install profile."""

    group = parser.getgroup("acceptance")
    group.addoption("--acceptance", action="store_true", help="Run the acceptance inventory's pytest cases.")
    group.addoption("--acceptance-profile", choices=tuple(PROFILES), help="Declare the installation under test.")
    group.addoption("--acceptance-interface", choices=("cli", "python", "workbench", "contract"),
                    help="Require the matching acceptance cases without deselecting other tests.")
    group.addoption("--acceptance-case", action="append", default=[], help="Require one named acceptance case.")
    group.addoption("--acceptance-report", type=Path, help="Write offline acceptance JSON and HTML with this path prefix.")
    group.addoption("--acceptance-artifact", type=Path, help="Identify the exact installed distribution under test.")


def pytest_configure(config):
    """Install the acceptance guard before ordinary test collection."""

    config.pluginmanager.register(AcceptanceRun(config, LoadCases()), "acceptance-inventory")


@pytest.fixture
def acceptance_inventory():
    """Read the full inventory for parser and public-interface checks."""

    return LoadCases()
