# Offline synthetic basket experiment

[Русская версия](basket-research-ru.md)

Basket v1 is an experimental portfolio fixture. Run from the checkout in the
[locked development environment](development.md).

```bash
python -m tools.basket_experiment --output basket-evidence
python tools/validate.py tests/test_basket.py tests/test_basket_replay.py
```

The output path must be a new directory. Its control, stress, neutral and
stress-replay bundles each contain three canonical OHLCV CSV files and a
versioned `basket-manifest.json`. Use the artifact map to associate filenames
with instrument IDs. Join on exact UTC timestamps. The manifest includes the
resolved schedule, model and parameters, runtime, RNG stream names and seeds,
and digests for configuration, CSV bytes and canonical OHLCV. Exact replay
uses the recorded runtime. A modified event defines a separate run.

The explicit synthetic calendar has one hourly candle per weekday. The
instrument IDs POSITIVE, NEGATIVE and ZERO have signed factor loadings +0.8,
−0.6 and 0. One-bar close-to-close log returns have population correlations
−0.48, 0 and 0 before shocks. Factor products constrain the feasible patterns.
A market shock shifts the common factor on bars 512–514. A separate event
adds 0.08 log-return units to ZERO on bar 1536. The neutral control sets both
event shifts to zero and preserves every candle. Ordinals start at zero.

The report compares Pearson correlations on 2,048 shared intervals per
seed for the eight preregistered seeds from `FiveYearDailyProtocol()`. It
records control and stress outcomes, empirical 5th/50th/95th percentiles
across seeds, signed marginal shifts in mean, population standard deviation
and tail quantiles, plus any failures. The preregistered control correlation
error budget is 0.075 per pair and seed. Reported ranges describe seed
variation for this design. Missing shared bars and zero realized variance
are errors.

The CPython 3.14.11 run completed without check failures. Control medians
were −0.4741 for NEGATIVE/POSITIVE, −0.0068 for NEGATIVE/ZERO and 0.0034 for
POSITIVE/ZERO. Stress medians were −0.4810, −0.0100 and 0.0075. The largest
absolute control error was 0.0495. Across seeds and assets, the largest
absolute shifts in mean, population standard deviation and either tail
quantile were 0.000060, 0.000219 and 0.000969 log-return units.

The example generates 196,704 candles across control, market-only, stress
and neutral trials and writes about 3.2 MiB of seed-zero artifacts. The local
run took about 87 seconds. Generation streams one chunk per instrument.
Reading, replay verification and the
research comparison load complete files or samples into memory. Inputs
require at least three distinct IDs, positive prices and volatilities, finite
parameters, loadings in [−1, 1], a supported UTC calendar and events within
the shared horizon.

**Recommendation.** Iterate with separately frozen horizons, event
magnitudes and non-Gaussian tails. This fixture uses Gaussian innovations,
constant volumes and fixed relative wick widths. Its inputs and artifacts
contain synthetic market data only.
