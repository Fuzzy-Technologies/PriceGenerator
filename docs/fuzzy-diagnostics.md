---
layout: default
lang: en
title: "Experimental fuzzy market diagnostics"
---
# Experimental fuzzy market diagnostics

Install the optional scalar backend in a Python 3.13–3.15 environment.

```bash
python -m pip install '.[fuzzy]'
```

The extra pins FuzzyRoutines 2.1.0 and uses its scalar API. Generation and
replay work on Python 3.13–3.15 with the core installation.

## Market Stress on a chart

`Chart`, `DisplayChart` and the `pricegenerator chart` command include a Market
Stress pane in HTML when the extra is available. Hover a candle to see its time,
score and both observed ratios. The line uses the profile's 0–1 scale. Equal
inputs at or below their references give 0.25. Two ratios of at least 2 give
0.75. Higher values describe a more unusual combination of range and volume.

Run this example from the PriceGenerator 2.3 checkout.

```sh
python -m pip install '.[fuzzy]'
python -m pricegenerator generate --seed 42 --horizon 128 --start 2026-01-01T00:00:00Z --timeframe-seconds 3600 --output prices.csv
python -m pricegenerator chart prices.csv --output stress.html --no-view
```

Open `stress.html` locally. The same calculation is available for generated or
imported OHLCV in Python.

```python
from pricegenerator import ReadCSV
from pricegenerator.fuzzy_diagnostics import MarketStress

stress = MarketStress(ReadCSV("prices.csv"), observation_window=10, reference_window=50)
print(stress.tail())
```

Each result row carries the candle's original UTC timestamp. The observation
window includes the current closed candle and the previous 9. The reference is
the 50 earlier candles immediately before that observation window. The
volatility proxy is mean intrabar `high - low` and activity is mean `volume`.
Each observation mean is divided by its reference mean. Scheduled closures and
other time gaps keep their timestamps, and the two windows count only recorded
candles. Include only completed candles in an imported file.

The first 59 rows are unavailable with default windows. A zero reference or
nonfinite measurement leaves the affected ratio and the score unavailable at
that candle. A zero observation over a positive reference is a valid ratio of
zero. The browser draws unavailable scores as gaps and labels their status on
hover. The ratios remain unclipped in both the result and the tooltip.

The chart evaluates the same rule envelope in batches by integrating its
clipped triangles and subtracting their overlapping areas. The scalar
diagnostic below gives the complete FuzzyRoutines trace for any two inputs.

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

```python
from pricegenerator.fuzzy_diagnostics import DirectionalPressure

pressure = DirectionalPressure(ReadCSV("prices.csv"), observation_window=10)
print(pressure[["score", "path_efficiency", "body_balance"]].tail())
```

The [directional rule table and examples](directional-pressure-design.md)
show how the two inputs combine. Both series are embedded in the HTML for offline use.

[Compare both readings on the same candle](site/content/en/preview-2-3.md) · [Пример на русском](site/content/ru/preview-2-3.md)

### Timing example

On CPython 3.14.11 with NumPy 2.3.5, median times over five warmed calls on
`Generate(GenerationConfig(seed=42, horizon=100_000))` were 16.33 ms for
`MarketStress` and 19.80 ms for `DirectionalPressure`. Exporting the first
10,000 rows via `Chart(data.iloc[:10_000], "case.html", view=False)` with
both series took 135.04 ms. Generation and browser rendering are excluded.

## Scalar diagnosis

```python
import json

from pricegenerator.fuzzy_diagnostics import DiagnoseRegime

report = DiagnoseRegime(volatility_ratio=1.75, activity_ratio=1.75)
print(json.dumps(report.ToDict(), allow_nan=False, indent=2))
```

## Inputs and rule profile

Use dimensionless ratios from an observed window and positive reference levels.
One choice is the population standard deviation of consecutive log close
returns divided by reference volatility, and mean candle volume divided by
reference mean volume. Use consistent cadence and a reference available at the
observation time. Keep the source window, reference window and feature
definitions with your experiment. The scalar diagnostic receives the two
already computed ratios.

The `relative-market-stress-v1` profile evaluates both inputs on the closed
domain `[0, 2]`. For an evaluated coordinate `r`, the ordinary grade is
`1 - max(0, r - 1)` and the elevated grade is `max(0, r - 1)`. An observed
ratio above 2 evaluates at 2. The report retains the observed ratio and the
evaluated coordinate.

| Volatility | Activity | Consequent |
| ---------- | -------- | ---------- |
| Ordinary   | Ordinary | Calm       |
| Ordinary   | Elevated | Watch      |
| Elevated   | Ordinary | Watch      |
| Elevated   | Elevated | Stress     |

Each rule uses minimum conjunction and weight 1. The consequent terms are
triangles on `[0, 1]` with left, peak and right coordinates
`(0, 0.25, 0.5)`, `(0.25, 0.5, 0.75)` and `(0.5, 0.75, 1)`.
Mamdani clips each triangle at its firing strength, takes the pointwise maximum
and computes the aggregate centroid numerically. In the example, the rule
strengths are 0.25, 0.25, 0.25 and 0.75. Integrating the piecewise linear
envelope gives area 23/64 and first moment 27/128. Their ratio is 27/46,
approximately 0.58696.

The report includes the profile and engine versions, input grades, all rules,
and the centroid method. The score is a descriptive index for these fixed,
illustrative thresholds. Empirical calibration and holdout validation belong
to a separate evaluation of the profile. Changes to thresholds, rules or
inference policy require a new profile identifier. Diagnostic calls consume no
RNG and are separate from generation parameters, manifests and replay.

The [Bitstamp chronological holdout](evidence/reference-bitstamp-holdout.md)
shows the frozen profile's score distribution, clipping and full traces on
independently sourced hourly bars. The study uses a separate earlier window
for its reference levels and reports descriptive results.

## Unusual volume

`unusual-volume-median-v1` is an experimental Python diagnostic for individual
closed candles. The baseline is the median volume of the previous 51 recorded
candles. The context is the median of the previous three. Both exclude the
current bar. Sessions and other time gaps keep their original timestamps and
leave these windows counting recorded candles. Volume and both medians use the
source's volume unit, including fractional and zero values.

Let `v` be the current volume, `b` the baseline and `c` the context. The
result keeps `r = v / b`, the relative deviation `r - 1` and the previous
activity ratio `c / b`. The confirmation input is
`q = min(c / b, 3 * min(1, c / max(v, b)))`. An unusually large bar on an
already busy background can therefore be a **spike**. The labels use
`r < 2` for **ordinary**, `r >= 2` and `q < 2` for **spike**, and
`r >= 2` and `q >= 2` for **sustained**.
The last case requires a previous median at least twice the baseline and at
least two thirds of the current bar. As a new activity level fills the baseline,
its ratio approaches 1.

Ordinary membership is 1 at coordinates 0 to 1 and declines linearly
to 0 at 3. Elevated membership is its complement. Inference clips
`r` to 3 while retaining the original ratio and deviation. `q` is already
bounded by 3. The four weight-1 rules use min for conjunction and max for
aggregation. The ordinary, spike and sustained consequents have centers
0.25, 0.50 and 0.75. Each is a symmetric triangle of half-width 0.25. The
centroid uses the domain `[0, 1]`, with scores between 0.25 and 0.75. The
fuzzy score blends nearby cases while the status applies the explicit cutoff.

| Current volume | Confirmation | Consequent |
| -------------- | ------------ | ---------- |
| Ordinary       | Ordinary     | Ordinary   |
| Ordinary       | Elevated     | Ordinary   |
| Elevated       | Ordinary     | Spike      |
| Elevated       | Elevated     | Sustained  |

The first 51 bars have status `warm-up`. A zero denominator has status
`zero-reference`. A ratio outside binary64 has status `ratio-overflow`.
Those states have no score, and the original volumes and finite inputs remain
available. Zero volume with a positive baseline gives a ratio of 0. A constant
positive baseline is usable. A missing or invalid volume follows canonical
OHLCV validation.

```python
from pricegenerator import ReadCSV
from pricegenerator.volume_diagnostics import DiagnoseUnusualVolume, UnusualVolume

result = UnusualVolume(ReadCSV("prices.csv"))
print(result.tail())
trace = DiagnoseUnusualVolume(volume=2, reference_volume=1, prior_median_volume=1)
print(trace.ToDict())
```

In the scalar example, `r = 2` and `q = 1`. The ordinary and spike triangles are
both clipped at 0.5. Their upper envelope is symmetric about 0.375, so the
centroid is exactly 0.375. The batch path integrates the same piecewise
linear envelope and is checked against the public FuzzyRoutines scalar trace.

Market Stress uses a recent **mean** over ten bars against the **mean** of the
preceding 50, then combines activity and range. Its activity ratio still
reflects an earlier spike while that spike remains in the ten-bar window.
The individual-bar diagnostic compares only volume to a median baseline.
A range shock at an unchanged volume leaves its volume evidence and score
unchanged. The display axis does not enter the calculation.

In the Windows acceptance fixture from #295, the 3,982,858-count peak had a
baseline of 2,124 and a prior median of 5,732. The raw ratio was 1,875.17
and confirmation was 0.00432, so the diagnostic marked it as a spike with
a score of 0.50. The following bar returned to ordinary at 1.27 times its
median. Market Stress activity was still 130.27 times its mean reference,
since its ten-bar window still included the peak. The index combines relative
volume and confirmation. Use the raw ratio to compare the magnitudes of
individual bars.

When the optional backend provides at least one valid reading, the offline
HTML chart adds **Unusual volume** to the existing indicator controls.
Use Tab and Enter or click the button. The pane keeps the time window and
the current candle, displays the selected reading in both themes and exports
the active view to PNG. The tooltip keeps the observed volume in its source
unit and names the reason for an unavailable reading.

[Русский](site/content/ru/scenario-guide.md#стресс-рынка)
