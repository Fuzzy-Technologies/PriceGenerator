"""Generate replay fixtures with the unmodified PriceGenerator 2.2.1 wheel.

Install the wheel into a separate directory with the environment's dependencies:
`uv pip install --no-deps --target /tmp/pg221 pricegenerator==2.2.1`.
From outside the checkout, run
`PYTHONPATH=/tmp/pg221 python /path/to/generate.py /tmp/pg221 /path/to/fixtures`.
The fixture directory must contain the supplied reference.csv. The manifests
record the actual environment; only the original runtime reproduces its identity.
"""

from importlib.metadata import version
import json
import math
from pathlib import Path
import sys

import pricegenerator
from pricegenerator import ReadCSV, WriteCSV
from pricegenerator.extended_models import (
    Bootstrap, BootstrapConfig, CreateBootstrapManifest, CreateScriptedManifest,
    ReplayBootstrap, ReplayScripted, Scripted, ScriptedConfig, ScriptStep,
)
from pricegenerator.scenario import Fingerprint


def WriteManifest(destination, manifest):
    """Preserve the complete release output without normalizing its environment."""

    destination.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def Main():
    """Write the two model manifests and their matching canonical candles."""

    wheel_path = Path(sys.argv[1]).resolve()

    if pricegenerator.__version__ != "2.2.1" or version("pricegenerator") != "2.2.1" or not Path(pricegenerator.__file__).resolve().is_relative_to(wheel_path):
        raise RuntimeError(f"Expected the installed 2.2.1 wheel under {wheel_path}, loaded {pricegenerator.__file__}")

    destination = Path(sys.argv[2])
    reference = ReadCSV(destination / "reference.csv")
    start = "2024-01-02T03:04:05.123456789+05:30"
    log_two = math.log(2)
    bootstrap = BootstrapConfig(seed=12, count=17, block_length=3, initial_price=1.0, start=start, timeframe_seconds=7)
    scripted = ScriptedConfig(
        count=11, initial_price=32.0, start=start, timeframe_seconds=7, wick_fraction=.125, volume=10.5, steps=(
            ScriptStep(0, log_jump=-log_two),
            ScriptStep(3, drift=log_two, volume=0),
            ScriptStep(6, log_jump=-log_two, drift=0, volume=13.25),
        ),
    )
    bootstrap_data = Bootstrap(reference, bootstrap)
    scripted_data = Scripted(scripted)
    bootstrap_manifest = CreateBootstrapManifest(reference, bootstrap, bootstrap_data)
    scripted_manifest = CreateScriptedManifest(scripted, scripted_data)
    assert Fingerprint(ReplayBootstrap(bootstrap_manifest, reference)) == bootstrap_manifest["output_fingerprint"], "2.2.1 bootstrap replay changed"
    assert Fingerprint(ReplayScripted(scripted_manifest)) == scripted_manifest["output_fingerprint"], "2.2.1 scripted replay changed"

    for model, manifest, data in (
        ("bootstrap_v1", bootstrap_manifest, bootstrap_data),
        ("scripted_v1", scripted_manifest, scripted_data),
    ):
        WriteManifest(destination / f"{model}.json", manifest)
        WriteCSV(data, destination / f"{model}.csv")


if __name__ == "__main__":
    Main()
