---
layout: default
lang: en
route: preview-2-3
title: "PriceGenerator 2.3 in pictures"
description: "Preview candles in a terminal, export a million rows and inspect two fuzzy indicators on the same candle."
permalink: /en/preview-2-3/
---
# PriceGenerator 2.3 in pictures

Preview the start of a long series before exporting it. Then inspect one candle in a shorter example. How unusual was trading activity? Which direction did prices move?

**Development version.** Use a fresh CPython 3.13–3.15 environment in a [2.3 source checkout](https://github.com/Fuzzy-Technologies/PriceGenerator/tree/develop). The commands below install from the checkout. The [2.2.1 quick start](quick-start.md) covers the stable package.

## Preview the first 48 candles

```sh
python -m pip install ".[terminal-png,fuzzy]"
python -m pricegenerator.workbench --preview png
```

Press **F2** after changing the seed or interval. The panel uses the native PNG exporter and keeps the image in memory. With **Seed** set to `0` and **Candles** to `150`, the chart shows the first 48 hourly candles and their volumes.

![PNG preview of 48 out of 150 candles with price and volume in Linux xterm](../../../assets/preview-2-3/terminal-png.png)

The default command, `python -m pricegenerator.workbench`, draws text candles. For text only, run `python -m pip install ".[terminal]"`. The PNG option also falls back to text when Sixel or its dependencies are unavailable, or when `NO_COLOR` is set.

![The same seed and interval with text candles and a legend for up, down and flat bars](../../../assets/preview-2-3/terminal-text.png)

**F1** opens the keyboard reference. **Esc** returns to the field you were editing. Use **Tab** to move between fields and **Ctrl+Q** to quit.

![Keyboard reference with preview, export and cancellation shortcuts](../../../assets/preview-2-3/terminal-help.png)

## Export 1,000,001 candles

In a writable directory, choose an unused output prefix. Set **Candles** to `1000001`, press **F2** and then **F3**. From 100,000 candles up, the first press asks for confirmation. **Esc** dismisses the prompt.

![Confirmation for 1,000,001 candles with the short PNG preview still visible](../../../assets/preview-2-3/terminal-confirmation.png)

Press **F3** again to start. After two chunks the remaining time is estimated from observed throughput. In this run, 210,000 candles had been written when the estimate showed 23 seconds remaining. The whole export took 38.57 seconds on the test machine.

![Progress at 210,000 of 1,000,001 candles and an estimated 23 seconds remaining](../../../assets/preview-2-3/terminal-progress.png)

The default prefix produces `scenario.csv` and a replay manifest, `scenario.json`. For an interactive offline HTML chart, choose a scenario of up to 25,000 candles and press **F4**.

## Compare two readings on one candle

These commands generate 160 synthetic one-minute candles with PCG64 and save an offline chart. The `fuzzy` extra enables the indicator panel.

```sh
python -m pricegenerator generate --model regime_v3 --seed 42 --horizon 160 --rng-engine pcg64 --start 2026-01-01T00:00:00Z --timeframe-seconds 60 --output fuzzy-example.csv --manifest fuzzy-example.json
python -m pricegenerator chart fuzzy-example.csv --output fuzzy-diagnostics.html --theme dark --width 1220 --height 640 --title "Synthetic OHLCV · 1-minute candles" --no-view
```

Open `fuzzy-diagnostics.html` locally. Move the right slider handle to about 02:31 UTC to see the smaller volume bars. Hover over **01:22 UTC** on January 1, 2026.

**Market Stress** starts selected. Over the latest 10 closed candles the mean range was **1.87×** the preceding 50-candle average. Volume was **0.93×** its reference. The score is **0.458** on a 0–1 scale. The first 59 candles have too little history for a score.

![Market Stress at 01:22 UTC with both ratios in the tooltip and a gap during warm-up](../../../assets/preview-2-3/fuzzy-market-stress.png)

Select **Bulls/Bears**. The time and zoom stay fixed. The balance of close-to-close moves and candle bodies gives **−0.318** on a scale from −1 to +1. Negative values favor bears, positive values favor bulls and zero means equilibrium. The first 10 candles have no score. Both indicators describe completed candles.

![Bulls/Bears at the same timestamp with the signed line below zero and a score of −0.318](../../../assets/preview-2-3/fuzzy-bulls-bears.png)

[Русский](../ru/preview-2-3.md)
