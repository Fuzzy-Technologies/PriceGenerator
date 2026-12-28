---
layout: default
lang: en
route: preview-2-3
title: "PriceGenerator 2.3 in pictures"
description: "Preview candles in a terminal, export a million rows and inspect two fuzzy indicators on the same candle."
permalink: /en/preview-2-3/
---
# From the terminal to the chart

[2.3 release draft](release-2-3.md) · [Explore 160 candles offline](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/pricegenerator-2.3-demo.html) · [Explore 32 Monte Carlo paths](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/monte-carlo-32.html)

Follow a real Linux xterm session with Sixel. Pause the video to read any screen or use the screenshots below. The tour compresses the waits during export. The video and GIF were recorded before the preset controls were added. Step 3 shows the new controls.

<video controls playsinline preload="none" style="width:100%" poster="{{ '/docs/assets/preview-2-3/terminal-png.png' | relative_url }}" aria-label="PriceGenerator terminal walkthrough">
  <source src="{{ '/docs/assets/preview-2-3/terminal-tour.mp4' | relative_url }}" type="video/mp4">
</video>

[Silent MP4 · 21.6 s](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.mp4) · [GIF · 13 frames](https://fuzzy-technologies.com/PriceGenerator/docs/assets/preview-2-3/terminal-tour.gif)

## 1. Start with one-minute candles

In a clean [2.3 checkout with presets](https://github.com/Fuzzy-Technologies/PriceGenerator/tree/b5925d369a42ca5a776d1b4f6939a4b39ee52143) with CPython 3.13–3.15, run these commands from the repository root in a fresh virtual environment. Save the following settings as `demo.json`.

```json
{"start":"2026-01-01T00:00:00Z","timeframe_seconds":60,"horizon":160}
```

```sh
python -m pip install ".[terminal-png,fuzzy]"
python -m pricegenerator.workbench --config demo.json --preview png
```

![PNG price and volume preview in xterm](../../../assets/preview-2-3/terminal-png.png)

The default text view also works without Sixel. PNG mode falls back to text if the terminal lacks support, optional dependencies are missing or `NO_COLOR` is set.

![The same 48 candles in text mode](../../../assets/preview-2-3/terminal-text.png)

## 2. Pick the model and engine

Open the shortcuts with **F1** and return with **Esc**. Change **Seed** from 0 to 42, keep `regime_v3` and switch from Python to PCG64. **Tab** and **Shift+Tab** move between fields. Use **Enter** and the arrow keys to select a value.

![F1 keyboard reference](../../../assets/preview-2-3/terminal-help.png)

![Model menu with regime_v2 and regime_v3](../../../assets/preview-2-3/terminal-model.png)

![RNG engine menu with PCG64 highlighted](../../../assets/preview-2-3/terminal-engine.png)

After an edit the preview is stale. Press **F2** to redraw the first 48 candles with the current settings.

![Fresh PCG64 preview with seed 42](../../../assets/preview-2-3/terminal-pcg.png)

## 3. Save a preset and export the result

Leave **Preset JSON** at `scenario.preset.json` in a writable directory. Press **F5**. The preset stores every generation setting, including the engine and fields outside the form. If the file exists, choose another name and use it in the command below.

![F5 saves the PCG64 settings to scenario.preset.json in text mode](../../../assets/preview-2-3/terminal-preset.png)

Change **Seed** to 43. Press **F6** to reload the preset and check that 42 returns. Press **F2** to refresh the preview.

With the output prefix `scenario` free, press **F3** for `scenario.csv` and the replay manifest `scenario.json`. Press **F4** and open `scenario.html` locally. HTML export supports up to 25,000 candles.

![F3 confirmation for scenario.csv and scenario.json](../../../assets/preview-2-3/terminal-csv.png)

![F4 confirmation for scenario.html](../../../assets/preview-2-3/terminal-html.png)

## 4. Inspect a million-row export

Choose an unused prefix such as `million`, set **Candles** to `1000001` and refresh with **F2**. From 100,000 candles, press **F3** twice to confirm. After two chunks the workbench estimates the time left. **Esc** requests cancellation. This run ended without publishing partial files.

![Long run awaiting a second F3](../../../assets/preview-2-3/terminal-confirmation.png)

![Rows written and time remaining](../../../assets/preview-2-3/terminal-progress.png)

![Cancelled export with the form still available](../../../assets/preview-2-3/terminal-cancel.png)

Quit with **Ctrl+Q**. In the same directory, generate a fresh CSV from the editable preset and replay the recorded run from its manifest. Check that all three files match byte for byte.

```sh
python -m pricegenerator generate --config scenario.preset.json --output from-preset.csv
python -m pricegenerator replay scenario.json --output repeat.csv
python -c "from pathlib import Path; assert Path('scenario.csv').read_bytes() == Path('repeat.csv').read_bytes() == Path('from-preset.csv').read_bytes()"
```

## Windows Terminal

[Windows Terminal 1.25 with Sixel](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/226#issuecomment-8129323045) shows the first 48 of 160 candles next to the form. These captures from `020b77fc` use the default start date of 1 January 2000, seed 42, one-minute intervals and PCG64. Resize the window and press **F2** to redraw.

![Windows Terminal at 80×24 with the RNG selector and the PNG beside it](../../../assets/preview-2-3/windows-terminal-80x24.png)

![Windows Terminal at 120×32 with more space for the same price and volume preview](../../../assets/preview-2-3/windows-terminal-120x32.png)

Open the interactive HTML saved with **F4**. **If the volume bars look flat**, drag the right edge of the time slider to about 02:23 UTC (90% of this example). The candle at 02:38 UTC has a volume of 3,982,858 against a median of 2,112. Removing that spike from view reveals the smaller bars. For more overlays, run `python -m pricegenerator chart scenario.csv --output analysis.html --analysis --no-view` after **F3**.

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
