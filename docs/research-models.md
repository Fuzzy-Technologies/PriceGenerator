# Model evidence, moment profiles and stress scenarios

These APIs implement the research workflows for Tasks #57, #59 and #81–#86.
All three modern models remain **experimental**. Metric tolerances are scoped
to a declared fixture and selected statistic. They do not establish general
market realism or forecast skill. Archived 1.x characterization remains in
`docs/baseline` and `docs/benchmarks`; it is evidence, never an executable model
choice in the v2 runtime.

## Reproduce the evidence

Use the locked modern environment, from the checkout root:

```bash
python -m tools.evaluate_models --output docs/evidence/research-v2.json
python -m pytest -q tests/test_research_models.py tests/test_calibration_evaluation.py
```

The committed report uses a generated training fixture with known parameters,
and a separate synthetic holdout with deliberately changed drift and volume.
It records complete inputs, fingerprints, selected independent training/evaluation
diagnostics, absolute tolerances and model manifests. Add `--full-analysis` to
include every analysis distribution and raw observation vector. The expected
held-out mismatch demonstrates that evaluation does not silently refit the
holdout. It does not demonstrate accuracy against real market data. No market
data is downloaded and no historical runtime is loaded by this command.

## Explicit profile contract

```python
from pricegenerator.calibration import ChronologicalSplit, ExtractProfile, Calibrate
from pricegenerator.config import GenerationConfig
from pricegenerator.generation import Generate
from pricegenerator.scenario import CreateManifest

training, holdout = ChronologicalSplit(reference, holdout_fraction=.25)
profile = ExtractProfile(training)
config = profile.ToConfig(GenerationConfig(model=profile.model, seed=12, horizon=200))
data = Generate(config)
manifest = CreateManifest(config, data, metadata=profile.ManifestMetadata())
report = Calibrate(training, holdout, tolerances={"log_return_mean": .005})
```

`Profile.ToDict` / `Profile.FromDict` form a strict, versioned schema, including
the canonical source fingerprint, source window, regular timeframe, row count,
estimator and explicit training-only semantics. `Profile.Reference()` hashes
the entire profile; `ManifestMetadata()` records that reference, all fitted
values, fixed restrictions and unidentified parameters. The generation config
still contains every numerical input, so replay needs no opaque fitted state.

The estimator fits only candle-body log-return mean (drift), population standard
deviation (volatility), and arithmetic mean volume (volume base). Candle bodies
exclude price gaps between bars. The fitted submodel fixes regime scale to one,
shock/outlier probabilities to zero and volume noise, coupling and persistence
to zero. Wick scale, price/volume bounds and other unestimated base inputs stay
explicit assumptions. Bounds can change generated moments; calibration does
not compensate for their effect. The default fit uses continuous `regime_v2` so a fractional asset volume can
be represented. Use a `regime_v3` base for a count fit. Count conversion can
round the fitted mean at generation. Zero mean volume is rejected.

This is an observable-moment fit under neutral restrictions, **not** an estimate
of regime transitions, shock probabilities, wick tails or volume dynamics.
Non-Gaussian body moments are summarized, not fully reproduced. Source gaps in
time are rejected. Profiles can describe subsecond data, but generation-based
calibration currently requires whole-second timeframes and microsecond-aligned
starting timestamps. Unsupported timeframe precision fails explicitly instead
of rounding provenance. Training must strictly
precede holdout, neither window may have fewer than three rows, and both must
use the same timeframe. Holdout data changes only diagnostics, its explicit
starting price and output time window; it never updates the fitted parameters.
The distinct training and evaluation seeds and manifests are in the report.

## Comparison and uncertainty

`Compare(reference, synthetic, tolerances=...)` independently analyzes each
frame and reports seven predefined metrics: log-return mean and standard
deviation, mean body fraction and volume, squared-return lag-one ACF,
volume/absolute-return correlation and maximum drawdown. Full distribution,
tail and temporal analyses remain in both independent reports. Each selected
metric reports its signed difference and absolute tolerance decision.
Undefined statistics retain analysis reasons and cannot pass a gate. Metrics
without a supplied tolerance receive no acceptance decision. There is no
aggregate score that hides failures or claims universal acceptance.

`BootstrapMeanInterval(values, seed=..., block_length=..., ...)` computes a
seeded percentile interval for the sample mean with non-circular overlapping
moving blocks. The final block is truncated to the observation count. Length
one assumes IID observations; larger blocks retain dependence only within
blocks. The report records observation count, confidence, resample count,
block length, seed and method. The interval is an approximate diagnostic, not
a finite-sample coverage guarantee. A full-length block produces the same
mean on every draw. Choosing a block length or a tolerance using holdout
results compromises evaluation independence; this utility does not automate
that choice. Independent-event proportion intervals live in `analysis.py`.

## Extended scenarios

```python
from pricegenerator.extended_models import (
    Bootstrap, BootstrapConfig, Scripted, ScriptedConfig, ScriptStep,
    CreateBootstrapManifest, ReplayBootstrap,
    CreateScriptedManifest, ReplayScripted,
)

sample = Bootstrap(reference, BootstrapConfig(seed=0, count=500, block_length=8))
manifest = CreateBootstrapManifest(reference, BootstrapConfig(seed=0, count=500, block_length=8), sample)
replayed = ReplayBootstrap(manifest, reference)

config = ScriptedConfig(count=100, drift=.001, steps=(
    ScriptStep(30, log_jump=-.2, drift=-.005, volume=5000),
    ScriptStep(60, drift=.002, volume=1000),
))
stress = Scripted(config)
stress_manifest = CreateScriptedManifest(config, stress)
```

Both functions return the same canonical OHLCV DataFrame shape as `Generate`.
They have independent immutable configurations and serializable replay
manifests. They are separate from the default `regime_v3` count model.

Replay accepts schema version 1 manifests for `bootstrap_v1` and `scripted_v1`
from the running library version and from PriceGenerator 2.2.1. The Python
functions require matching runtime metadata. The CLI's
`replay --allow-environment-change` verifies portability and still requires the
exact output fingerprint and, for bootstrap, the original source fingerprint.

The seeded empirical model samples source price gap, candle body, upper/lower
relative wick geometry and volume **jointly**. Blocks preserve their source
order without wrapping. The first reference row is excluded because its
previous close is unknown. Timestamp gaps are rejected; source price gaps are
sampled as part of geometry. Output timestamps follow the caller's regular
UTC cadence; session calendars are not inferred. Initial price rebases the
path. Blocks can break dependence at joins and cannot invent new empirical
tail geometry. The identical reference is required at replay and its digest
is checked, along with model, RNG, library/NumPy version and output digest.

The scripted model uses no RNG. A step's `log_jump` changes that bar's opening
price once; `drift` changes its and subsequent bars' body log return; `volume`
changes its and subsequent bars' volume. Unspecified settings persist. Steps
must have unique ascending indices inside the horizon. Relative wicks are
explicit and never invert OHLC. There is no endpoint target. Overflow or
nonpositive/nonfinite outputs fail instead of being clipped silently. Such
events have designed stress meaning, not an estimated market probability.

`registry.ListModels()` provides each model's version, RNG, supported model
parameters, suitable use cases, limitations, required evidence and current
experimental status. Core schema, time, bound, event-order and replay tests
are engineering admission checks. Stable statistical admission still needs a
declared use case, predeclared independent data windows, source licenses and
provenance, sample-size/dependence reasoning, tail/dependence checks and
review of failed metrics. These workflows provide those evidence surfaces;
they do not treat a familiar model name or a passing synthetic fixture as
scientific validation.

## Decision on correlated returns for 2.4

**Keep both modes experimental.** The pair experiment supports continued
basket research. Neither experiment establishes a supported generator or a
promised sample correlation. Both measure Pearson correlation of consecutive
close-to-close log returns with both UTC endpoints matched. On a missing
session, only five of seven source intervals and six target intervals matched.
Flat inputs cannot establish correlation.

The frozen eight seeds in `FiveYearDailyProtocol()` each used 2,048 synthetic
intervals. The ranges below are empirical fifth and 95th percentiles over
seeds. They describe path variation on one design.

| Experiment      | Target | Median  | Range              | Maximum absolute error |
| --------------- | -----: | ------: | -----------------: | ---------------------: |
| Fixed reference | 0.70   | 0.6986  | 0.6818 to 0.7128   | 0.0208                 |
| Joint pair      | −0.65  | −0.6439 | −0.6515 to −0.6332 | 0.0172                 |
| Joint pair      | 0      | 0.0123  | −0.0111 to 0.0496  | 0.0562                 |
| Joint pair      | 0.70   | 0.7069  | 0.6877 to 0.7160   | 0.0169                 |

The error column rounds up to four decimal places.

**Fixed reference (#284).** Keep this as a conditional experiment. The
first path is observed, so exclude these runs from independent evaluation.
The reference uses PCG64 seed 284, Gaussian increments with mean 0.0001 and
standard deviation 0.01, and initial close 100. Maximum absolute shifts in
mean and population standard deviation were below 0.000235 and 0.000116.
Exact replay requires the same history bytes, schedules, protocol, environment
and generated path digests. Revisit after a frozen independent study of
heavy tails, calendar gaps and error across history lengths.

**Joint pair (#286).** Continue to three instruments under #309. The two
Gaussian series used IDs SYNTH-A and SYNTH-B, means 0.0003 and −0.0002,
and standard deviations 0.012 and 0.018. Maximum absolute shifts in mean,
population standard deviation and return quantiles stayed below 0.000752,
0.000637 and 0.002230. Caller order preserved all eight exact replays for
each target. Replay binds the sorted instrument identities, factor and
residual stream versions, calendar union, protocol, environment and digests.
A changed schedule requires a new experiment. Before considering wider use,
freeze error budgets for varied horizons, test marginal tails with non-Gaussian
innovations, and verify exact OHLCV replay under common and isolated shocks.

After combining both experiments, run
`python tools/validate.py tests/test_conditional_returns.py tests/test_joint_returns.py`
for the alignment, degeneracy and replay controls. The measurements and
source revisions are recorded in [#369](https://github.com/Fuzzy-Technologies/PriceGenerator/pull/369)
and [#372](https://github.com/Fuzzy-Technologies/PriceGenerator/pull/372).
