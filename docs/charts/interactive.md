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

### Price scale

**Price scale** defaults to **Auto**. **Linear** keeps price distances
proportional. **Compressed** keeps a linear middle and uses logarithmic
compression beyond both edges. A caption above the price pane identifies the
active mode on screen and in the exported PNG. A manual selection persists
through zoom, pan, theme and indicator changes, and **Reset view**.

For at least 20 visible candles, Auto compares the full low–high range with
the band from the 10th percentile of candle lows to the 90th percentile of
candle highs. It compresses the tails at a ratio of 8 or greater and returns
to linear below 4. Three consecutive candle bodies entirely on the same side,
more than two band widths beyond its edge, keep the scale linear. This
preserves proportional distances during a large sustained move. A smaller
window uses linear scaling in Auto. Flat bands use a small positive width.

Normalize the central band to positions 0 and 1. In either tail, a distance
`d` from the closest edge becomes `0.25 × log1p(4 × d / band_width)` past
that edge. The formula joins the centre continuously, with the same slope
at the join. The axis and crosshair apply the inverse, and right at an
observed extreme return the original endpoint value. Price and overlay
tooltips use the original units at display precision. This handles zero and
negative prices, and a strictly positive price near zero keeps a finite
coordinate and its original hover value.

### Volume scale

**Volume scale** defaults to **Auto**. Choose **Linear** for proportional bar
heights or **Logarithmic** to keep ordinary bars visible beside a large spike.
The caption above the volume pane shows the active scale and appears in
**Export PNG**. A manual selection stays active during zoom, pan, theme and
indicator changes, and **Reset view**.

Auto uses the maximum and nearest-rank 90th percentile (P90) of positive
volumes in the visible time window. With at least 10 positive bars it switches
to logarithmic when the maximum reaches 20 times P90. It returns to linear
when the ratio falls below 10, or when fewer than 10 positive bars remain.
The gap between those ratios gives the chart a stable scale near the boundary
during pan and zoom. At the entry threshold, at least 90% of positive bars
would occupy at most 5% of the linear volume pane. In the 160-minute
[Windows example](https://github.com/Fuzzy-Technologies/PriceGenerator/issues/226#issuecomment-8129323045),
the ratio is about 695 across the full range and 3.4 over the first 90% of the
range. The full range therefore opens in logarithmic mode, and the shorter
window switches to linear.

Logarithmic bar heights use `log1p(volume / reference)`. The reference is one
hundredth of the median positive volume across the entire document, so zoom
does not redefine its units. An all-zero series uses a reference of one.
Zero keeps zero height, and the largest bar still represents the actual
maximum. Ticks and the crosshair show the original units at display precision.
The candle tooltip shows the original volume, including fractional input,
and the embedded chart data and CSV retain every source value.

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

When extreme normalization is needed, the renderer rejects a mixed numeric
range spanning more than 12 orders if overlays extend the candle magnitudes.
Hidden overlays also count toward this check. Rescale their values or remove
the extreme overlay to render the chart. The static renderer accepts the
same validated `ChartSpec` independently of this interactive limit.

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
