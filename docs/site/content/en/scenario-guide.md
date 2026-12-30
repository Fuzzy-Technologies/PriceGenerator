---
layout: default
lang: en
route: scenario-guide
title: "Synthetic OHLCV scenarios and their limits"
permalink: /en/scenario-guide/
redirect_from:
  - /docs/site/content/en/scenario-guide.html
---
# Synthetic OHLCV scenarios and their limits

Start with the [quick start](https://fuzzy-technologies.com/PriceGenerator/en/quick-start/) to create and open your first chart. [Release notes](release-2-3.md) · [2.2.1 archive](https://fuzzy-technologies.com/PriceGenerator/en/release-2-2/) · [Migration from earlier versions](https://fuzzy-technologies.com/PriceGenerator/en/migration/)

## Build three phases with the 2.4 preview
{: #wave-editor }

Use the development build in a fresh directory. The examples below use the installed command and library together. Install the same build with the `terminal` extra for the keyboard steps. The stable 2.3.311 commands are described below this preview.

**Choose how a phase ends.** To reach specific closes, save this file as `target.json`. The first 50 bars gain 8% from 100. The next 100 lose 6% from 108. The last 150 finish unchanged at 101.52. Returns compound from each new opening level. All three phases use total fractional targets.

```json
{
  "kind": "scenario",
  "version": 1,
  "seed": 0,
  "initial_price": 100,
  "clock": {"kind": "regular", "start": "2025-01-06T10:00:00Z", "timeframe_seconds": 60},
  "phases": [
    {"bars": 50, "target_fraction": 0.08},
    {"bars": 100, "target_fraction": -0.06},
    {"bars": 150, "target_fraction": 0.0}
  ]
}
```

**Let the path vary.** The words and the shorthand below request per-bar log drift of +0.001, −0.001 and 0. A sideways phase still fluctuates. Equal seeds and clocks produce identical CSV files for the two spellings. Keep targets and drift in separate scenarios.

```sh
pricegenerator generate --waves 'up:50,down:100,sideways:150' --seed 0 --output history.csv
pricegenerator generate --waves '/:50,\:100,-:150' --seed 0 --output short.csv
pricegenerator generate --config target.json --output target.csv
```

### Fit a local reference

Use the generated `history.csv` to check the workflow. For an actual study, replace it with **training bars only**. Use increasing UTC timestamps at a fixed interval, positive OHLC prices, a consistent adjustment basis and nonnegative volume. The header is `datetime,open,high,low,close,volume`. Supply a validated `ReferenceHistory` in Python to describe sessions or explicit units. Preserve closures as gaps. Never fill missing trades with fabricated prices.

```sh
pricegenerator fit --reference history.csv --output scenario.json --diagnostics fit.json
```

Inspect `fit.json` for the training interval, source digest, phase boundaries, effective counts, fallback choices and uncertainty conditional on these boundaries. Review short or constant phases before accepting them. Change parameters in `scenario.json`, then generate a new run. Only the editable file needs to travel. Keep the matching manifest for exact replay in the recorded environment. The fit command refuses existing destinations.

```sh
pricegenerator generate --config scenario.json --output synthetic.csv --manifest run.json
pricegenerator replay run.json --chunk-size 37 --output replayed.csv
```

The default statistical fit estimates wave parameters. `--mode shape` preserves phase endpoints to explore the original path. With `--mode blocks`, pass the same `--reference history.csv` to both generation and replay. A different history invalidates this empirical configuration.

### Edit one estimate and place a shock

Run this script in the same directory. It changes only the first drift, saves the new configuration and independently uses the authored waves for a paired stress test. The scheduled Friday and Monday sessions contain 150 one-minute bars each. The 7% opening drop occurs at index 150, the first Monday bar. Both paths use the same random draws.

```python
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path

from pricegenerator.scenarios import (
    CompileScenario, EventSpec, ScenarioSpec, SessionClockSpec, SessionWindow,
)
from pricegenerator.scenarios.fit import FitScenario
from pricegenerator.scenarios.stress import CompareStress
from pricegenerator.scenarios.waves import ParseWaves
from pricegenerator.streaming import ExportScenario

waves = ScenarioSpec(ParseWaves("up:50,down:100,sideways:150"), seed=0)
ExportScenario(CompileScenario(waves), "api.csv", chunk_size=11)
assert Path("api.csv").read_bytes() == Path("history.csv").read_bytes()

fit = FitScenario("history.csv", seed=0)
evidence = fit.Diagnostics()
print(evidence["observations"], evidence["scope"])
first, *rest = fit.spec.phases
adjusted = replace(first, drift_log_return_per_bar=0.0005)
edited = replace(fit.spec, phases=(adjusted, *rest))
Path("edited.json").write_text(json.dumps(edited.ToDict()), encoding="utf-8")
ExportScenario(CompileScenario(edited), "edited.csv", chunk_size=37)

calendar = SessionClockSpec((
    SessionWindow(datetime.fromisoformat("2025-03-07T10:00Z"),
                  datetime.fromisoformat("2025-03-07T12:30Z")),
    SessionWindow(datetime.fromisoformat("2025-03-10T10:00Z"),
                  datetime.fromisoformat("2025-03-10T12:30Z")),
), timeframe_seconds=60)
base = replace(waves, clock=calendar)
shock = replace(base, events=(EventSpec("opening_gap", 150, -0.07),))
pair = CompareStress(CompileScenario(base), CompileScenario(shock))
assert pair.first_changed_bar == 150
print(pair.drawdown_difference)
```

### Workbench gallery

1. Run `python -m pricegenerator.workbench --wave-layout auto`. Press **P**, paste `up:37,down:21,sideways:19`, press **Enter**, then **F2**. The strip spans all 77 bars. The price panel computes only the first 48, including the first reversal. Pasting changes phases and keeps the editor's clock and seed. Open the same JSON on both interfaces for a byte comparison.
2. Select a row with **↑/↓**. **Enter** edits length and return, **A** adds a phase, **D** duplicates it, **Shift+↑/↓** moves it, and **Delete** removes it. **Ctrl+Z** undoes a change. The automatic layout switches at 100 columns. **F7** selects a layout manually for the rest of the session.

![80 × 24. Compact view of the complete plan and the first 48 of 77 bars](../../../assets/preview-2-4/waves-77.svg)

3. Press **F8**, enter the path to your reference and confirm. A successful fit replaces the draft in one undoable step. A missing file keeps the previous draft. **F9** shows origins, uncertainty and the complete configuration. Press **Esc** to return, edit one row and refresh with **F2**. The following views use a separate 160-bar test file.

![120 × 32. Phase two in a fitted 160-bar scenario](../../../assets/preview-2-4/fitted-160.svg)

![Fit details for phase two, including source identity and sample counts](../../../assets/preview-2-4/fitted-details.svg)

4. **F5** saves an editable preset. **F6** reopens it. Use **Tab** to set a fresh output prefix. **F3** exports the full CSV and run manifest, **F4** creates offline HTML up to 25,000 bars. **Esc** cancels a running operation, **Ctrl+Q** exits. Reopen with `python -m pricegenerator.workbench --config edited.json`.

### What the fit can establish

Reserve later data before choosing boundaries or controls. Freeze the evaluation seeds and tolerances, then score the later bars once against simple baselines. In a daily AFLT example fitted on 1,010 sessions in 2016–2019 the descriptive log-price RMSE was 0.0199 versus 0.0301 for equal windows. On the separate 250 sessions of 2020, continuing the final regime passed 7 of 22 measures, failed 14 and left one unevaluated. An independent resampling baseline passed 9. Tail and drawdown checks failed. Treat the fitted file as an editable test scenario. The training fit cannot establish predictive skill or market equivalence.

For an inline candle and volume image, install the same build with `terminal-png` and run `python -m pricegenerator.workbench --wave-layout auto --preview png` in a Sixel terminal. If the probe fails or `NO_COLOR=1` is set, the editor uses text. The image uses millisecond display ticks. CSV and replay retain the original timestamps.

## Choose a first experiment

- **Test a CSV importer.** Generate 240 candles with a fixed seed, save the manifest and replay the same file after a code change.
- **Check a chart or indicator.** Open the offline chart with `--analysis` and turn Bollinger bands or SMA 50 / 200 on and off on the same candles.
- **Stress-test a trading rule.** Run the same setup with many seeds and feed each price path into your own backtester. The ensemble report already gives the range of closing prices and drawdowns of the simulated price.
- **Compare with a real market.** Take a regular window of hourly BTC/USD, set parameters on an earlier window, then compare volatility and volume on later data. The [Bitstamp example](https://fuzzy-technologies.com/PriceGenerator/en/experiments/#bitstamp) shows which statistics matched. The default scenario starts at 100 and has no instrument attached.

## One candle at a time

1. The first open is `initial_price` (100 by default). Every later open equals the previous close.
2. The model stays in its current volatility regime or switches between calm and turbulent. Drift, a random move of the corresponding size and an occasional shock set the new close. A move beyond a price limit reflects back into range.
3. Two independent draws extend the body upwards and downwards to make the wicks. Price limits also apply to the high and low.
4. Volume starts from a base level. Random activity partly carries over from the previous candle and larger absolute moves relative to current volatility tend to raise it. The default model limits and rounds the result to a whole count of at least one. Then the next candle starts.

## What do 32 paths tell me?

Repeat the same assumptions 32 times with different random draws. At the last hour in the example below, sort the 32 closes from low to high. The middle is 101.27. The 5th and 95th percentiles are 75.01 and 150.46. Each preceding hour has its own three values. Candles and volume show the first path. The band describes the synthetic prices at each hour. A complete path can cross it, and real prices can behave differently.

```sh
python -m pricegenerator monte-carlo --seed 42 --paths 32 --horizon 120 --start 2025-01-06T00:00:00Z --timeframe-seconds 3600 --chart range.html --output range.json
```

Open `range.html` in a browser. To test a strategy across full paths, [regenerate each member by its index](https://fuzzy-technologies.com/PriceGenerator/en/experiments/#paths) and run it through your own backtester.

## Interpret the candles

The portable table has six columns in order:
`datetime,open,high,low,close,volume`. Timestamps are unique, increasing
UTC instants with nanosecond precision. Prices and volume are finite
binary64 values, and volume is nonnegative. The high and low enclose
both the open and close. The canonical reader accepts nonpositive prices
when candle geometry holds. The default generator produces positive prices.

Set the interval explicitly when checking a regular grid. For broker
data, declare the timezone of naive timestamps and preserve real gaps.
The [CSV contract](https://fuzzy-technologies.com/PriceGenerator/en/reference/#csv) documents parsing and validation.
For MT5, follow the [exchange example](https://fuzzy-technologies.com/PriceGenerator/en/quick-start/#exchange-bars-with-metatrader-5)
for M1 alignment, integer volume fields and spread. A bar CSV alone cannot
support a real-tick strategy test.

## Model a controlled scenario

The default `regime_v3` model starts in its low-volatility state. Before each candle it switches between
calm and stressed states with probability `1 - regime_persistence`.
The Gaussian return component has standard deviation σ of `volatility` in the calm state
and `volatility * regime_scale` in the stressed state. Parameters apply
per candle, so changing the interval requires choosing parameters for that
cadence.

The proposed log return is
<i>r</i> = μ + σ · <i>Z</i> + σ₀ · <i>s</i> · <i>B</i> · <i>Z</i><sub>shock</sub>.
Here μ is `drift`, σ₀ is the base `volatility`, and <i>s</i> is
`shock_scale`. The normal draws are independent and the independent
Bernoulli variable <i>B</i> activates the shock with probability
`shock_probability`. The open is the previous close after the first bar.
The proposed log close is reflected at the configured bounds when needed,
so the realized return can differ from <i>r</i>.

Wick lengths extend from the body in log-price space, with independent
outlier events on each side and clipping at the price bounds.

The default model emits whole synthetic activity counts. The noise has memory
and the level can grow with the absolute realized return. Historical
`regime_v2` configurations retain continuous volume. Fractional traded asset
quantities in imported CSVs retain their values. A synthetic count does not
measure actual ticks, trades, or traded assets. See the [model specification](https://fuzzy-technologies.com/PriceGenerator/en/scenario-guide/)
for draw order, exact formulas and boundary rules, and the
[scripted numerical tests](https://github.com/Fuzzy-Technologies/PriceGenerator/blob/v2.3.311/tests/test_regime_v2_oracles.py)
for hand-derived cases.

## Choose a random engine

Use `rng_engine="pcg64"` in `GenerationConfig` or `"rng_engine": "pcg64"`
in JSON to select NumPy PCG64. The default `python` engine preserves seeded
2.2.1 OHLCV sequences, including seed zero. The same seed selects a different
sequence under PCG64. Each engine reproduces its own sequence across chunk
sizes and worker counts in the same runtime environment.

```python
from pricegenerator import Generate, GenerationConfig

prices = Generate(GenerationConfig(seed=0, horizon=120, timeframe_seconds=60, rng_engine="pcg64"))
```

```sh
python -m pricegenerator generate --seed 0 --horizon 120 --timeframe-seconds 60 --rng-engine pcg64 --output prices.csv --manifest scenario.json
python -m pricegenerator monte-carlo --seed 0 --horizon 120 --timeframe-seconds 60 --paths 4 --rng-engine pcg64 --output ensemble.json --manifest ensemble-manifest.json
```

The CLI flag takes precedence over the JSON field. Single-path and ensemble
manifests record the selected engine and its draw scheme. Replay also supports
2.2.1 manifests with their Python engine, recorded environment and fingerprints.

## Inspect the result and keep provenance

From the quick start's example directory, run:

```sh
python -I -m pricegenerator analyze prices.csv --output statistics.json
python -I -m pricegenerator chart prices.csv --output analysis.html --analysis --no-view
```

The first command writes statistics with definedness information. The
second writes offline HTML with indicators and diagnostics. Open it
locally to inspect the chart. The [analysis guide](https://fuzzy-technologies.com/PriceGenerator/en/reference/#analysis)
defines the metrics and when they are unavailable.

**Want indicator buttons?** Rebuild the HTML from the same CSV with
`--analysis` (or use `Chart(prices, "chart.html", analysis=True)` in Python).
Open the HTML in your browser. Click **Bollinger bands** to see the price
envelope, **SMA 50 / 200** to compare moving averages, or **Midpoint** to mark
the middle of each candle's high–low range. Other groups include HMA, VWMA,
PSAR, Alligator and Zig-Zag. Expand **Individual series** to toggle one line
at a time. SMA 200 needs at least 200 candles. The close guides and Zig-Zag
use later candles to describe past movements. Use them to inspect a finished
series.

Use the wheel or **Box zoom** to focus on an interval. Switch to **Light theme**
if you prefer, or download the current view with **Export PNG**. The brief
overview sits below the chart. Expand **Detailed statistics** for the full report.

![Offline candlestick chart with volume, Bollinger Bands and 50- and 200-bar moving averages enabled](https://fuzzy-technologies.com/PriceGenerator/docs/assets/pricegenerator-chart-analysis.webp)

Record the source tag or commit, exact configuration and seed, manifest,
command, dependency versions and SHA-256 of each exported file. The
canonical candle fingerprint in the manifest identifies the data. Export
hashes identify file bytes and may depend on the rendering environment.
The [market](https://fuzzy-technologies.com/PriceGenerator/en/reference/#charts) and
[indicator alignment](https://fuzzy-technologies.com/PriceGenerator/en/reference/#charts)
figures give their generation and transformation recipe. The
[animated CLI demo](https://fuzzy-technologies.com/PriceGenerator/en/quick-start/) gives the commands and
provenance for its separate 120-candle fixture.

## Market Stress

In your Python 3.13–3.15 virtual environment, install the fuzzy extra and create a reproducible offline chart.

```sh
python -m pip install "pricegenerator[fuzzy]==2.3.311"
python -m pricegenerator generate --seed 42 --horizon 128 --start 2026-01-01T00:00:00Z --timeframe-seconds 3600 --output prices.csv
python -m pricegenerator chart prices.csv --output stress.html --no-view
```

Open `stress.html`. **Market Stress** is the pane below price and above volume.
Move the pointer over a candle to see its UTC time, score on a 0–1 scale and
relative volatility and activity. The last 10 closed candles are compared with
the preceding 50. Volatility uses mean intrabar high–low range and activity
uses mean volume. Ratios of 1 mean the recent average equals its reference.
With both ratios at or below 1 the score is 0.25. With both at or above 2 it is
0.75. The tooltip keeps the observed ratios when the profile caps their input.

The first 59 candles have no score. A zero reference also leaves its ratio
and the score unavailable. Windows count recorded candles across gaps, and a
zero measurement with a positive reference remains available. `Chart` and
`DisplayChart` use the same default in HTML. In Python, `MarketStress` from
`pricegenerator.fuzzy_diagnostics` returns the UTC-indexed score and ratios.

### Bulls/Bears

Select **Bulls/Bears** with the mouse or use Tab and Enter. The pane switches
to one line on a scale from −1 to +1. Above zero, bulls dominate. Below zero,
bears dominate. Zero is equilibrium. A gap means insufficient history.
Select **Stress** to return to the original score. Both views keep the zoom
range and the time of the last candle you inspected.

The tooltip shows the balance of close-to-close moves and the balance of
candle bodies. Each input divides the sum of signed moves by the sum of
their magnitudes over the last 10 closed candles. A flat path contributes
zero. The first 10 candles lack the preceding close. A session gap contributes
to close-to-close moves, while bodies measure changes within candles.
A steady climb and a steady decline can have identical Stress of 0.75 and
opposite directional scores of +0.75 and −0.75. Conflicting inputs can cancel
out. These values describe past candles.

In Python, `DirectionalPressure` from `pricegenerator.fuzzy_diagnostics`
returns `score`, `path_efficiency` and `body_balance` on a UTC index.

## Use research APIs with explicit assumptions

- [Calibration, bootstrap and scripted stress](https://fuzzy-technologies.com/PriceGenerator/en/reference/#research)
  provide experimental module APIs and reproducible synthetic evidence.
- [Monte Carlo](https://fuzzy-technologies.com/PriceGenerator/en/experiments/#monte-carlo) describes the experimental seeded
  ensemble and pointwise price quantiles. A quantile at one candle is
  conditional on the model and is not a whole-path coverage guarantee.
- [Fuzzy diagnostics](https://fuzzy-technologies.com/PriceGenerator/en/reference/#research) describes the
  experimental optional integration on Python 3.13–3.15. The scalar score
  summarizes supplied volatility and activity ratios. It does not feed
  back into candle generation.
- [Reference comparison](https://fuzzy-technologies.com/PriceGenerator/en/experiments/#compare) records the
  provenance, declared assumptions and limits of a historical fixture.
  Treat structural validity, marginal statistics and dependence as
  separate tests. The [statistical evidence policy](https://fuzzy-technologies.com/PriceGenerator/en/reference/#validation)
  describes the criteria for stronger claims.

The default model supports controlled tests of OHLCV consumers and stress
scenarios. It has no order book, spread, execution model or exchange
calendar. Its output cannot establish forecast skill or strategy returns.

Browse the [Python API reference](https://fuzzy-technologies.com/PriceGenerator/api/2.3.311/en/)
for available imports and signatures.

[Русский](../ru/scenario-guide.md)
