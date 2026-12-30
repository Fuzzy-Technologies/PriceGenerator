---
layout: default
lang: en
route: migration
title: "Migrate to PriceGenerator 2.1"
permalink: /en/migration/
redirect_from:
  - /docs/site/content/en/migrate-to-2-1.html
---
# Migrate to PriceGenerator 2.1

| Version  | Role                                                                                  |
| -------- | ------------------------------------------------------------------------------------- |
| `1.4.93` | Historical PyPI release and starting point for 1.x migrations.                        |
| `v2.0.0` | GitHub test tag for the modern runtime at `83b1b75a99be06947a93314d6c2509a257ed6b3e`. |
| `2.1.0`  | GitHub pre-release with Monte Carlo, optional fuzzy diagnostics, and faster exports.  |

## Wave notation in the 2.4 preview

The [wave editor examples](scenario-guide.md#wave-editor) use the explicit `--waves` option. Replace `/:50,\:100,-:150` with `up:50,down:100,sideways:150` for easier quoting. The aliases `u`, `d`, `n` and `no` still work. In PowerShell and POSIX shells pass the short spelling in single quotes. Use double quotes in cmd.exe. In Git Bash, set `MSYS2_ARG_CONV_EXCL='*'` for that command to avoid path conversion.

A 2.3 preset has no scenario tag and keeps its existing behavior. For waves, choose **one** source, either `--waves` or `--config` with `"kind": "scenario"` and `"version": 1`. Change the seed inside a tagged preset and let the phase lengths determine the horizon. Keep the original run manifest for replay. A new interpretation of old shorthand does not reproduce an older generator's random stream.

## Moving a 1.4.93 project

Keep the old environment, input files and outputs if you need to reproduce
1.x experiments. Set up a separate CPython 3.13–3.15 environment for the modern
package. Replace the mutable generator with `GenerationConfig` and
`Generate(config)`, or replace old CLI flags with the `generate` subcommand.
Convert existing files to canonical UTC OHLCV with the header
`datetime,open,high,low,close,volume` before calling `validate` or `chart`.
An old seed belongs to the old model. Capture a new manifest for the v2 fixture.
[Data contract](https://fuzzy-technologies.com/PriceGenerator/en/reference/#csv) · [API and chart migration](https://fuzzy-technologies.com/PriceGenerator/en/reference/#charts)

## Moving a v2.0.0 test project

Keep its manifests and environment for exact reproduction of the test runs.
When evaluating 2.1, regenerate a fixture from the same configuration in a
clean installation and compare the OHLCV fingerprints. Check renderer outputs
separately. Core exports standalone SVG and offline interactive HTML.
Use `--no-view` for CLI automation or `view=False` from Python. PNG and JPEG
require the matching `export` extra. [Model assumptions and limits](https://fuzzy-technologies.com/PriceGenerator/en/scenario-guide/)

## Check a seeded fixture

Install the 2.1 archive from the [GitHub pre-release](https://fuzzy-technologies.com/PriceGenerator/en/release-2-1/),
then run the commands in a fresh output directory.

```sh
python -I -m pricegenerator generate --seed 42 --horizon 240 --start 2025-01-06T00:00:00Z --timeframe-seconds 60 --output prices.csv --manifest scenario.json
python -I -m pricegenerator validate prices.csv --timeframe-seconds 60 --no-gaps
python -I -m pricegenerator replay scenario.json --output replay.csv
python -I -m pricegenerator chart prices.csv --output chart.html --analysis --no-view
python -I -m pricegenerator chart prices.csv --output chart.svg --no-view
```

Validation should report 240 valid rows. Under the recorded environment,
`prices.csv` and `replay.csv` match byte for byte. The
[animated CLI example](https://fuzzy-technologies.com/PriceGenerator/en/quick-start/) uses a separate 2.0.0
fixture. Its transcript records the command, export and reproduction steps.

Add `--analysis` to the HTML command to see indicator buttons. Open the file in a browser and try **Bollinger bands**. In Python, pass `analysis=True`.

[Русский](../ru/migrate-to-2-1.md)
