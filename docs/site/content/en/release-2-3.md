---
layout: default
lang: en
route: release-2-3
title: "PriceGenerator 2.3.308"
description: "Preview candles in the terminal, export a million rows and replay the same market."
permalink: /en/release-2-3/
---
# PriceGenerator 2.3.308

![PriceGenerator terminal workbench with price and volume charts](../../../assets/FTech-card-PriceGenerator-4.png)

Start with 48 candles. Change the seed and press **F2** to redraw the price and volume charts. Save the scenario and its manifest so a colleague can replay the same market down to the last candle.

[Illustrated guide](preview-2-3.md) · [Explore 160 candles offline](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/pricegenerator-2.3-demo.html) · [Explore 32 Monte Carlo paths](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/monte-carlo-32.html)

![Terminal tour from engine selection to export and cancellation](../../../assets/preview-2-3/terminal-tour.gif)

[Demo](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.mp4) · [Quick start](quick-start.md) · [Windows Terminal](preview-2-3.md#windows-terminal) · [Python API reference](https://fuzzy-technologies.com/PriceGenerator/api/2.3.308/en/)

## Start in the terminal

Install [PriceGenerator 2.3.308](https://pypi.org/project/pricegenerator/2.3.308/) in a fresh virtual environment with CPython 3.13–3.15. On Python 3.10–3.12, use `pricegenerator==2.2.1`.

```sh
python -m pip install "pricegenerator[terminal-png,fuzzy]==2.3.308"
python -m pricegenerator.workbench --preview png
```

**Tab** to **RNG engine**, choose `pcg64` with **Enter** and the arrow keys, then press **F2**. **F3** saves CSV and a replay manifest. **F4** writes the offline chart. **F1** shows shortcuts and **Ctrl+Q** exits.

**F5** saves your settings in `scenario.preset.json`. Change the seed, then press **F6** and **F2** to restore the preset and redraw the chart. You can also pass the preset to `generate --config`. Use a new filename for each variation. The replay manifest from **F3** records the result for verification.

![F5 saves the PCG64 settings to scenario.preset.json in text mode](../../../assets/preview-2-3/terminal-preset.png)

The optional PNG preview uses Sixel. The normal text view works without graphics. Long CSV runs ask for confirmation, show progress and an ETA, and accept **Esc** to cancel. Export up to 25,000 candles to HTML.

## One million candles on Linux and Windows

| 1,000,000 minute candles                  | Linux · AMD EPYC 9V45 | Linux · AMD EPYC 9V74 | Windows · Intel Core i9-12900H |
| :---------------------------------------- | --------------------: | --------------------: | -----------------------------: |
| 2.2.1 · Python                            | 2.77 s                | 10.46 s               | 3.10 s                         |
| 2.3 · Python (default)                    | 3.21 s                | 7.36 s                | 3.27 s                         |
| **2.3 · PCG64**                           | 0.67 s                | 2.10 s                | 0.82 s                         |
| Generation speedup vs 2.2.1               | **4.16×**             | **4.99×**             | **3.78×**                      |
| Generation + CSV, 2.2.1 → PCG64           | 7.08 → 4.53 s         | 25.57 → 13.01 s       | 8.69 → 4.72 s                  |
| Speedup including CSV                     | **1.56×**             | **1.97×**             | **1.84×**                      |
| Peak RSS during generation, 2.2.1 → PCG64 | 405.4 → 230.9 MiB     | 404.3 → 229.9 MiB     | Unavailable                    |

Five fresh processes per variant used `regime_v3` and seed 42. The first three rows show median times to generate and validate a DataFrame in memory. For the CSV total, sum `Generate` and `WriteCSV` within each run and take the median of those sums. Manifest creation, replay and charts are outside both timers. The default Python engine took longer to generate on 9V45 and Windows.

[Hardware, measurements, checksums and reproduction](experiments.md#rng-benchmark)

### Choose the random engine

Python is the default for `regime_v2` and `regime_v3`. For PCG64 pass `--rng-engine pcg64` to `generate` or `monte-carlo`. Save `{"rng_engine":"pcg64"}` as `fast.json` and use `--config fast.json` in either command or the workbench. Explicit CLI flags override JSON. In Python set `GenerationConfig(rng_engine="pcg64")`. The same seed gives a different stream when you switch engines. Keep the manifest for replay.

```python
from pricegenerator import Generate, GenerationConfig

config = GenerationConfig(seed=42, horizon=1_000_000, timeframe_seconds=60, rng_engine="pcg64")
candles = Generate(config)
assert len(candles) == config.horizon
```

### Reading and writing large files

[Chunked reading](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/238) validates rows across chunk boundaries, including duplicates. A Linux run on one million rows with fractional volume used **85 MiB** peak RSS with 10,000-row chunks versus **671 MiB** with ReadCSV. Consume the frames as they arrive to keep this benefit. [CSV and fingerprint changes](https://github.com/Fuzzy-Technologies/PriceGenerator/pull/246) shortened a separate 100,000-row PCG64 export with a manifest from 1.309 to 0.785 s for integer volume, a seven-run median. Both comparisons use the previous development code. The million-row table above uses 2.2.1 as its baseline.

## Two questions about the same candle

Open the offline chart with the `fuzzy` extra enabled at export. At **01:22 UTC**, the mean range on the last 10 completed candles was **1.87×** the previous 50-candle mean. Volume was **0.93×** its reference. The default **Market Stress** reading was **0.458** on a scale from 0 to 1.

![Market Stress and its two inputs at 01:22 UTC](../../../assets/preview-2-3/fuzzy-market-stress.png)

Switch to **Bulls/Bears** without losing the zoom or timestamp. Close-to-close movement and candle bodies combine into one line from −1 to +1. Zero is balance. At the same instant the reading was **−0.318**, favoring bears. Both views leave gaps until enough candles have closed.

![Bulls/Bears below zero on the same candle](../../../assets/preview-2-3/fuzzy-bulls-bears.png)

[Explore 160 candles offline](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/pricegenerator-2.3-demo.html) · [Recreate the chart](preview-2-3.md)

## Replay one path or compare an ensemble

Stream more than a million candles in chunks. Replay with a different chunk size. For an ensemble, change the worker count between generation and replay. The 2.2.1 compatibility checks also cover `scripted_v1` and `bootstrap_v1` manifests. Bootstrap still needs the original reference data.

```sh
python -m pricegenerator monte-carlo --seed 42 --timeframe-seconds 60 --paths 32 --horizon 160 --rng-engine pcg64 --output quantiles.json --manifest ensemble.json --chart ensemble.html
python -m pricegenerator replay-ensemble ensemble.json --workers 2 --output repeat.json
```

The interactive example shows candles from path zero and the 5th, 50th and 95th percentiles of all 32 closing prices at each minute. A path can leave this band. The second example below plots every path for a separate 120-hour experiment.

![All 32 synthetic paths and closing-price quantiles](../../../assets/monte-carlo-32-paths.svg)

[Explore 32 Monte Carlo paths](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/monte-carlo-32.html) · [Download the 120-hour example](experiments.md#paths)

The charts describe synthetic data. Use a separate backtester for strategy returns and execution costs.

[Русский](../ru/release-2-3.md)
