# Offline downstream dependency contract

[Русская версия](downstream-contract-ru.md)

PriceGenerator owns scenario validation, synthetic generation, and replay.
Its optional `fuzzy` extra adapts the public FuzzyRoutines scalar API for
scoring. FuzzyRoutines supports standalone use. TKSBrokerAPI depends on both
libraries, and applications that use TKSBrokerAPI remain downstream. The
libraries have independent release schedules.

## Installed checks

| Environment                           | Installed distributions                                                           | Observed result                                                                                                                            |
| ------------------------------------- | --------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| PriceGenerator core                   | PriceGenerator `2.4.0.dev0`, NumPy `2.3.5`, pandas `2.3.3`                        | Generates two canonical candles and replays a tuned portable scenario. An explicit fuzzy scoring request asks for `pricegenerator[fuzzy]`. |
| FuzzyRoutines standalone              | FuzzyRoutines `2.1.0`                                                             | Computes a triangle membership example through its public API. PriceGenerator is absent.                                                   |
| PriceGenerator with its `fuzzy` extra | PriceGenerator `2.4.0.dev0`, FuzzyRoutines `2.1.0`, NumPy `2.3.5`, pandas `2.3.3` | Scores a synthetic scenario with the real backend and exports an ordinary portable scenario and replay manifest.                           |

All rows use CPython `3.14.11` on Linux x86-64 and pass `pip check`. The wheel
metadata lists FuzzyRoutines only under the `fuzzy` extra, and FuzzyRoutines
contains no PriceGenerator requirement. Neither library depends on TKSBrokerAPI.

The joint row resolved the requirements shared with TKSBrokerAPI revision
[`092d4fa`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/092d4fa028478f2cd4348372bcc7b59eeb5bca05/requirements.txt)
using the candidate wheel and prerelease resolution. That revision requires
`PriceGenerator >=2.2.1,<3`, `FuzzyRoutines >=2.1.0,<3` and Python `>=3.14`.
The shared NumPy, pandas and python-dateutil requirements resolved to `2.3.5`,
`2.3.3` and `2.9.0.post0`. A fourth isolated environment also resolved and
installed the revision's full dependency list, passed `pip check` and ran
the same public-API fixture. The complete solve used SciPy `1.18.1`, Numba
`0.68.1` and llvmlite `0.50.0`. Python 3.13 falls outside that TKSBrokerAPI revision's
supported range. For fuzzy scoring the PriceGenerator adapter currently pins
FuzzyRoutines `2.1.0`, so later versions allowed by the broker requirement are
outside the verified adapter contract.

The local consumer fixture reads the canonical columns in order
`datetime, open, high, low, close, volume`. It checks hourly UTC bar starts,
prices of `110` and `99` from a starting synthetic price of `100`, and preserves
volume as synthetic activity units, including fractional values on waves.
Timestamp conversion to epoch nanoseconds and consumer field mapping are in the
fixture. The fixture sends rows to an in-memory sink. The tuned scenario
replays byte-for-byte in the core-only environment under a different chunk
size. These checks cover installation, API compatibility and local data
exchange. Broker startup, instruments, lots, orders and network calls are
outside the exercise.

## Reproduction

Use a wheelhouse with the core dependencies, the genuine FuzzyRoutines wheel
and a PriceGenerator wheel built from the integrated scenario implementation.
Set `PG_WHEEL` to the absolute PriceGenerator wheel path and `WHEELHOUSE` to
the wheel directory. Obtain the revision's linked `requirements.txt` separately
and save it as `tks-requirements.txt`. Run from the repository root with three
fresh CPython 3.14 virtual environments.

```bash
fixture="$PWD/tests/fuzzy_dependency_acceptance.py"
smoke=$(mktemp -d)
python3.14 -m venv "$smoke/core" "$smoke/standalone" "$smoke/fuzzy"
sed -nE '/^(PriceGenerator|FuzzyRoutines|numpy|pandas|python-dateutil) /p' \
  tks-requirements.txt > "$smoke/tks-shared.txt"

"$smoke/core/bin/python" -m pip install --no-index --find-links "$WHEELHOUSE" "$PG_WHEEL"
"$smoke/standalone/bin/python" -m pip install --no-index --find-links "$WHEELHOUSE" 'FuzzyRoutines==2.1.0'
"$smoke/fuzzy/bin/python" -m pip install --no-index --find-links "$WHEELHOUSE" --pre \
  -r "$smoke/tks-shared.txt" "pricegenerator[fuzzy] @ file://$PG_WHEEL"

for environment in core standalone fuzzy; do
  "$smoke/$environment/bin/python" -m pip check
done
"$smoke/standalone/bin/python" -I "$fixture" standalone "$smoke/standalone-output"
"$smoke/fuzzy/bin/python" -I "$fixture" fuzzy "$smoke/portable"
"$smoke/core/bin/python" -I "$fixture" core "$smoke/replay" --source "$smoke/portable"
```

To repeat the full solve, prepare a wheelhouse with all of the pinned revision's
requirements and explicitly select the candidate PriceGenerator wheel. Run the
same `fuzzy` fixture with that environment after installing the requirements.

```bash
python3.14 -m venv "$smoke/joint"
"$smoke/joint/bin/python" -m pip install --no-index --find-links "$WHEELHOUSE" \
  -r tks-requirements.txt "pricegenerator[fuzzy] @ file://$PG_WHEEL"
"$smoke/joint/bin/python" -m pip check
"$smoke/joint/bin/python" -I "$fixture" fuzzy "$smoke/portable-joint"
```

Related decisions
[ADR-0002](adr/0002-canonical-ohlcv-market-data-contract.md),
[ADR-0006](adr/0006-core-vs-optional-analysis-rendering-dependencies.md),
[ADR-0008](adr/0008-packaging-and-release-strategy.md), and
[ADR-0010](adr/0010-modern-only-public-api.md).
