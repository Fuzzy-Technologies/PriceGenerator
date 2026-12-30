"""Check wheel and sdist in separate clean environments outside the checkout."""

import argparse
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODES = ("core", "export")
EXTRAS = {"export": "export", "fuzzy": "fuzzy", "workbench": "terminal-png,fuzzy"}


def Run(arguments, directory):
    """Execute an auditable command without inherited import overrides."""

    environment = {name: value for name, value in os.environ.items() if name not in ("PYTHONPATH", "PYTHONHOME")}
    print("+", " ".join(map(str, arguments)), flush=True)
    subprocess.run(list(map(str, arguments)), cwd=directory, env=environment, check=True)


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


def VerifyScenarios(python: Path, directory: Path, artifact: Path, constraints: Path) -> None:
    """Use the declared terminal extra and exercise all installed scenario interfaces."""

    artifact = Path(artifact)
    version = artifact.name.removesuffix(".tar.gz").split("-")[1]
    smoke = SOURCE_ROOT / "tests/installed_scenarios.py"
    Run([python, "-m", "pip", "install", "-c", constraints, f"{artifact}[terminal]"], directory)
    Run([python, "-I", smoke, "--expected-version", version], directory)


def Verify(artifact, modes=DEFAULT_MODES):
    """Install the requested artifact modes and run the public APIs."""

    with tempfile.TemporaryDirectory(prefix="pricegenerator-artifact-") as temporary:
        directory = Path(temporary)
        environment = directory / "environment"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        constraints = SOURCE_ROOT / "requirements/modern.txt"
        smoke = SOURCE_ROOT / "tests/test_packaging.py"

        for mode in modes:
            if mode == "scenarios":
                VerifyScenarios(python, directory, artifact, constraints)

                continue

            requirement = artifact if mode == "core" else f"{artifact}[{EXTRAS[mode]}]"
            Run([python, "-m", "pip", "install", "-c", constraints, requirement], directory)
            Run([python, "-I", smoke, mode], directory)

            if mode == "core":
                VerifyEnsemble(python, directory)

        if "core" in modes and "export" in modes and "scenarios" not in modes:
            VerifyScenarios(python, directory, artifact, constraints)

        Run([python, "-m", "pip", "check"], directory)
        Run([python, "-m", "pip", "freeze"], directory)


def Main():
    """Verify both distribution formats under the selected interpreter."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--fuzzy", dest="modes", action="store_const", const=("fuzzy",),
                         help="Verify the scalar fuzzy extra on Python 3.13–3.15.")
    options.add_argument("--workbench", dest="modes", action="store_const", const=("workbench",),
                         help="Verify terminal-png and fuzzy together through the installed workbench.")
    options.add_argument("--scenarios", dest="modes", action="store_const", const=("scenarios",),
                         help="Run only the installed wave scenario and history-fit checks.")
    parser.set_defaults(modes=DEFAULT_MODES)
    arguments = parser.parse_args()
    artifacts = sorted(arguments.directory.resolve().glob("*.whl")) + sorted(arguments.directory.resolve().glob("*.tar.gz"))

    if len(artifacts) != 2:
        parser.error("Expected exactly one wheel and one sdist")

    for artifact in artifacts:
        Verify(artifact, arguments.modes)

    print(f"Verified {'/'.join(arguments.modes)} wheel and sdist with Python {sys.version.split()[0]}")


if __name__ == "__main__":
    Main()
