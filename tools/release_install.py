"""Check wheel and sdist in separate clean environments outside the checkout."""

import argparse
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from runpy import run_path
from shlex import join
from time import perf_counter

SOURCE_ROOT = Path(__file__).resolve().parents[1]
REPORTING = run_path(str(SOURCE_ROOT / "tools" / "acceptance_reporting.py"))
DEFAULT_MODES = ("core", "export")
EXTRAS = {"export": "export", "fuzzy": "fuzzy", "workbench": "terminal-png,fuzzy"}
ACCEPTANCE = {"core": ("contract.installed-core", "cli.ensemble"), "export": ("contract.installed-export",),
              "fuzzy": ("contract.installed-fuzzy",), "workbench": ("workbench.installed-smoke",)}


def Run(arguments, directory):
    """Execute an auditable command without inherited import overrides."""

    environment = {name: value for name, value in os.environ.items() if name not in ("PYTHONPATH", "PYTHONHOME")}
    print("+", " ".join(map(str, arguments)), flush=True)
    subprocess.run(list(map(str, arguments)), cwd=directory, env=environment, check=True)


def RunObserved(arguments, directory, observe):
    """Forward installed logs and observe explicit success markers in sequence."""

    environment = {name: value for name, value in os.environ.items() if name not in ("PYTHONPATH", "PYTHONHOME")}
    environment["PYTHONIOENCODING"] = "utf-8"
    command = list(map(str, arguments))
    print("+", " ".join(command), flush=True)

    with subprocess.Popen(command, cwd=directory, env=environment, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            observe(line)

    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


class InstalledAcceptance:
    """Associate existing install checks with their observed completion and timing."""

    def __init__(self, artifact, modes, command):
        """Keep the intended checks so failed and unexecuted cases remain visible."""

        self.artifact = artifact
        self.command = command
        self.profiles = {case_id: profile for profile in modes for case_id in ACCEPTANCE[profile]}
        self.rows = {}
        self.started = False
        self.completed = False

    def _Record(self, case_id, status, seconds, reason=""):
        """Keep only the reviewed identifier and a concise result."""

        self.rows[case_id] = REPORTING["Row"](case_id, case_id.split(".", 1)[0], self.profiles[case_id], "installed",
                                               status, seconds, reason, self.command)

    def Check(self, case_id, action):
        """Record an existing successful command or propagate its original failure."""

        started = perf_counter()

        try:
            action()

        except BaseException as error:
            self._Record(case_id, "FAIL", perf_counter() - started, f"Installed check raised {type(error).__name__}")
            raise

        self._Record(case_id, "PASS", perf_counter() - started)

    def Observe(self, case_ids, arguments, directory):
        """Check every planned marker against real execution in an existing child."""

        started = perf_counter()
        seen = []

        def ObserveLine(line):
            nonlocal started
            case_id, marker, tail = line.rstrip().partition(": PASS")

            if not marker or tail or case_id not in case_ids:
                return

            now = perf_counter()

            if case_id in seen:
                self._Record(case_id, "FAIL", now - started, "Installed case reported success twice")

            else:
                seen.append(case_id)
                self._Record(case_id, "PASS", now - started)

            started = now

        try:
            RunObserved(arguments, directory, ObserveLine)

        except BaseException as error:
            missing = next((case_id for case_id in case_ids if case_id not in seen), None)

            if missing is not None:
                self._Record(missing, "FAIL", perf_counter() - started, f"Installed command raised {type(error).__name__}")

            raise

        for case_id in case_ids:
            if case_id not in seen:
                self._Record(case_id, "FAIL", 0, "Required installed case did not report completion")

        missing = [case_id for case_id in case_ids if self.rows[case_id]["status"] == "FAIL"]

        if missing:
            raise ValueError(f"Incomplete installed acceptance: {', '.join(missing)}")

    def Finish(self, mode, reports, error):
        """Summarize failures and blocked cases even when installation aborts early."""

        if self.completed:
            error = None

        if error is not None and self.started and not any(row["status"] == "FAIL" for row in self.rows.values()):
            case_id = "contract.installed-environment"
            self.profiles[case_id] = mode
            self._Record(case_id, "FAIL", 0, f"Installation or verification raised {type(error).__name__}")

        for case_id in self.profiles:
            if case_id not in self.rows:
                if error is None:
                    self._Record(case_id, "FAIL", 0, "Required installed action did not run")

                else:
                    self._Record(case_id, "SKIP", 0, "Blocked by an earlier installation or verification failure")

        rows = list(self.rows.values())
        failed = any(row["status"] == "FAIL" for row in rows)

        for line in REPORTING["TerminalLines"](rows):
            print(line, flush=True)

        if reports:
            artifact_kind = "wheel" if self.artifact.suffix == ".whl" else "sdist"
            prefix = reports / f"acceptance-{artifact_kind}-{mode.replace('/', '-')}"
            metadata = REPORTING["Metadata"](SOURCE_ROOT, "installed", mode, self.artifact)
            REPORTING["SaveReport"](prefix, metadata, rows, int(failed or error is not None))

        return failed


def VerifyEnsemble(python: Path, directory: Path) -> None:
    """Exercise the installed console launcher and process-worker replay."""

    executable = python.with_name("pricegenerator.exe" if os.name == "nt" else "pricegenerator")
    report = directory / "ensemble.json"
    manifest = directory / "ensemble-manifest.json"
    replayed = directory / "ensemble-replayed.json"
    Run([
        executable, "monte-carlo", "--seed", "0", "--horizon", "4", "--paths", "4", "--workers", "2",
        "--output", report, "--manifest", manifest,
    ], directory)
    Run([executable, "replay-ensemble", manifest, "--workers", "1", "--output", replayed], directory)

    if report.read_bytes() != replayed.read_bytes():
        raise ValueError("Installed Monte Carlo reports differ between parallel generation and serial replay")

    print("Verified byte-identical installed Monte Carlo reports with two and one worker", flush=True)


def Verify(artifact, modes=DEFAULT_MODES, evidence=None):
    """Install the requested artifact modes and run the public APIs."""

    with tempfile.TemporaryDirectory(prefix="pricegenerator-artifact-") as temporary:
        directory = Path(temporary)
        environment = directory / "environment"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        constraints = SOURCE_ROOT / "requirements/modern.txt"
        smoke = SOURCE_ROOT / "tests/test_packaging.py"

        for mode in modes:
            requirement = artifact if mode == "core" else f"{artifact}[{EXTRAS[mode]}]"
            Run([python, "-m", "pip", "install", "-c", constraints, requirement], directory)
            command = [python, "-I", smoke, mode]

            if evidence is None:
                Run(command, directory)

            else:
                evidence.Check(ACCEPTANCE[mode][0], lambda: Run(command, directory))

            if mode == "core":
                if evidence is None:
                    VerifyEnsemble(python, directory)

                else:
                    evidence.Check("cli.ensemble", lambda: VerifyEnsemble(python, directory))

        Run([python, "-m", "pip", "check"], directory)
        Run([python, "-m", "pip", "freeze"], directory)


def Main():
    """Verify both distribution formats under the selected interpreter."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--reports", type=Path, help="Write installed acceptance JSON and HTML to this directory.")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--fuzzy", dest="modes", action="store_const", const=("fuzzy",),
                         help="Verify the scalar fuzzy extra on Python 3.13–3.15.")
    options.add_argument("--workbench", dest="modes", action="store_const", const=("workbench",),
                         help="Verify terminal-png and fuzzy together through the installed workbench.")
    parser.set_defaults(modes=DEFAULT_MODES)
    arguments = parser.parse_args()
    artifacts = sorted(arguments.directory.resolve().glob("*.whl")) + sorted(arguments.directory.resolve().glob("*.tar.gz"))

    if len(artifacts) != 2:
        parser.error("Expected exactly one wheel and one sdist")

    mode = "/".join(arguments.modes)
    command = join(("python", "tools/release_install.py", str(arguments.directory),
                    *(f"--{item}" for item in arguments.modes if arguments.modes != DEFAULT_MODES)))
    candidates = [InstalledAcceptance(artifact, arguments.modes, command) for artifact in artifacts]
    error = None

    try:
        for candidate in candidates:
            candidate.started = True
            Verify(candidate.artifact, arguments.modes, candidate)
            candidate.completed = True

    except BaseException as caught:
        error = caught
        raise

    finally:
        failures = [candidate.Finish(mode, arguments.reports, error) for candidate in candidates]

        if any(failures) and error is None:
            raise ValueError("Required installed acceptance evidence is missing or failed")

    print(f"Verified {mode} wheel and sdist with Python {sys.version.split()[0]}")


if __name__ == "__main__":
    Main()
