# Bounded fuzzy wave trials

`pricegenerator.scenarios.fuzzy_trials.RunTuningExperiment` evaluates an
ordinary stochastic wave baseline and explicitly supplied `ControlChange`
proposals. Each proposal is a set of absolute control values applied to the
original baseline. Unlock controls with inclusive `ControlBound` intervals
that contain the baseline values. Eligible controls include phase drift,
volatility and volume activity parameters.

Every trial uses the same generation seed, instrument, phase lengths,
calendar, events and model. The same keyed innovations drive each trajectory.
The runner evaluates proposals in the supplied order and keeps the first
eligible result on a tie. The budget counts the baseline and every attempted
proposal, including validation failures. A zero objective ends the run.
Cancelled or unassessable trials cannot become the selection. The report
includes the plan and output digests, original settings, bounds, trial scores,
rejections and stop reason. Use the ordinary scenario export API to write the
selected spec and its replay manifest.

Automatic sampled hits and nearest-input suggestions require the pending
FuzzyRoutines #557 and #559 APIs. With no supplied proposals, an unmet baseline
reports `proposal_api_unavailable`. Results describe the evaluated scenario
changes and do not resolve feasibility for any unmeasured change.

## Measured example

This example uses one 32-bar phase, seed 0, per-bar log drift −0.01 and
volatility 0.001. The pressure target is [0.90, 0.95] for bars 2–32, with
one-bar observation and reference windows. The drift is unlocked in
[−0.02, 0.02]. The supplied alternatives are +0.01 and +0.015. Run with
`trial_budget=3` and `chunk_size=4`.

On Linux x86-64 with CPython 3.14.11 and FuzzyRoutines 2.1.0, this run took
0.69 s and peaked at 2,512,252 bytes of Python allocations measured by
`tracemalloc` after imports. The baseline objective was 1.65. Both proposals
scored 0.15, so the first was retained. The test suite verifies that the
selected plan, trial order and output fingerprints agree at chunk sizes 1,
37, 48 and 10,000.
