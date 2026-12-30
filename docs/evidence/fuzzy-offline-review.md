# Review a fuzzy wave experiment offline

[Русская версия](fuzzy-offline-review-ru.md)

The [independent holdout](fuzzy-wave-holdout.md) deferred use of its candidate.
Compared with the authored baseline, the selected candidate reduced fuzzy
residual on every held-out seed while worsening mean maximum drawdown by
19.37 percentage points and mean recovery by 0.2094. Its two failed gates keep
experiment controls out of the PriceGenerator CLI and Workbench at both
80 × 24 and 120 × 32. Ordinary authored and fitted scenarios remain editable
and use the existing preset, export and replay commands.

The offline reviewer reads the evidence files from the original experiment,
regenerates the matched candle paths, verifies their fingerprints and
recalculates the price and volume metrics. It checks the saved fuzzy
observations against the frozen target bands and recomputes their weighted
objectives. Fuzzy inference runs when the experiment produces those observations.
The reviewer checks the preregistered decision and prints a detached comparison
with candidate edits, coverage, missed or unavailable windows by phase, and
failed gates. On the example from calm through recovery, the candidate still
missed two calm windows, eleven rising-stress windows, thirteen sell-off
windows and three consolidation windows across twelve paths. The review shows
those misses even though all windows had coverage.

Use the evidence directory from the two commands in the
[reproduction steps](fuzzy-wave-holdout.md#reproduction). Run the review with
an integrated PriceGenerator core installation. The existing draft is optional.

```bash
python docs/evidence/review_fuzzy_holdout.py "$EVIDENCE_DIR" \
  --draft "$DRAFT_JSON" --verify-rejections
```

A different draft is reported without modification. The command prints to
standard output and leaves the draft, experiment records and existing files
in place. The regression check exercises the actual deferral and rejects
altered protocol or preset bytes, a switched baseline, an omitted holdout
path, inconsistent path metrics or fuzzy objectives and a conflicting decision.
There is no apply or publish action.

The portable scenario and run manifest in the evidence directory are for
research reproduction. The [installed dependency check](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/306)
verifies ordinary replay with the core package, where the tuning evidence is
separate from the generation inputs.
