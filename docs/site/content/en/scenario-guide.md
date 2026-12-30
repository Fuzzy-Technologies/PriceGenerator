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

### Unusual volume

The experimental Python profile compares each closed bar with the median
volume of the previous 51 bars. The median of the previous three helps
distinguish a spike from a sustained change. A sustained reading requires
recent elevated activity of comparable magnitude to the current bar. All
volume readings keep their source unit. This profile uses the optional fuzzy
extra.

```python
from pricegenerator import ReadCSV
from pricegenerator.volume_diagnostics import UnusualVolume

print(UnusualVolume(ReadCSV("prices.csv")).tail())
```

The first 51 bars and zero baselines have no score. The result retains
observed and reference volumes, the unclipped relative deviation, a status
and a score from 0.25 to 0.75. Price range and chart scaling leave this volume
diagnostic unchanged. [Rules and scalar trace](../../../fuzzy-diagnostics.md#unusual-volume).

On the offline HTML chart, select **Unusual volume** with Tab and Enter or
click it. The button appears when the optional backend has at least one
score to show. Hover a candle for the original volume, baseline and reason
for an unavailable score. **Export PNG** uses the active indicator.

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
