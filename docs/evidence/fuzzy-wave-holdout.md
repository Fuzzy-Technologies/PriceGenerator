# Synthetic fuzzy wave holdout

**Decision: defer use of the tuned scenario and exposure of tuning controls.**
The selected plan improved the requested fuzzy bands on every held-out seed,
while increasing drawdown on every seed and worsening mean recovery.

The [evaluation protocol](fuzzy-holdout-protocol-v1.json) and
[driver](measure_fuzzy_holdout.py) were frozen locally as `1bc72f0` before measurement.
The [archived protocol](https://github.com/Fuzzy-Technologies/PriceGenerator/commit/83e147dde5797c8b54544b8589a6b9728fcb6311) has the same source tree.
The baseline was a hand-authored sequence of five phases. Tuning tested three
explicit bounded proposals on seeds `0, 1, 2, 3`. Mean fuzzy residuals were
`0.05320` for the baseline, `0.04169` for balanced, `0.02292` for
strong-direction and `0.03624` for lower-risk. All 16 trials were assessed.
The winner was frozen as an ordinary seed-0 scenario with plan fingerprint
`8e62c42d75810fef6c8e2915dfb374c50e1f69b5fa9a2d9b337f035c92bbfb2d`.
Substituting unused held-out seeds `901–912` left the entire tuning trace and
selected plan identical. Neither partition was generated during selection.

## Matched holdout results

Each value is selected minus baseline on the same seed. Lower fuzzy residuals
are better. Drawdown differences are in percentage points and recovery
in fractions of the loss from the pre-recovery peak to its subsequent trough.

| Seed | Fuzzy residual Δ | Drawdown Δ (pp) | Recovery fraction Δ | Conflict with fuzzy improvement |
| ---: | ---------------: | --------------: | ------------------: | ------------------------------- |
| 101  | −0.02310         | +19.73          | −0.237              | Drawdown and recovery           |
| 102  | −0.00841         | +18.34          | −0.044              | Drawdown                        |
| 103  | −0.03870         | +18.34          | −0.193              | Drawdown and recovery           |
| 104  | −0.01075         | +21.90          | −0.116              | Drawdown and recovery           |
| 105  | −0.02194         | +20.07          | −0.265              | Drawdown and recovery           |
| 106  | −0.03412         | +18.33          | +0.238              | Drawdown                        |
| 107  | −0.04817         | +21.48          | −0.912              | Drawdown and recovery           |
| 108  | −0.04343         | +18.00          | −0.411              | Drawdown and recovery           |
| 109  | −0.02002         | +18.17          | −0.025              | Drawdown                        |
| 110  | −0.03453         | +19.91          | −0.191              | Drawdown and recovery           |
| 111  | −0.02876         | +19.94          | −0.410              | Drawdown and recovery           |
| 112  | −0.03627         | +18.22          | +0.055              | Drawdown                        |

| Outcome               | Mean paired Δ | Paired bootstrap 95% interval | Preregistered gate |
| --------------------- | ------------: | ----------------------------- | ------------------ |
| Fuzzy residual        | −0.02902      | [−0.03565, −0.02227]          | Pass               |
| Maximum drawdown (pp) | +19.37        | [+18.69, +20.14]              | Fail, limit +2 pp  |
| Recovery fraction     | −0.2094       | [−0.3739, −0.0727]            | Fail, limit −0.10  |

Coverage was 12/12 fully assessed pairs. Both plans had negative sell-off and
positive recovery returns on 12/12 paths. No generation or scoring failed.
The first phase has no preceding volume baseline, leaving its volume ratio
unavailable on all paths. The intervals estimate variation of the paired mean
across these synthetic seeds. The raw report separately records the observed
5th, 50th and 95th percentiles and counts for each metric.

| Phase         | Mean fuzzy Δ | Mean log return Δ | Mean drawdown Δ (pp) | Mean realized volatility Δ | Mean volume ratio Δ |
| ------------- | -----------: | ----------------: | -------------------: | -------------------------: | ------------------: |
| Calm          | 0            | 0                 | 0                    | 0                          | Unavailable         |
| Rising stress | −0.04086     | −0.00708          | +3.02                | +0.02775                   | +1.34929            |
| Sell-off      | −0.09160     | −0.25200          | +18.20               | +0.03048                   | −0.55316            |
| Consolidation | 0            | 0                 | 0                    | 0                          | −0.05314            |
| Recovery      | −0.01262     | +0.15000          | −0.88                | +0.01814                   | +0.15895            |

The impossible stress band `[0.90, 0.95]` missed on all 24 paths with full
coverage. Both sell-off shocks scored at the `0.75` profile ceiling on all 12
pairs. The stronger shock produced 3.99–4.01× the weaker shock's volume ratio
and 2.48–2.53× its realized volatility. The fuzzy score therefore hides
material differences in this stress range. This study measures compliance
with an authored synthetic goal. It provides no historical validation or
predictive evidence.

## Reproduction

Run from the root of a source snapshot that includes the scenario and scorer
implementations, with `pricegenerator[fuzzy]` installed. Use a fresh directory
outside that snapshot.

```bash
python docs/evidence/measure_fuzzy_holdout.py freeze "$EVIDENCE_DIR"
python docs/evidence/measure_fuzzy_holdout.py evaluate "$EVIDENCE_DIR"
```

The first command writes the protocol copy, `selection.json`, and
`selected.json`. The second verifies those inputs and writes `holdout.json`,
`selected-manifest.json`, and `selected.csv`. The raw reports include every
trial, phase, window, seed, eligibility count, failed gate and stress check.
File fingerprints from the original pair of runs are listed below. Timing and
allocation fields vary across runs.

| Original report                  | SHA-256                                                            |
| -------------------------------- | ------------------------------------------------------------------ |
| `fuzzy-holdout-protocol-v1.json` | `3bfd44090b095a5c06c1506ea84e7880fb1763fce89b7937b429f6b309539a0d` |
| `selection.json`                 | `72dfefc7d853424117de7f15214321390c255abf6aed6686dc839d7a299dfdc7` |
| `selected.json`                  | `16650704653bc0338cdccc383e3359545f7923dfb2a74630835600f033bb1d23` |
| `holdout.json`                   | `4ac2e284dc93d15c8d98cddd6af3bddb9da57572a6796841a6bd5b8672254290` |

The run used CPython 3.14.11, PriceGenerator 2.4.0.dev0, FuzzyRoutines 2.1.0,
NumPy 2.3.5 and pandas 2.3.3. The first selection took 3.32 s and the repeat
with substituted seeds brought selection and isolation to 5.99 s. The
holdout and both stress checks took 12.39 s, before portable export.
`tracemalloc` recorded peaks of 3.27 MB during selection and isolation and
2.87 MB during evaluation. These values cover tracked Python allocations.
