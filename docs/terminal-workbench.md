# Terminal workbench research

[Русский](terminal-workbench-ru.md) · [PriceGenerator research #136](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/136)

Install the development build with the `terminal` extra in a clean environment. Replace `2.3.dev298` with the actual build version. Launch the workbench in a directory for new files.

```bash
python -m pip install "pricegenerator[terminal]==2.3.dev298"
python -m pricegenerator.workbench
```

To install a local wheel, substitute your filename in `python -m pip install "./pricegenerator-2.3.dev298-py3-none-any.whl[terminal]"`.

After installing a new development build, no extra steps are needed in the workbench. Use **F5** to save scenario settings and **F6** to reopen them. To export again after saving `scenario.csv` and `scenario.json`, enter a new **Output prefix** such as `second` before pressing **F3**. This creates `second.csv` and `second.json` and preserves the first pair. For exact replay of a manifest from an older development build, use the original PriceGenerator version and environment.

The workbench runs offline and writes local files. The standard `pricegenerator` command supports batch jobs with a core-only install. This experiment uses Textual 8.2.8. It adapts the persistent cyan wordmark and scope strip, rules and focus cues, green and violet data, keyboard strip, and responsive help from TKSBrokerAPI 2.3. [Walkthrough and screenshots](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/315#issuecomment-7801759489) · [Portfolio and depth view](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/330#issuecomment-7781057755) · [Layout source #501](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/3922bbe8b0cc097b293f23f643bc0d90d7849388/tksbrokerapi/terminal_layout.py) · [Table source #508](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7e80bbf41e38c4256c0bc249f12621ab5a22f052/tksbrokerapi/terminal_tables.py)

- **Tab / Shift+Tab** moves between seed, candle count, interval in seconds, timezone-aware ISO start, model, random engine, output prefix, and preset path. Open either list with Enter, choose with the arrow keys and confirm with Enter. Type an interval or accept a suggested value with Right. The **RNG engine** field offers `python` (default) and `pcg64`. The selected engine applies to the preview and both exports.
- **F1** opens the keyboard reference. Scroll with the arrow keys and press Esc to return to the same field.
- **F2** refreshes the first 48 candles or the full scenario if it is shorter. While a preview runs, F2 queues the latest requested draft and replaces any older queued request. Edits made without F2 leave the preview marked stale. The graph shows as many candles as fit and uses distinct up, down and flat glyphs with a text legend.
- **F3** exports `<prefix>.csv` and `<prefix>.json`. The manifest records the random engine and can be replayed with `pricegenerator replay`. A run of 100,000 candles or more asks for a second F3 press. Editing a generation setting or the output prefix clears that confirmation. At each completed chunk the workbench reports completed and total candles. It displays “Estimating…” until two chunks have completed, then estimates the remaining time from observed candles per second. Generation and export run alongside the editable form and preview.
- **F4** saves `<prefix>.html` with the full interactive offline chart for up to 25,000 candles. Open the file in a browser when ready. For HTML, use a start time aligned to milliseconds. CSV preserves finer timestamps.
- **F5** saves the current scenario to the **Preset JSON** path, which defaults to `scenario.preset.json`. Choose a new filename if the path already exists. The preset stores every generation setting, including the model, engine, and settings hidden from the form.
- **F6** validates the file at **Preset JSON** and replaces the draft on success. A failed open leaves the draft intact. Opening a preset marks the previous preview stale and clears long-run confirmation. Press **F2** to refresh the preview.
- **Esc** dismisses the long-run confirmation or requests cancellation. The worker checks cancellation at generation chunk boundaries and before publishing complete files. **Ctrl+Q** requests cancellation and waits for staging cleanup before returning to the shell.

The parent directory must exist. Output publication creates new names exclusively using hard links on the same filesystem. Choose a local directory that supports hard links. The CSV and manifest are staged together and published in separate filesystem operations. If the second operation fails, the workbench reports partial publication and leaves both public paths as they are. Use a new output prefix to export the pair again.

Presets use the existing `GenerationConfig` JSON format. Open one at startup with `python -m pricegenerator.workbench --config preset.json` or generate the same scenario with `pricegenerator generate --config preset.json --output candles.csv`. Try the [minute count scenario](examples/workbench-presets/minute-counts.json) with Python or the [hourly shock scenario](examples/workbench-presets/hourly-shocks.json) with PCG64 and custom price, shock and volume settings.

For an in-terminal PNG preview, use `[terminal-png]` in place of `[terminal]` in the install command above, then run `python -m pricegenerator.workbench --preview png`. F2 renders the same 48-candle preview with PriceGenerator's existing PNG exporter and keeps the image in memory. The preview uses Sixel, which Windows Terminal added in version 1.22. The workbench falls back to the text chart when Sixel is unavailable, the required dependencies are missing, or `NO_COLOR` is set. This includes Kitty-only terminals because the widget's capability probe cannot reliably verify the graphics response or support for the required image placeholders. F4 still saves the interactive HTML file. [Terminal support matrix](https://pypi.org/project/textual-image/)

The optional display adapter uses `textual-image` 0.14.4 (LGPL-3.0-or-later). It is installed separately from the core and the text workbench.

![First 48 of 150 candles rendered in xterm with Sixel](assets/preview-2-3/terminal-png.png)

[PriceGenerator 2.3 in pictures](site/content/en/preview-2-3.md)

[Offline PTY and remote SSH acceptance](workbench-ssh.md).

## Reproduce the checks

Use `[terminal,test]` in place of `[terminal]` in the install command above. Run the tests from outside the checkout so the installed package is used.

```bash
python -m pip check
python -m pytest -q /path/to/source/tests/test_workbench.py
PRICEGENERATOR_WORKBENCH_LONG=1 python -m pytest -q /path/to/source/tests/test_workbench.py -k MillionCandleTerminalSmoke
```

In PowerShell set `$env:PRICEGENERATOR_WORKBENCH_LONG = '1'` before the last test. The long case uses the streaming API introduced in [#208](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/208), measures the short preview of a 150-candle draft and a 1,000,001-candle draft, and prints the estimate and elapsed time of the full export. The keyboard smoke uses Textual’s test driver at 80×24 and 120×32 with `NO_COLOR=1`. Use the same keyboard sequence in a native terminal to check the platform driver and terminal-mode restoration.

The Linux observation used CPython 3.14.11 and an `xterm-256color` PTY with `NO_COLOR=1`. At 80×24 → 120×32 → 80×24, the scenario and focus survived F1 help and resize. The observer checked CSV and manifest parity with the CLI, interactive HTML export, replay, and restoration of terminal modes on exit. One observed F2 refresh took 20 ms from key input to decoded output. The installed test-driver run separately measured 9 ms and 4 ms to prepare previews for 150 and 1,000,001 candles. It displayed an ETA of 10 seconds after 20,000 candles and finished the export in 13.30 seconds. These timings describe those runs.

[Windows Terminal 1.25.3551.0](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/226#issuecomment-8129323045) on Windows 11 Pro build 26300 displayed Sixel previews at 80×24 and 120×32 on `020b77fc`. The installed package ran with CPython 3.14.7. Presets, export, replay and cancellation were exercised with console key events. Windows UI Automation exposed field text.

For exact reproduction, keep the CSV alongside the manifest and record the environment. Generating from the same 160-candle preset on Linux with CPython 3.14.11 changed the low of candle 13 and the high of candle 100 by one floating-point step each. Even with `--allow-environment-change`, replay rejected the fingerprint mismatch and left no output file.
