---
layout: default
lang: en
route: experiments
title: "Experiments with synthetic prices"
permalink: /en/experiments/
redirect_from:
  - /docs/site/content/en/experiments.html
---
# Experiments with synthetic prices

## Run the same setup 32 times
{: #monte-carlo }

Keep the initial price and model parameters fixed. Give every path its own reproducible random stream. In `quantiles.html` the candles and volume come from path zero. The lines show the 5th, 50th and 95th percentiles of all closes at each hour. For the last hour in this 120-hour example they are 75.01, 101.27 and 150.46. A path can cross the band at another hour.

```sh
python -m pricegenerator monte-carlo --seed 42 --paths 32 --horizon 120 --start 2025-01-06T00:00:00Z --timeframe-seconds 3600 --output ensemble.json --manifest ensemble-manifest.json --chart quantiles.html
python -m pricegenerator replay-ensemble ensemble-manifest.json --output replayed.json
```

The JSON report includes the maximum **price** drawdown of each path. To measure a strategy's drawdown, feed the individual OHLCV rows into your own backtester with its position and trading-cost rules.

### Where are the other 31 paths?
{: #paths }

All 32 paths are generated in full. The standard chart shows the candles and volume of **path 00** and three percentiles calculated across all paths. The report stores those percentiles, one maximum drawdown per path and the settings needed to reproduce each series. You can reproduce the full OHLCV data for any path from those settings and its index.

The candles and volume bars below show path 00. Each thin grey line follows the hourly closing prices of one of the other 31 paths. At any hour, the blue line marks the 5th percentile, the purple line the median and the gold line the 95th percentile across all 32 closes.

[![Hourly candles and volume for path 00, 31 grey price paths and three coloured percentile lines.](https://fuzzy-technologies.com/PriceGenerator/docs/assets/monte-carlo-32-paths.svg)](https://fuzzy-technologies.com/PriceGenerator/docs/assets/monte-carlo-32-paths.svg)

**[Download the 32 OHLCV files (ZIP)](https://fuzzy-technologies.com/PriceGenerator/docs/assets/monte-carlo-32-paths.zip)** for this exact example. Each file from `path-00.csv` to `path-31.csv` contains 120 hourly candles with opens, highs, lows, closes and volumes.

To export your own run, execute the following Python code in the folder containing `ensemble.json` created above. It reads the original settings and derives the same seed for each zero-based path index. The files are written to the `paths` folder.

```python
import json
from dataclasses import replace
from pathlib import Path

from pricegenerator import Generate, GenerationConfig, WriteCSV
from pricegenerator.monte_carlo import DerivePathSeed

report = json.loads(Path("ensemble.json").read_text(encoding="utf-8"))
config = GenerationConfig.FromDict(report["configuration"])
output = Path("paths")
output.mkdir(exist_ok=True)

for index in range(report["path_count"]):
    seed = DerivePathSeed(config.seed, index)
    candles = Generate(replace(config, seed=seed))
    WriteCSV(candles, output / f"path-{index:02d}.csv", volume_as_count=config.model == "regime_v3")
```

To see the candles and volume for a particular path, replace `17` with its index.

```sh
python -m pricegenerator chart paths/path-17.csv --analysis --output path-17.html --view
```

## Compare synthetic data with observations
{: #compare }

Use two canonical OHLCV files on a regular grid, with the same bar interval and comparable volume units. Select contiguous windows. Optionally pass a JSON mapping of metric names to absolute tolerances via `--tolerances`. A successful command means the comparison ran. The individual metric decisions are in the report.

```sh
python -m pricegenerator compare observed.csv synthetic.csv --timeframe-seconds 3600 --output comparison.json
```

## Which market does this resemble?
{: #bitstamp }

The default scenario starts at 100 and has no ticker. To reproduce selected features of a market, choose an instrument, timeframe and calibration window. Evaluate later data separately. In the Bitstamp BTC/USD experiment, 720 hourly bars from September 2024 were used for fitting and 744 October bars for testing. All 16 runs met the declared tolerances for return volatility and mean hourly BTC volume.

The restricted `regime_v2` fit held volume at 71.93 BTC per hour. Observed volume averaged 67.45 BTC and moved with absolute returns (correlation 0.522). Constant synthetic volume has no defined correlation. Volatility clustering also differed. These results support reproducing selected statistics and measuring the differences. The default `regime_v3` produces varying whole activity counts. [Numerical results and data provenance](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/reference-bitstamp-holdout.json).

## Share a complete experiment
{: #bundle }

From a checkout matching the installed package, run the supplied example script with a new output directory. It creates two synthetic hourly CSVs, both manifests, a comparison, a 32-path chart and checksums. The verify command checks the saved files.

```sh
python -I tools/experiment_bundle.py create pg-experiment
python -I tools/experiment_bundle.py verify pg-experiment
```

Open `pg-experiment/quantiles.html`. For indicator controls run `python -m pricegenerator chart pg-experiment/scenario.csv --analysis --output analysis.html --view`. The bundle has 120 bars, so use the 240-bar [quick start](https://fuzzy-technologies.com/PriceGenerator/en/quick-start/) to display SMA 200.

## How fast can I generate a million candles?
{: #performance }

On a Linux x86-64 server with an AMD EPYC 9V74, one Python process generated **1,000,000 minute candles in 3.72 seconds** (about **269,000 candles/s**). Generating and saving all six columns to a local CSV took **8.59 seconds** in total. The file was 109.5 MB. With the default 2.2.1 model, the `volume` column contains whole counts.

| Minute candles | Generate in memory | Write the CSV | Generate and write |
| -------------: | -----------------: | ------------: | -----------------: |
| 100,000        | 0.33 s             | 0.45 s        | 0.77 s             |
| 1,000,000      | 3.72 s             | 4.87 s        | 8.59 s             |

Each column shows its own median over five fresh processes per size. The benchmark used the PyPI 2.2.1 package with CPython 3.14.10, pandas 2.3.3, NumPy 2.3.5 and seed 42. The timer covered `Generate` and `WriteCSV`, including their validation and the buffered local file write. Imports, warm-up, checksums and chart rendering took place outside the measured stages or were omitted. The host and storage affect the result.

<a id="rng-benchmark"></a>

### Compare Python and PCG64 on Linux and Windows

PCG64 produced a complete, validated OHLCV DataFrame in **0.67 s** on Linux 9V45 and **0.82 s** on Windows, about **1.50 million** and **1.22 million candles/s** respectively. PCG64 used about **43% less peak process memory** than 2.2.1 on both Linux hosts. Compare versions within each column.

| 1,000,000 minute candles                  | Linux · AMD EPYC 9V45 | Linux · AMD EPYC 9V74 | Windows · Intel Core i9-12900H |
| :---------------------------------------- | --------------------: | --------------------: | -----------------------------: |
| 2.2.1 · Python                            | 2.77 s                | 10.46 s               | 3.10 s                         |
| 2.3 · Python (default)                    | 3.21 s                | 7.36 s                | 3.27 s                         |
| **2.3 · PCG64**                           | 0.67 s                | 2.10 s                | 0.82 s                         |
| Generation speedup vs 2.2.1               | **4.16×**             | **4.99×**             | **3.78×**                      |
| Generation + CSV, 2.2.1 → PCG64           | 7.08 → 4.53 s         | 25.57 → 13.01 s       | 8.69 → 4.72 s                  |
| Speedup including CSV                     | **1.56×**             | **1.97×**             | **1.84×**                      |
| Peak RSS during generation, 2.2.1 → PCG64 | 405.4 → 230.9 MiB     | 404.3 → 229.9 MiB     | Unavailable                    |

#### What the timers include

| Host and variant     | Generate, s | WriteCSV, s | Paired total, s | Peak RSS, MiB |
| :------------------- | ----------: | ----------: | --------------: | ------------: |
| 9V45 · 2.2.1         | 2.77        | 4.11        | 7.08            | 405.4         |
| 9V45 · 2.3 Python    | 3.21        | 3.89        | 7.05            | 405.5         |
| 9V45 · 2.3 PCG64     | 0.67        | 3.86        | 4.53            | 230.9         |
| 9V74 · 2.2.1         | 10.46       | 13.98       | 25.57           | 404.3         |
| 9V74 · 2.3 Python    | 7.36        | 10.38       | 17.74           | 404.2         |
| 9V74 · 2.3 PCG64     | 2.10        | 9.13        | 13.01           | 229.9         |
| Windows · 2.2.1      | 3.105       | 4.893       | 8.694           | —             |
| Windows · 2.3 Python | 3.275       | 4.076       | 7.368           | —             |
| Windows · 2.3 PCG64  | 0.820       | 3.901       | 4.721           | —             |

Each variant ran five times in fresh processes, interleaved by round. All used `regime_v3`, seed 42, one-minute intervals from 2000-01-01 UTC and one million rows. `Generate` includes DataFrame construction and validation. `WriteCSV` includes validation, integer volume formatting and a buffered local write through close. Each stage has its own median. For the combined figure, sum the two stages within each run and take the median of those five sums. Ratios use unrounded times. Peak RSS is the maximum through generation, including imports and warm-up. The benchmark could not measure peak RSS on Windows.

All three hosts used pandas 2.3.3 and NumPy 2.3.5. Both Linux x86-64 processes saw 9 logical CPUs and used CPython 3.14.11. The processor labels refer to the full hosts, 9V45 (96 cores) and 9V74 (80 cores). The 9V45 recording identifies a working tree based on `b094c44` and the 9V74 recording a tree based on `74cc82d`. Both record source and recipe hashes. PCG64 generation ranged from 0.62 to 0.92 s and from 1.37 to 6.01 s respectively. The earlier 2.2.1 size sweep above was a separate run.

The Windows workstation used Windows 11 Pro build 26300, CPython 3.14.7 x64, an Intel Core i9-12900H (14 physical cores, 20 logical processors), 64 GiB RAM, a local NVMe SSD and the Balanced power plan. The 2.3.0.dev0 candidate ran from a clean checkout at `020b77fc` against PyPI 2.2.1. With other applications open, the default engine took **5.5% longer** to generate and **15.2% less time** including CSV. Default generation was also slower on 9V45. Each result depends on its revision, runtime, load and storage.

Imports, configuration, a 16-row warm-up, row-count checks and CSV checksums are outside the timers. A streaming CLI export with a manifest additionally computes a fingerprint. Terminal preview, chart rendering and replay are separate operations. Within each host, the Python engine wrote byte-identical CSVs across the two versions. PCG64 generated its own repeatable series. CSV bytes can differ across operating systems.

[9V45 measurements and SHA-256](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/generation-speed-rng.json) · [9V74 measurements and SHA-256](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/generation-speed-9v74-2026-12-22.json) · [Windows measurements and SHA-256](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/generation-speed-windows.json)

The Windows JSON in the repository uses LF line endings. The original CRLF file has SHA-256 `a080c3cc9627b74a574119486f9e4dcfff1624fb491c1853d96bae9cedc36b1c`. [Windows benchmark report and original measurements](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/227#issuecomment-8129132172)

For Linux, use the revisions and dependencies from the corresponding evidence and an empty baseline directory.

```sh
python -m pip install --target build/released --no-deps pricegenerator==2.2.1
python -m tools.benchmark_rng --rows 1000000 --repeat 5 --released-package-path build/released --output build/speed.json
```

Run the Windows recipe in PowerShell from the repository directory. Use CPython 3.14.7 to match the recorded run.

```powershell
git worktree add --detach bench 020b77fc1a3f577aa88b97280a78a9671ecef5dc
Set-Location bench
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -q --target build/released --no-deps pricegenerator==2.2.1
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m tools.benchmark_rng --rows 1000000 --repeat 5 --released-package-path build/released --output build/speed-windows.json
```

### Streaming in 2.3

Version 2.2.1 capped each series and the combined ensemble at one million
candles. In 2.3, the timeline must still fit the supported timestamp range.
Generate 1,000,001 candles and an independent 8 × 150,001 ensemble, then
change the chunk size and worker count. Each pair of outputs should match
byte for byte in the same environment.

```sh
pricegenerator generate --seed 42 --timeframe-seconds 60 --horizon 1000001 --rng-engine pcg64 --chunk-size 8191 --output bars.csv --manifest bars.json
pricegenerator replay bars.json --chunk-size 12347 --output copy.csv
pricegenerator monte-carlo --seed 42 --timeframe-seconds 60 --paths 8 --horizon 150001 --rng-engine pcg64 --workers 2 --chunk-size 17011 --output report.json --manifest run.json
pricegenerator replay-ensemble run.json --workers 1 --chunk-size 19997 --output repeat.json
```

CSV export keeps a working chunk in memory and replaces the destination only
after validation. In Python, use `ExportScenario` and `ReplayToCSV` from
`pricegenerator.streaming`. For `--model scripted_v1`, supply events via
`--config`. For `--model bootstrap_v1`, pass the original CSV as `--reference`
on both generation and replay. The source table remains in memory.

Large ensembles need 8 bytes of temporary storage per candle. The three
quantile series in the report remain in memory. Choose 2–10,000 paths and
1–8 workers.

To measure your own machine, download the script and run `python -I measure_generation.py 1000000` with 2.2.1 installed. [Benchmark script](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/measure_generation.py) · [Timings and CSV checksums (JSON)](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/generation-speed-2.2.1.json)

### Compare revisions

From the candidate checkout on Windows or Linux, replace `BASELINE_SHA` with
the full SHA of a local commit that supports both RNG engines and streaming.
Use one environment with the locked dependencies for both revisions.

```sh
python -m tools.benchmark_rng_compare --baseline-commit BASELINE_SHA --rows 100000 --repeat 5 --output build/rng-comparison.json
```

The report records individual runs, source identities, output hashes, and
process peak RSS where available. Generation, full CSV writing, and atomic
streaming export have separate timings. The full-path total is the median of
the generation and CSV times added within each run. Each engine must produce
identical CSV bytes across the two revisions and export paths.

Once the workflow is on the default branch, dispatch **Generator and export comparison** on `develop`
or `master` and supply a baseline ancestor's full SHA. The job retains the
JSON artifact and has no performance threshold or release step.

### CSV and Parquet on the same candles

**Keep CSV for 2.3.** In this experiment a million minute candles took **42.33 MB** in Parquet 2.6 with Snappy and **112.03 MB** in CSV. Median write and read times were **0.162 s and 0.092 s** for Parquet and **6.612 s and 11.681 s** for CSV. These results cover a full table in memory on one AMD EPYC 9V74 Linux host. Streaming, Windows and compatibility across Arrow versions still need testing before adding an optional adapter.

Using PCG64 and seed 42, we ran three rounds per fixture in one process, alternating format order after a 16-row warm-up. Timings include validation, buffered writes through close and immediate reads with a warm file cache. Generation and checksums run outside the timers. Both formats preserved the canonical fingerprint on every read. Parquet stored UTC nanoseconds, binary64 prices and either int64 counts or binary64 volumes. Tests cover ±1 ns around the Unix epoch, fractional volumes and counts through `2**53 - 1`. The million-row CSV also matched the earlier PCG64 benchmark byte for byte.

Parquet is available only in the research script. Keep the JSON replay manifest and verify the canonical fingerprint after decoding. Writer metadata and compression can change the Parquet file hash.

[One million rows with counts](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/parquet-count.json) · [10,000 rows with fractional volume](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/parquet-float.json)

Use a separate development environment at the checkout root. Only the experiment needs PyArrow.

```sh
python -m pip install pyarrow==27.0.0
python -m tools.benchmark_parquet --rows 1000000 --repeats 3
python -m tools.benchmark_parquet --model regime_v2 --rows 10000 --repeats 3
python -m pytest -q tests/test_benchmark_parquet.py
```

### Review a saved similarity report in the Workbench

With the optional `terminal` extra installed, open the JSON created by
the scenario evaluation.

```sh
python -m pricegenerator.workbench.similarity similarity.json
```

Use Left and Right to switch comparison methods, Up and Down to select a
metric, and Enter to see each seed's estimate, tolerance and reason.
I opens the report's limitations. The viewer reads the saved results
offline. Missing activity remains unassessed. The quantiles describe how
generated paths differ, while training estimation uncertainty is recorded
separately in the JSON report.

[Русский](../ru/experiments.md)
