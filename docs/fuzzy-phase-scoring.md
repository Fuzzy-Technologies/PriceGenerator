# Fuzzy phase scoring

Scenario generation accepts its ordinary configuration independently from the
optional phase targets. With `pricegenerator[fuzzy]` installed, use
`pricegenerator.scenarios.fuzzy_targets.PhaseTargets` for a versioned target
file and `ScoreScenario` to assess canonical OHLCV against it. The scorer does
not modify inputs or draw random numbers.

## Profile bands and windows

Market Stress measures range and activity relative to their preceding
baselines. The declared index is in [0, 1]. The existing profile reaches
0.25–0.75 and saturates when both input ratios reach or exceed 2. Bulls/Bears
uses the balance of close-to-close and body moves. Its declared scale is
[−1, 1], with reachable centers from −0.75 to +0.75. An upward and a downward
path can have the same high stress. A target outside a reachable band can
still be declared in score units and will register a miss when assessed.

Each target selects a phase and a half-open interval of bar offsets relative
to that phase. A mean-band target compares the arithmetic mean of the
eligible profile values with its inclusive band, expanded by its tolerance.
The signed residual gives the distance below or above the expanded band.
Positive weights combine the absolute residuals only when all requested
windows are assessable. A rising-stress phase can declare successive explicit
level bands at increasing offsets.

Both profiles keep their original windows and can use earlier closed bars as
context across phase boundaries and scheduled closures. Only values inside
the target interval count toward its result. With `as_of` supplied, the
scorer includes a candle only when its scheduled start plus one timeframe is
at or before that cutoff. Without a cutoff the caller declares the supplied
prefix closed. Internal holes fail the scenario clock check. Unobserved
closed suffixes, unclosed windows and insufficient eligible support remain
unassessable. The report distinguishes warm-up, zero reference baselines,
nonfinite measurements, missing candles and unclosed bars.

Linguistic prevalence, duration and ordered transitions require the pending
FuzzyRoutines temporal APIs. The target operations `prevalence`, `duration`
and `ordered_transition` currently report unassessable. No temporal
substitute or aggregate success is computed for those requests.
