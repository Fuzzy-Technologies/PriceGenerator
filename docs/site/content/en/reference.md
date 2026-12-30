---
layout: default
lang: en
route: reference
title: "Working with candle data"
permalink: /en/reference/
redirect_from:
  - /docs/site/content/en/reference.html
---
# Working with candle data

## CSV and volume
{: #csv }

The header is `datetime,open,high,low,close,volume`. Timestamps are unique, increasing and in UTC. Give naive broker timestamps an explicit time zone when importing. High and low enclose both open and close. Validation checks the structure. Use `--timeframe-seconds 3600 --no-gaps` to require consecutive hourly bars.

The default model generates integer activity counts. An imported quantity keeps its source unit and can be fractional. To write generated counts in exactly the same textual format as the CLI, use `WriteCSV(candles, "candles.csv", volume_as_count=True)`.

Use `ReadCSVChunks` to read large files a batch at a time. This example requires consecutive hourly candles, including at the boundary between batches. Iterate to the end to validate the whole file.

```python
from pricegenerator.csv_streaming import ReadCSVChunks

for candles in ReadCSVChunks("hourly.csv", timeframe_seconds=3600, allow_gaps=False):
    print(len(candles))
```

## Charts and indicators
{: #charts }

A basic HTML chart shows candles and volume. Add `--analysis` to turn on indicator controls and an expandable statistical report. SMA 200 needs 200 candles. Bollinger bands show a rolling envelope, while Midpoint marks the middle of each candle’s high–low range. Close limits, the endpoint trend and Zig-Zag use later data when describing earlier bars. Treat these as retrospective overlays.

```sh
python -m pricegenerator chart candles.csv --analysis --output chart.html --view
```

Use the wheel or box zoom to inspect an interval. **Export PNG** saves the visible chart and overlays. Direct static export to PNG/JPEG needs `pricegenerator[export]`. A static export with `--analysis` includes the statistics under the plot. SVG and offline HTML work with the base installation.

### Price scale

**Price scale** controls the price pane independently of volume. **Linear** keeps prices proportional. **Compressed** keeps a linear middle and compresses both tails so ordinary candles stay visible alongside an extreme high, low or body. The caption and exported PNG identify the mode. Ticks, the crosshair and tooltip use the original price units.

With at least 20 visible candles, **Auto** compares the complete price range with the band from the 10th percentile of lows to the 90th percentile of highs. It compresses at eight times that width and returns to linear below four. A sustained move of three consecutive candle bodies beyond the same side of the band keeps the scale linear when the bodies are more than two band widths past the edge. Manual selections persist through navigation, theme and indicator changes, and **Reset view**.

### Volume scale

In offline HTML, **Volume scale** defaults to **Auto**. Select **Linear** for proportional bar heights or **Logarithmic** to see ordinary bars alongside a spike. The volume pane and exported PNG show the active scale. A manual choice stays active after zooming, panning, changing the theme or indicators, and resetting the view.

Auto compares the largest positive volume in the visible window with the 90th percentile of positive volumes. It switches to logarithmic at a ratio of 20 or more, and returns to linear below 10 or when fewer than 10 positive bars are visible. The logarithmic transform leaves zero at zero. Hover over a candle to see its original volume, including fractional values. The CSV and the data embedded in HTML keep the original units and values.

### One million candles at two scales

An offline study uses up to 1,000 buckets per view. Each bucket preserves the first open, highest high, lowest low, final close and sum of whole activity counts. Its SMA 20 is the last source reading, including warmup gaps. Zooming to 250 candles restores the original samples.

On Linux with AMD EPYC 9V74, a 1,280 × 720 ECharts Canvas redraw took a median 80.32 ms for the overview and 32.41 ms for the zoom across five measured passes after warmup. These times include aggregation, option replacement and raster flush in Node. Browser loading and gestures are outside the measurement. The packed source took 56 MB and Node peak RSS reached 374 MB. The terminal HTML limit stays at 25,000 candles.

[Measurements and versions](https://fuzzy-technologies.com/PriceGenerator/docs/evidence/multiscale-study.json) · Reproduce from a development checkout with Node 24.

```sh
npm ci --ignore-scripts --prefix tools/chart_runtime
python -m tools.multiscale_study
node --test tests/javascript/test_multiscale_study.cjs
```

## Distribution and drawdown
{: #analysis }

`python -m pricegenerator analyze candles.csv --output stats.json` reports candle direction, returns, volume, tails and dependence. Drawdown based on closes measures the fall from a previous closing high to a later close. Strategy drawdown depends on positions and execution costs. Undefined estimates include the reason.

## Model assumptions
{: #model }

Drift and volatility apply per candle. A change from minutes to hours changes the clock spacing. Choose movement parameters for the new interval. The generator provides candle boundaries and a whole synthetic activity count. Exchange holidays, spread, intrabar ticks and order execution require separate inputs. Read [how candles and volume are generated](https://fuzzy-technologies.com/PriceGenerator/en/scenario-guide/).

## Research options
{: #research }

The Python calibration API fits selected training moments and can score a later window. Its restricted continuous-volume fit holds activity constant. The optional fuzzy diagnostic on CPython 3.13–3.15 summarizes volatility and activity in a separate score. The diagnostic does not feed back into the price generator. [Read the BTC/USD results](https://fuzzy-technologies.com/PriceGenerator/en/experiments/#bitstamp).

## Source and verification
{: #development }

Browse the [Python API reference for PriceGenerator 2.3.311](https://fuzzy-technologies.com/PriceGenerator/api/2.3.311/en/). Each entry gives the calling signature and explains the inputs, the result and any market conventions that affect interpretation. For example, [RunEnsemble](https://fuzzy-technologies.com/PriceGenerator/api/2.3.311/en/monte-carlo/#monte_carlo.RunEnsemble) describes how closing prices are combined across simulated paths. [Migrate an existing script](https://fuzzy-technologies.com/PriceGenerator/en/migration/).


## Validation and release checks
{: #validation }
Check the CSV structure, distributions and time dependence separately. Agreement on volatility alone does not establish agreement on volume or the clustering of big moves. Choose tolerances on earlier data and evaluate a later period. Keep the seed, manifest and data fingerprint.

## Packaging and installation
{: #packaging }
The project builds a wheel and a source distribution and verifies clean installs before the approved PyPI publication. The release tag records the source commit. Use `python -m pip install pricegenerator==2.3.311` for offline HTML and SVG. For direct PNG and JPEG export, install `"pricegenerator[export]==2.3.311"`.

[Русский](../ru/reference.md)
