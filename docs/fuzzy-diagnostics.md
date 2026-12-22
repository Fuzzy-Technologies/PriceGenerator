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

[Русский](site/content/ru/scenario-guide.md#стресс-рынка)
