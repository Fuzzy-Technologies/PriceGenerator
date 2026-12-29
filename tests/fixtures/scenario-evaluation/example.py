"""Run a synthetic five-year UTC daily protocol with no external observations.

Run this example with the installed package or its editable development install.
It demonstrates the declared windows and value flow. Metric evaluation and
market realism claims are outside the example.
"""

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from pricegenerator.scenarios.evaluation_protocol import CheckHoldout, FiveYearDailyProtocol, FreezeTraining
from pricegenerator.scenarios.history import ReadReference


def _WriteDaily(path, window, initial):
    """Write deterministic daily candles covering every declared UTC date."""

    start, stop = date.fromisoformat(window.start), date.fromisoformat(window.stop)
    rows = ["datetime,open,high,low,close,volume"]

    for offset in range((stop - start).days):
        when = start + timedelta(days=offset)
        opening = initial + offset % 17
        rows.append(f"{when}T00:00:00Z,{opening},{opening + 2},{opening - 1},{opening + 1},{10 + offset % 23}")

    path.write_bytes(("\n".join(rows) + "\n").encode("ascii"))

    return path


def Main() -> None:
    """Freeze training before constructing or accessing the synthetic holdout."""

    protocol = FiveYearDailyProtocol()

    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        training = ReadReference(_WriteDaily(root / "training.csv", protocol.training, 100))
        frozen = FreezeTraining(protocol, training)
        holdout = ReadReference(_WriteDaily(root / "holdout.csv", protocol.holdout, 200))
        observations = CheckHoldout(protocol, frozen, holdout)
        print(json.dumps({
            "protocol_sha256": frozen.protocol_fingerprint,
            "training_source_sha256": frozen.training_source_sha256,
            "training_rows": frozen.training_rows,
            "evaluation_rows": len(observations),
            "independent_initial_price": frozen.initial_price,
            "holdout_first_open": float(observations["open"].iloc[0]),
        }, indent=2))


if __name__ == "__main__":
    Main()
