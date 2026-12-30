# Offline interactive charts

`pricegenerator.rendering.interactive` renders a validated `ChartSpec` as a
self-contained HTML document. Python uses only its standard library. Node,
network access, Bokeh, Google Charts, Jinja2, pandas, and NumPy are unnecessary
for this low-level API. The mutable historical class and its chart methods have
been removed. The public `Chart(data)` adapter defaults to interactive HTML and
browser viewing; set `view=False` for file generation without a browser.

```python
"""Write an offline financial chart from explicit, validated market data."""

from pricegenerator.rendering.spec import ChartCandle, ChartSeries, ChartSpec
from pricegenerator import Chart

chart = ChartSpec(
    candles=(
        ChartCandle("2026-10-01T00:00:00Z", 100, 104, 98, 103, 1200),
        ChartCandle("2026-10-01T01:00:00Z", 103, 106, 101, 102, 900),
        ChartCandle("2026-10-01T03:00:00Z", 102, 108, 100, 107, 1500),
    ),
    title="Synthetic market · Fuzzy Technologies",
    series=(ChartSeries("mean", "Moving average", (None, 102.5, 104.5), group="Trend"),),
    summary=("Three synthetic candles; not a market forecast.",),
)
Chart(chart, "chart.html", view=False)
```

`RenderInteractive(chart)` returns the complete HTML string without writing a
file. `SaveInteractive(chart, path)` writes UTF-8 and returns a `Path`; it does
not open a browser or create missing parent directories. Identical snapshots
produce identical document bytes. `DisplayChart(data)` embeds an isolated HTML
iframe by default without opening an external browser. For Python SVG/PNG/JPEG
outputs, optional dependencies and explicit analysis, see the
[unified chart guide](../chart-migration.md).

## Interaction and data semantics

| Capability        | Behavior                                                                                                                                                                                                                               |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OHLC and volume   | Two synchronized panels; rising bodies are hollow, falling bodies filled. Candle order is explicitly encoded as open, close, low, high for ECharts.                                                                                    |
| Time axis         | UTC elapsed time, including gaps. Both panels share the same domain and zoom range. No implicit session compression.                                                                                                                   |
| Hover             | Linked crosshair and a compact UTC tooltip for OHLCV and visible indicators. Whole volumes show as counts.                                                                                                                             |
| Navigation        | Wheel zoom, drag pan, overview slider, Box zoom, Previous zoom, Reset view and Full range buttons.                                                                                                                                     |
| Overlays          | Aligned line or point series, explicit `None` gaps, color/width/dash settings, independent initial visibility.                                                                                                                         |
| Groups            | Buttons toggle indicator groups. Individual series expands to separate switches. Buttons include hints.                                                                                                                                |
| Bands             | Upper/middle/lower aligned lines have separate gaps and visibility. A filled-band primitive is not part of schema 1.                                                                                                                   |
| Markers           | Text anchored above, below, or centered at the candle's high–low midpoint. Arbitrary user strings remain text; long labels are truncated visually and preserved in the hover text.                                                     |
| Statistics        | With analysis, four headline values are visible. Detailed statistics expands to show `ChartSpec.summary`.                                                                                                                              |
| Image export      | PNG at 2× pixel density, containing the current viewport, selected series, official header emblem, and the single lower-left price-panel wordmark. The navigation slider, indicator controls and detailed statistics stay on the page. |
| Responsive layout | ResizeObserver updates panels and graphics while preserving zoom and indicator selection; window resize is the fallback.                                                                                                               |
| Motion            | No continuous animation or price transitions. Reduced-motion CSS is explicit.                                                                                                                                                          |

The full-series close guides are off by default. They and confirmed Zig-Zag
pivots use later observations and are intended for retrospective inspection.

Charts with at most 5,000 candles initially show their complete range. Larger
snapshots initially show the latest 1,000 candles. All original rows remain in
the document and the ECharts model; **Full range** shows them all. **Reset view**
restores the original viewport and visibility settings. This is a documented
renderer policy, not downsampling or a claim that 100,000 candles are all
readable at once. Schema 1 has no caller-configurable viewport field.

The adapter disables progressive drawing as well as animation so an enabled
export contains a complete synchronous frame. Branding images decode before
the chart reports ready. Selecting the full range of a very large dataset
requires more work; browser frame rates are not established by headless tests.

The schema rejects malformed/non-finite OHLCV and misaligned overlay arrays.
Extreme finite numeric domains are normalized internally before ECharts
computes ranges; axes, crosshairs, and tooltips format the original units.
Small nonzero values use scientific notation when decimal precision would
otherwise turn them into zero. This does not add precision beyond the
validated IEEE-754 input values.

When extreme normalization is needed, mixed nonzero price/overlay magnitudes
spanning more than 12 orders are rejected explicitly, including hidden
overlays. Such a snapshot can otherwise silently collapse the visible price
panel under the backend's tick precision. The error asks the caller to rescale
values or remove extreme outlier series; it is a renderer capability limit,
not a rejection of the shared `ChartSpec` by the static renderer.

## Theme, branding, and safety

Both dark and light corporate palettes come from the shared `theme.py`.
Dark is the default. Use Light theme or Dark theme to switch without losing the zoom or indicator selection. The Midpoint group uses a contrasting line and points. The official
circular emblem appears in the header. Exactly one translucent wordmark sits
inside the lower-left price panel, up to 210 px wide at 90% opacity. The volume
panel has no watermark, and there is no separate header wordmark or repeated
branding strip.
The official wordmark includes the ® mark and uses the theme text color
for contrast. PNG export uses the same Canvas graphics, so the single wordmark
keeps its placement after zoom or resize.

The document embeds its runtime, source data, and image data URIs exactly
once. It loads no CDN scripts, remote images, fonts, or telemetry. Titles,
groups, summaries, markers, and labels are never interpolated into executable
JavaScript or raw HTML. `ChartSpec.ToJSON()` escapes script terminators;
tooltips use Canvas rich text and group buttons use `textContent`. Arbitrary
JavaScript callbacks or raw ECharts option dictionaries are not accepted.

The JavaScript bundle contains selected Apache ECharts 6.1.0 modules with its
Apache-2.0 license and NOTICE. Permissive transitive dependencies ZRender
(BSD-3-Clause) and tslib (0BSD) are disclosed and their full licenses are
embedded in every HTML export. See
[`THIRD_PARTY_NOTICES.md`](../../pricegenerator/rendering/assets/echarts/THIRD_PARTY_NOTICES.md).
The bundled runtime is 658,040 bytes uncompressed and 224,045 bytes gzip at
level 9. These are runtime-bundle sizes, not the total HTML size or an estimate
of render speed. HTML size also includes data and branding.

## Experimental multiscale HTML

Pass `multiscale=True` to `Chart` or `--multiscale` to the `chart` command.
The file includes packed original observations. It uses the original UTC
range for the navigation preview. The current view displays at most 512
candle groups and returns to original candles when they fit the plot width.
The caption and tooltip identify the resolution, including the first and last
source timestamps of grouped candles. Grouped volumes sum the recorded
activity and indicator readings stay at the original final bar of each group.
Individual markers appear when their source candles are shown.

Use the wheel, box zoom, slider or drag to move through time. With the chart
focused, Left and Right pan, `+` and `−` zoom, and Home restores the full
range. The single HTML file needs no server or network connection. Its
packed source limit is 64 MiB with at most one million candles. A source
above either limit opens an explicitly labeled exact tail of up to 1,000
original candles. **Reduce groups** lowers the live view to at most 128
groups while retaining the source and current time window. Fuzzy panes are available for up to 25,000 source candles
in the multiscale view when the fuzzy extra is installed. The Workbench
keeps its existing HTML export limit.

## Reproducible verification

```sh
python -m pytest -q tests/test_interactive_charts.py
npm ci --ignore-scripts --no-audit --no-fund --prefix tools/chart_runtime
node --test tests/javascript/test_interactive_charts.cjs tests/javascript/test_interactive_canvas.cjs
```

The first JavaScript suite executes the actual vendored ECharts model using a
deterministic drawing stub. It verifies OHLC ordering, exact time-gap ratios,
pixel alignment across panels after zoom, hidden overlays, group controls,
resize state, full-range/reset actions, 100,000-row retention, and extreme
finite geometry. It does not simulate physical mouse-wheel events or prove
browser FPS.

The second suite uses the separately locked test dependency
`@napi-rs/canvas==0.1.100` without conditional skips. It executes real image
decoding, chart creation, and immediate PNG export, and verifies differing
pixels in the emblem and the single price-panel wordmark region. It asserts
exactly one wordmark, without a volume-panel watermark. It also
mounts a 100,000-row snapshot and checks the initial 1,000-row visible window.
Native Canvas is test tooling; it is not shipped inside the Python runtime
or generated HTML. No browser is needed for either suite.
The native test bridge substitutes a replacement glyph for ECharts' internal
NUL-width probe because the native CString interface rejects NUL. Browser
Canvas accepts that probe; production text and the adapter are unchanged.

For a local raster preview of a generated document:

```sh
node tools/chart_runtime/render_preview.cjs \
  ./tools/chart_runtime/node_modules/@napi-rs/canvas chart.html preview.png
```

Rebuild the vendored runtime with `npm run build --prefix tools/chart_runtime`.
The checked-in lockfile pins official source integrities, and
`assets/echarts/build.json` records the output SHA-256 and byte sizes. Rebuilds
are a maintainer action; installation and normal Python rendering never run
Node.
