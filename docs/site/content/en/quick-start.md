---
layout: default
lang: en
route: quick-start
title: "Reproduce a synthetic OHLCV scenario"
permalink: /en/quick-start/
redirect_from:
  - /docs/site/content/en/quick-start.html
---
# Reproduce a synthetic OHLCV scenario

[Install](#install) · [Scientific guide](https://fuzzy-technologies.com/PriceGenerator/en/scenario-guide/) · [PriceGenerator 2.3.308](release-2-3.md)

Generate a seeded series, replay it from a manifest, and render it without
opening a browser. Use this fixture for software tests and controlled
experiments. Its timestamps are synthetic, and its prices reflect the
configured model assumptions.

PriceGenerator 2.3.308 requires CPython 3.13, 3.14 or 3.15. On Python 3.10–3.12, use the last compatible release, [`pricegenerator==2.2.1`](https://pypi.org/project/pricegenerator/2.2.1/). [2.2.1 archive](https://fuzzy-technologies.com/PriceGenerator/en/release-2-2/)
{: #install-pricegenerator-221 }

## Try 2.3 in the terminal

Install the package in a fresh virtual environment with CPython 3.13–3.15.

```sh
python -m pip install "pricegenerator[terminal-png,fuzzy]==2.3.308"
python -m pricegenerator.workbench --preview png
```

**Tab** to **RNG engine**, choose `pcg64` with **Enter** and the arrow keys, then press **F2**. **F3** saves CSV and a replay manifest. **F4** writes the offline chart. **F1** shows shortcuts and **Ctrl+Q** exits.

**F5** saves your settings in `scenario.preset.json`. Change the seed, then press **F6** and **F2** to restore the preset and redraw the chart. You can also pass the preset to `generate --config`.

[Demo](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.mp4) · [Terminal walkthrough](preview-2-3.md) · [Explore 160 candles offline](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/pricegenerator-2.3-demo.html) · [Explore 32 Monte Carlo paths](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/monte-carlo-32.html)

### Choose PCG64

Python is the default for `regime_v2` and `regime_v3`. For PCG64 pass `--rng-engine pcg64` to `generate` or `monte-carlo`. Save `{"rng_engine":"pcg64"}` as `fast.json` and use `--config fast.json` in either command or the workbench. Explicit CLI flags override JSON. In Python set `GenerationConfig(rng_engine="pcg64")`. The same seed gives a different stream when you switch engines. Keep the manifest for replay.

```sh
python -m pricegenerator generate --seed 42 --horizon 160 --start 2026-01-01T00:00:00Z --timeframe-seconds 60 --rng-engine pcg64 --output run.csv --manifest run.json
python -m pricegenerator replay run.json --chunk-size 37 --output repeat.csv
python -m pricegenerator chart run.csv --output run.html --no-view
```

Open `run.html` and switch from Market Stress to Bulls/Bears. For generation in memory, use the Python API.

```python
from pricegenerator import Generate, GenerationConfig

config = GenerationConfig(seed=42, horizon=1_000_000, timeframe_seconds=60, rng_engine="pcg64")
candles = Generate(config)
assert len(candles) == config.horizon
```

[Linux and Windows benchmark](experiments.md#rng-benchmark) · [PriceGenerator 2.3.308](release-2-3.md)

### Prompt for a coding agent

> In a fresh directory, use the installed PriceGenerator 2.3.308 CLI. Generate 160 one-minute regime_v3 candles with seed 42 and PCG64. Save CSV and manifest. Replay in chunks of 37. Compare both CSV files byte for byte and report any mismatch. Save an offline chart without opening a browser. Report the package version, engine, row count and output paths.

## Install PriceGenerator 2.3.308
{: #install }

[PriceGenerator 2.3.308 on PyPI](https://pypi.org/project/pricegenerator/2.3.308/)

Use CPython 3.13–3.15 and a fresh environment.

```sh
python -m venv .venv
```

Activate the environment with `. .venv/bin/activate` on POSIX or
`.\.venv\Scripts\Activate.ps1` in Windows PowerShell. The version check
should print `2.3.308`.

```sh
python -m pip install pricegenerator==2.3.308
python -m pip check
python -I -c "from importlib.metadata import version; print(version('pricegenerator'))"
mkdir pg-example
cd pg-example
```

## Generate, verify, and chart

```sh
python -I -m pricegenerator generate --seed 42 --horizon 240 --start 2025-01-06T00:00:00Z --timeframe-seconds 60 --output prices.csv --manifest scenario.json
python -I -m pricegenerator validate prices.csv --timeframe-seconds 60 --no-gaps
python -I -m pricegenerator replay scenario.json --output replay.csv
python -I -m pricegenerator chart prices.csv --output chart.html --analysis --no-view
python -I -m pricegenerator chart prices.csv --output chart.svg --no-view
```

Validation reports 240 rows, `"valid": true` and a canonical OHLCV fingerprint.
The fingerprint equals `fingerprint` in `scenario.json`. Replay checks the
recorded configuration, library version, environment and exact data fingerprint.
The generated and replayed CSV files have identical contents. Open `chart.html`
locally to zoom and inspect the series. `chart.svg` is a static vector export.

**Want indicator buttons?** Rebuild the HTML from the same CSV with
`--analysis` (or use `Chart(prices, "chart.html", analysis=True)` in Python).
Open the HTML in your browser. Click **Bollinger bands** to see the price
envelope, **SMA 50 / 200** to compare moving averages, or **Midpoint** to mark
the middle of each candle's high–low range. Other groups include HMA, VWMA,
PSAR, Alligator and Zig-Zag. Expand **Individual series** to toggle one line
at a time. SMA 200 needs at least 200 candles.

Use the wheel or **Box zoom** to focus on an interval. Switch to **Light theme**
if you prefer, or download the current view with **Export PNG**. The brief
overview sits below the chart. Expand **Detailed statistics** for the full report.

## Generate the same series in Python

Save the following as `scenario.py` in the example directory and run
`python -I scenario.py`.

```python
"""Reproduce a seeded minute-bar fixture using the installed package."""

from datetime import datetime, timezone

from pricegenerator import Chart, CreateManifest, Fingerprint, Generate, GenerationConfig, Replay, WriteCSV

config = GenerationConfig(
    seed=42,
    horizon=240,
    start=datetime(2025, 1, 6, tzinfo=timezone.utc),
    timeframe_seconds=60,
)
prices = Generate(config)
manifest = CreateManifest(config, prices)

if Fingerprint(Replay(manifest)) != Fingerprint(prices):
    raise RuntimeError("Replay changed the canonical OHLCV fingerprint")

WriteCSV(prices, "python-prices.csv", volume_as_count=True)
Chart(prices, "python-chart.svg", view=False)
Chart(prices, "python-analysis.html", analysis=True, view=False)
print(manifest["fingerprint"])
```

The printed data fingerprint matches the CLI example under the same environment.
Seed identifies the random stream. The full configuration also fixes the model,
start time, interval and other parameters. Keep the manifest to reproduce a run.

## Figure provenance

Keep the source tag or commit, the generation manifest, the chart command and
its options with a figure. Record the SHA-256 of an exported file separately
from the OHLCV fingerprint. Renderer versions and fonts can affect raster
output. In particular, the fingerprint of a single trajectory identifies
only its source candles. An ensemble figure also needs its member seeds or
seed derivation rule, path count, and aggregation method.

The repository's market and indicator figures use a different fixture. Their
script starts with a seeded path, then adds a deliberate session gap and
zero-volume bars. From the tagged checkout root, run
`python -m tools.chart_examples --output-dir pg-figures --html` to rebuild the
SVG, HTML and provenance notes. [Figure recipe](https://github.com/Fuzzy-Technologies/PriceGenerator/blob/v2.2.1/tools/chart_examples.py) · [Market figure notes](https://fuzzy-technologies.com/PriceGenerator/en/reference/#charts)

## Exchange bars with MetaTrader 5

PriceGenerator writes UTF-8 comma-separated rows with the header
`datetime,open,high,low,close,volume`, ISO 8601 UTC timestamps, and finite
numbers with a decimal point. For imports from a broker, first convert the
format explicitly and declare the source timezone for naive timestamps.
Keep session gaps and validate them against the known interval.
[Canonical data and CSV contract](https://fuzzy-technologies.com/PriceGenerator/en/reference/#csv)

An adapter that loads a custom MT5 symbol through `CustomRatesReplace` needs
minute bars aligned to M1 opening times. Generate M1 directly, as above.
MQL5 `datetime` uses whole seconds since 1970. Check the range and alignment
before mapping timestamps. Map the whole synthetic `volume` to `tick_volume` only if the test uses
it as a stand-in for tick count. Obtain `real_volume` and spread in points
separately. Imported asset quantities can be fractional, so define the source
unit before mapping them to an integer MT5 field. Document price rounding for the
symbol's digits and check candle geometry after conversion. Use a dedicated
custom symbol and a bounded replacement interval.
[CustomRatesReplace](https://www.mql5.com/en/docs/customsymbols/customratesreplace) · [MqlRates](https://www.mql5.com/en/docs/constants/structures/mqlrates) · [MQL5 datetime](https://www.mql5.com/en/docs/basis/types/integer/datetime)

This example verifies the CSV on the Python side. Terminal import, bar
round-trip checks and strategy-tester settings belong to a separate integration
test. Real-tick testing requires a separate tick history.
[MQL5 guide to custom-symbol history](https://www.mql5.com/en/book/advanced/custom_symbols/custom_symbols_rates)

[Русский](../ru/quick-start.md)
