/* Execute the actual vendored ECharts model plus a deterministic drawing surface. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../..");
const adapter = require(path.join(root, "pricegenerator/rendering/assets/interactive.js"));
const {ChoosePriceBand, CompressedProjection} = require(path.join(root, "pricegenerator/rendering/assets/price_scale.js"));
const {PriceScaleFixture} = require("./price_scale_fixture.cjs");
// Keep the runtime and options in one realm: ECharts uses instanceof Array.
// Suppress animation timers only; the actual model/layout/draw path still runs.
const runtime = Function("setTimeout", "clearTimeout", readFileSync(path.join(root,
    "pricegenerator/rendering/assets/echarts/echarts-financial.min.js"), "utf8") +
    ";return PriceGeneratorCharts;")(() => 0, () => {});
const theme = {background: "#080d18", panel: "#111a2b", text: "#e3ecff", muted: "#95a6c6",
    grid: "#26344b", up: "#40e0cf", down: "#ee72d3", accent: "#57c7ff",
    secondary: "#ad8cff", warning: "#ffc46b"};
const branding = {wordmark: {width: 1000, height: 180}, emblem: {width: 192, height: 192}};

function Canvas(width = 1280, height = 760) {
    const canvas = {width, height, nodeName: "CANVAS", style: {},
        setAttribute() {}, addEventListener() {}, removeEventListener() {},
        toDataURL() {return "data:image/png;base64,dGVzdA==";}};
    const context = new Proxy({canvas,
        measureText(text) {return {width: String(text).length * 6};},
        createLinearGradient() {return {addColorStop() {}};},
        createRadialGradient() {return {addColorStop() {}};},
        createPattern() {return {};},
        getImageData() {return {data: new Uint8ClampedArray(4)};}},
    {get(target, key) {return key in target ? target[key] : () => {};}});
    canvas.getContext = () => context;
    return canvas;
}
runtime.setPlatformAPI({createCanvas: Canvas});

function Spec(count = 3) {
    const start = Date.UTC(2026, 0, 1);
    return {schema_version: 1, candles: Array.from({length: count}, (_, index) => ({
        datetime: new Date(start + index * 3600000).toISOString(),
        open: 100 + index % 9, close: 102 + index % 9, high: 105 + index % 9,
        low: 98 + index % 9, volume: 20 + index % 5})),
    title: "Safe chart", series: [{key: "sma", label: "SMA", values: Array.from({length: count},
        (_, index) => index === 0 ? null : 101 + index % 9), color: null, kind: "line",
        visible: false, group: "Trend", width: 1.8, dashed: false}],
    markers: [{candle_index: 1, text: "Signal", position: "above", color: null}],
    summary: [], theme: "dark", width: 1280, height: 760, price_precision: 2, show_controls: true};
}

function NewChart(spec = Spec()) {
    const chart = runtime.init(Canvas(), null, {renderer: "canvas", ssr: true, width: 1280, height: 760});
    chart.setOption(adapter.BuildOptions(spec, theme, branding, 1280, 760));
    return chart;
}

function Environment() {
    const events = new Map();
    const environment = {events, disconnected: false,
        addEventListener(name, handler) {events.set(name, handler);},
        removeEventListener(name) {events.delete(name);}};
    environment.ResizeObserver = class {
        constructor(callback) {environment.resize = callback;}
        observe(container) {environment.observed = container;}
        disconnect() {environment.disconnected = true;}
    };
    return environment;
}

test("real ECharts accepts the complete options and correct OHLC order", () => {
    assert.equal(runtime.version, "6.1.0");
    const chart = NewChart();
    const model = chart.getModel();
    const candle = model.getSeriesByIndex(0).getData();
    assert.equal(candle.count(), 3);
    assert.deepEqual(Array.from(candle.getValues([1, 2, 3, 4], 0)), [100, 102, 98, 105]);
    assert.equal(chart.getOption().animation, false);
    assert.equal(chart.getOption().series[0].itemStyle.color, theme.panel);
    assert.equal(chart.getOption().series[0].itemStyle.color0, theme.down);
    assert.ok(chart.getOption().series.every((series) => series.progressive === 0));
    assert.equal(chart.getOption().legend[0].selected.__pg_overlay_sma, false);
    chart.dispose();
});

test("time gaps and candle-volume pixel positions survive zoom", () => {
    const spec = Spec();
    spec.candles[2].datetime = "2026-01-02T01:00:00.000Z";
    const chart = NewChart(spec);
    const positions = spec.candles.map((candle) => chart.convertToPixel({xAxisIndex: 0}, Date.parse(candle.datetime)));
    assert.ok(Math.abs((positions[2] - positions[1]) / (positions[1] - positions[0]) - 24) < 1e-9);
    chart.dispatchAction({type: "dataZoom", start: 10, end: 80});
    for (const candle of spec.candles) {
        const time = Date.parse(candle.datetime);
        assert.equal(chart.convertToPixel({xAxisIndex: 0}, time), chart.convertToPixel({xAxisIndex: 1}, time));
    }
    chart.dispose();
});

test("the default Stress pane follows price and volume in both themes and through zoom", () => {
    const spec = Spec(80);
    spec.stress = spec.candles.map((_, index) => index < 59 ? [null, null, null] :
        index === 64 ? [null, null, 3] : [index === 65 ? 0.25 : 0.75, 2.5, 3]);
    const chart = NewChart(spec);
    const environment = {...Environment(), document: {createElement: () => Canvas()}};
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, environment);
    const synchronized = (phase) => {
        for (const candle of spec.candles) {
            const time = Date.parse(candle.datetime);
            const candlePosition = chart.convertToPixel({xAxisIndex: 0}, time);
            for (const axis of [1, 2]) {
                assert.equal(chart.convertToPixel({xAxisIndex: axis}, time), candlePosition,
                    `${phase} displaced ${candle.datetime} on time axis ${axis}`);
            }
        }
    };
    synchronized("initial full range");
    const volume = chart.getModel().getSeriesByIndex(1).getData();
    const volumeGrid = chart.getModel().getComponent("grid", 1).coordinateSystem.getRect();
    const firstBar = volume.getItemLayout(0);
    const lastBar = volume.getItemLayout(spec.candles.length - 1);
    assert.ok(firstBar.x >= volumeGrid.x && lastBar.x + lastBar.width <= volumeGrid.x + volumeGrid.width);
    chart.dispatchAction({type: "dataZoom", start: 0, end: 85});
    synchronized("zoom with first candle visible");
    chart.dispatchAction({type: "dataZoom", start: 48, end: 90});
    const time = Date.parse(spec.candles[66].datetime);
    const anchor = chart.convertToPixel({xAxisIndex: 0}, time);
    controller.ToggleGroup("Trend");
    const light = {...theme, background: "#f5f7fc", panel: "#ffffff", secondary: "#7142ac", text: "#182338"};
    for (const selectedTheme of [theme, light]) {
        if (selectedTheme === light) controller.SetTheme(light);
        const options = chart.getOption();
        assert.ok(options.grid[0].top < options.grid[2].top && options.grid[2].top < options.grid[1].top);
        assert.equal(options.yAxis[2].name, "Market Stress");
        assert.deepEqual([options.yAxis[2].min, options.yAxis[2].max], [0, 1]);
        assert.equal(options.series.at(-1).lineStyle.color, selectedTheme.secondary);
        assert.equal(options.series.at(-1).data[63][1], 0.75);
        assert.equal(options.series.at(-1).data[64][1], null);
        assert.equal(options.series.at(-1).connectNulls, false);
        assert.deepEqual(options.axisPointer[0].link[0].xAxisIndex, [0, 1, 2]);
        assert.deepEqual(options.toolbox[0].feature.dataZoom.xAxisIndex, [0, 1, 2]);
        const tooltip = (index, name) => options.tooltip[0].formatter([{axisValue: Date.parse(spec.candles[index].datetime), seriesName: name}]);
        assert.match(tooltip(65, "__pg_stress"), /2026-01-03 17:00:00 UTC[\s\S]+Market Stress: 0\.250/);
        assert.match(tooltip(66, "__pg_price"), /Market Stress: 0\.750\nRelative volatility: 2\.50×\nRelative activity: 3\.00×/);
        assert.match(tooltip(56, "__pg_price"), /Market Stress: unavailable\nRelative volatility: unavailable\nRelative activity: unavailable/);
        assert.match(tooltip(64, "__pg_stress"), /Market Stress: unavailable\nRelative volatility: unavailable\nRelative activity: 3\.00×/);
        synchronized(selectedTheme === light ? "zoom after theme change" : "zoom in dark theme");
    }
    assert.equal(chart.convertToPixel({xAxisIndex: 0}, time), anchor);
    assert.equal(controller.Selected().__pg_overlay_sma, true);
    controller.FullRange();
    synchronized("full range control");
    controller.Reset();
    synchronized("reset range");
    controller.Dispose();
});

test("the offline Bulls/Bears switch keeps the viewport and selected candle through both directions", () => {
    const spec = Spec(80);
    spec.stress = spec.candles.map((_, index) => index < 59 ? [null, null, null] : [0.75, 2, 2]);
    spec.pressure = spec.candles.map((_, index) => index < 10 ? [null, null, null] :
        [[0.75, 1, 1], [-0.75, -1, -1], [0, 0, 0]][index % 3]);
    const chart = NewChart(spec);
    const attributes = {};
    const container = {setAttribute: (name, value) => {attributes[name] = value;}};
    const controller = adapter.CreateController(chart, spec, theme, branding, container, Environment());
    chart.dispatchAction({type: "dataZoom", start: 48, end: 94});
    controller.ToggleGroup("Trend");
    const axes = () => chart.getOption().dataZoom.map(({startValue, endValue}) => [startValue, endValue]);
    const initial = axes();
    const times = [60, 61, 62].map((index) => Date.parse(spec.candles[index].datetime));
    const pixels = (axes) => times.map((time) => axes.map((xAxisIndex) => chart.convertToPixel({xAxisIndex}, time)));
    const initialPixels = pixels([0, 1, 2]);
    const cursor = [];
    chart.on("updateaxispointer", ({dataIndex}) => cursor.push(dataIndex));
    const position = chart.convertToPixel({xAxisIndex: 0}, times[0]);
    chart.dispatchAction({type: "updateAxisPointer", x: position, y: 200});
    assert.equal(cursor.at(-1), 60);
    const stress = chart.getOption().series.at(-1).data;
    assert.deepEqual(chart.getOption().legend.at(-1).data, ["Market Stress"]);
    assert.equal(chart.getOption().xAxis.filter((axis) => axis.axisPointer.label.show).length, 1);

    controller.SetFuzzyMode("pressure");
    const options = chart.getOption();
    const pane = options.yAxis[2];
    const line = options.series.at(-1);
    assert.deepEqual([pane.name, pane.min, pane.max, pane.interval], ["Bulls/Bears", -1, 1, 1]);
    assert.deepEqual([-1, 0, 1].map(pane.axisLabel.formatter), ["−1 Bearish", "0 Neutral", "+1 Bullish"]);
    assert.equal(pane.splitLine.showMinLine, false);
    assert.equal(pane.splitLine.showMaxLine, false);
    assert.deepEqual([pane.splitLine.lineStyle.color, pane.splitLine.lineStyle.type], [theme.muted, "dashed"]);
    assert.deepEqual(options.legend.at(-1).data, ["Bulls/Bears"]);
    assert.equal(line.name, "Bulls/Bears");
    assert.equal(line.connectNulls, false);
    assert.ok(line.data.slice(0, 10).every((point) => point[1] === null));
    assert.deepEqual(line.data.slice(60, 63).map((point) => point[1]), [0.75, -0.75, 0]);
    assert.match(attributes["aria-label"], /Bulls\/Bears/);
    assert.equal(cursor.length, 2, "Switch must refresh the tooltip without a mouse move");
    assert.equal(cursor.at(-1), 60);
    const tooltip = (time) => chart.getOption().tooltip[0].formatter([{axisValue: time, seriesName: "__pg_price"}]);
    assert.match(tooltip(times[0]), /2026-01-03 12:00:00 UTC[\s\S]+Bulls\/Bears: \+0\.750\nClose path efficiency: \+1\.000\nBody balance: \+1\.000/);
    assert.match(tooltip(times[1]), /Bulls\/Bears: -0\.750/);
    assert.match(tooltip(times[2]), /Bulls\/Bears: 0\.000/);
    assert.match(tooltip(Date.parse(spec.candles[9].datetime)), /Bulls\/Bears: unavailable\nClose path efficiency: unavailable\nBody balance: unavailable/);
    assert.deepEqual(axes(), initial);
    assert.deepEqual(pixels([0, 1, 2]), initialPixels);
    assert.equal(controller.Selected().__pg_overlay_sma, true);

    controller.SetFuzzyMode("stress");
    assert.match(attributes["aria-label"], /Market Stress/);
    assert.deepEqual(chart.getOption().series.at(-1).data, stress);
    assert.deepEqual(chart.getOption().legend.at(-1).data, ["Market Stress"]);
    assert.deepEqual([chart.getOption().yAxis[2].min, chart.getOption().yAxis[2].max], [0, 1]);
    assert.match(tooltip(times[0]), /2026-01-03 12:00:00 UTC[\s\S]+Market Stress: 0\.750\nRelative volatility: 2\.00×\nRelative activity: 2\.00×/);
    assert.deepEqual(cursor.slice(-2), [60, 60]);
    assert.deepEqual(axes(), initial);
    assert.deepEqual(pixels([0, 1, 2]), initialPixels);
    controller.Dispose();
});

test("uneven millisecond and daily gaps cannot shrink the volume panel independently", () => {
    const spec = Spec();
    spec.candles[0].datetime = "2026-10-15T00:00:00.000Z";
    spec.candles[1].datetime = "2026-10-15T00:00:00.001Z";
    spec.candles[2].datetime = "2026-10-16T00:00:00.000Z";
    const chart = NewChart(spec);
    for (const candle of spec.candles) {
        const value = Date.parse(candle.datetime);
        assert.equal(chart.convertToPixel({xAxisIndex: 0}, value), chart.convertToPixel({xAxisIndex: 1}, value));
    }
    const grids = chart.getModel();
    assert.equal(grids.getComponent("grid", 0).coordinateSystem.getRect().width,
        grids.getComponent("grid", 1).coordinateSystem.getRect().width);
    chart.dispose();
});

test("a 100k snapshot retains every row and initially renders its latest 1000", () => {
    const spec = Spec(100000);
    spec.series = [];
    spec.markers = [];
    const chart = NewChart(spec);
    assert.equal(chart.getOption().series[0].data.length, 100000);
    assert.equal(chart.getModel().getSeriesByIndex(0).getData().count(), 1000);
    assert.equal(chart.getModel().getSeriesByIndex(1).getData().count(), 1000);
    chart.dispatchAction({type: "dataZoom", start: 0, end: 100});
    assert.equal(chart.getModel().getSeriesByIndex(0).getData().count(), 100000);
    chart.dispatchAction({type: "restore"});
    assert.equal(chart.getModel().getSeriesByIndex(0).getData().count(), 1000);
    chart.dispose();
});

test("controller calls real zoom/reset/group actions and cleans event handlers", () => {
    const spec = Spec(50);
    const chart = NewChart(spec);
    const environment = Environment();
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, environment);
    controller.ToggleGroup("Trend");
    assert.equal(controller.Selected().__pg_overlay_sma, true);
    controller.ToggleGroup("Trend");
    assert.equal(controller.Selected().__pg_overlay_sma, false);
    controller.SetBoxZoom(true);
    assert.equal(controller.boxZoom, true);
    chart.dispatchAction({type: "dataZoom", start: 30, end: 60});
    controller.FullRange();
    assert.equal(chart.getModel().getSeriesByIndex(0).getData().count(), 50);
    controller.Reset();
    assert.equal(controller.boxZoom, false);
    assert.equal(controller.Selected().__pg_overlay_sma, false);
    assert.match(controller.ExportPNG(), /^data:image\/png/);
    assert.throws(() => controller.ToggleGroup("missing"), /Unknown/);
    controller.Dispose();
    controller.Dispose();
    assert.equal(environment.disconnected, true);
    assert.equal(environment.events.size, 0);
    assert.equal(chart.isDisposed(), true);
});

test("responsive layout preserves zoom and selected overlays", () => {
    const spec = Spec(40);
    const chart = NewChart(spec);
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, Environment());
    controller.ToggleGroup("Trend");
    chart.dispatchAction({type: "dataZoom", start: 20, end: 70});
    const before = chart.getOption().dataZoom[0];
    chart.resize({width: 480, height: 600});
    controller.Resize();
    const after = chart.getOption().dataZoom[0];
    assert.equal(after.start, before.start);
    assert.equal(after.end, before.end);
    assert.equal(controller.Selected().__pg_overlay_sma, true);
    const graphics = chart.getOption().graphic[0].elements;
    assert.ok(graphics.some((element) => element.id === "brand-emblem"));
    assert.ok(!graphics.some((element) => element.id === "brand-wordmark"));
    const watermarks = graphics.filter((element) => element.id.startsWith("watermark-"));
    assert.equal(watermarks.length, 1);
    assert.equal(watermarks[0].id, "watermark-price");
    assert.equal(watermarks[0].style.x, 70);
    assert.equal(watermarks[0].style.opacity, 0.9);
    controller.Dispose();
});

test("missing overlays and annotation positions preserve their data semantics", () => {
    const spec = Spec();
    spec.markers = ["above", "center", "below"].map((position) => ({candle_index: 0, text: position,
        position, color: null}));
    const options = adapter.BuildOptions(spec, theme, branding, 1280, 760);
    assert.equal(options.series[2].data[0][1], null);
    assert.equal(options.series[2].connectNulls, false);
    assert.deepEqual(options.series[3].data.map((marker) => marker.value[1]), [105, 101.5, 98]);
    assert.equal(options.series[3].data[1].label.position, "inside");
    assert.equal(options.tooltip.renderMode, "richText");
    const tooltip = options.tooltip.formatter([{axisValue: Date.parse(spec.candles[1].datetime), seriesName: "__pg_overlay_sma"}]);
    assert.match(tooltip, /O 101\.00/);
    assert.match(tooltip, /SMA: 102\.00/);
});

test("extreme finite prices and volumes have finite real engine geometry", () => {
    const spec = Spec();
    spec.candles = spec.candles.map((candle) => ({...candle,
        open: -5e307, close: 5e307, low: -1e308, high: 1e308, volume: 1e308}));
    spec.series = [];
    const chart = NewChart(spec);
    const geometry = chart.getModel().getSeriesByIndex(0).getData().getItemLayout(0);
    assert.ok(geometry.ends.every((point) => point.every(Number.isFinite)));
    const options = chart.getOption();
    assert.equal(options.yAxis[0].axisLabel.formatter(1), "1.00e+308");
    assert.equal(options.yAxis[0].axisPointer.label.formatter({value: -1}), "-1.00e+308");
    chart.dispose();
});

test("branding resolves only after both images decode and failures reject", async () => {
    const images = [];
    const environment = {Image: class {constructor() {images.push(this);}}};
    let settled = false;
    const loading = adapter.LoadBranding({wordmark: "data:wordmark", emblem: "data:emblem"}, environment)
        .then((value) => {settled = true; return value;});
    images[0].onload();
    await Promise.resolve();
    assert.equal(settled, false);
    images[1].onload();
    const loaded = await loading;
    assert.equal(loaded.wordmark, images[0]);
    assert.equal(loaded.emblem, images[1]);
    const rejected = adapter.LoadBranding({wordmark: "broken"}, environment);
    images[2].onerror();
    await assert.rejects(rejected, /branding image/);
});

test("constant extreme domains label padded ticks without Infinity or false zero", () => {
    for (const value of [Number.MAX_VALUE, -Number.MAX_VALUE, 1e-308]) {
        const spec = Spec(1);
        spec.candles[0] = {...spec.candles[0], open: value, high: value, low: value, close: value};
        spec.series = [];
        spec.markers = [];
        const chart = NewChart(spec);
        const axis = chart.getModel().getComponent("yAxis", 0).axis;
        const formatter = chart.getOption().yAxis[0].axisLabel.formatter;
        const labels = axis.scale.getTicks().map((tick) => formatter(tick.value));
        assert.ok(labels.every((label) => !/Infinity|NaN/.test(label)));
        assert.ok(labels.some((label) => /e[-+]\d+/.test(label)));
        chart.dispose();
    }
});

test("unknown schemas fail closed before chart configuration", () => {
    assert.throws(() => adapter.BuildOptions({...Spec(), schema_version: 99}, theme, branding, 1280, 760), /schema/);
});

test("a hidden extreme overlay fails clearly instead of blanking ordinary prices", () => {
    const spec = Spec();
    spec.series[0].values = [1e308, 1e308, 1e308];
    assert.throws(() => adapter.BuildOptions(spec, theme, branding, 1280, 760), /rescale prices\/overlays/);
});

test("date labels preserve extended years and millisecond input precision", () => {
    const spec = Spec();
    spec.candles[1].datetime = "2026-01-01T00:00:00.001Z";
    spec.candles[2].datetime = "2026-01-01T00:00:00.002Z";
    const options = adapter.BuildOptions(spec, theme, branding, 1280, 760);
    const formatter = options.xAxis[1].axisLabel.formatter;
    assert.equal(formatter(Date.parse(spec.candles[1].datetime)), "2026-01-01\n00:00:00.001 UTC");
    assert.equal(formatter(Date.parse("+010000-01-01T00:00:00.000Z")), "+010000-01-01\n00:00:00.000 UTC");
});

test("accessible buttons wire real actions and group names stay plain text", () => {
    function Element(action) {
        return {dataset: {action}, attributes: {}, listeners: new Map(), children: [], textContent: "",
            addEventListener(type, handler) {this.listeners.set(type, handler);},
            removeEventListener(type) {this.listeners.delete(type);},
            setAttribute(key, value) {this.attributes[key] = value;},
            appendChild(child) {this.children.push(child);},
            click() {this.listeners.get("click")?.();}};
    }
    const spec = Spec(30);
    spec.series[0].group = '<img src="https://untrusted.example/">';
    spec.stress = spec.candles.map(() => [null, null, null]);
    spec.pressure = spec.candles.map(() => [null, null, null]);
    const chart = NewChart(spec);
    const environment = Environment();
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, environment);
    const buttons = ["pan", "box", "reset", "full", "export", "stress", "pressure"].map(Element);
    const groups = Element();
    const series = Element();
    const volumeScale = Element();
    const priceScale = Element();
    const selectors = {"[data-groups]": groups, "[data-series]": series, "[data-volume-scale]": volumeScale, "[data-price-scale]": priceScale,
        '[data-action="box"]': buttons[1]};
    const controls = {querySelectorAll: () => buttons, querySelector: (selector) => selectors[selector]};
    const created = [];
    environment.document = {createElement: (name) => {const element = Element();
        element.tagName = name; created.push(element); return element;}};
    const status = Element();
    adapter.AttachControls(controller, controls, status, environment);
    volumeScale.value = "logarithmic";
    volumeScale.listeners.get("change")();
    assert.equal(controller.volumeMode, "logarithmic");
    assert.equal(status.textContent, "Volume scale: logarithmic.");
    priceScale.value = "compressed";
    priceScale.listeners.get("change")();
    assert.equal(controller.priceMode, "compressed");
    assert.equal(status.textContent, "Price scale: compressed.");
    buttons[6].click();
    assert.equal(buttons[5].attributes["aria-pressed"], "false");
    assert.equal(buttons[6].attributes["aria-pressed"], "true");
    assert.match(status.textContent, /Bulls\/Bears/);
    buttons[5].click();
    assert.equal(buttons[5].attributes["aria-pressed"], "true");
    assert.equal(buttons[6].attributes["aria-pressed"], "false");
    buttons[6].click();
    buttons[1].click();
    assert.equal(controller.boxZoom, true);
    assert.equal(buttons[1].attributes["aria-pressed"], "true");
    chart.dispatchAction({type: "takeGlobalCursor", key: "dataZoomSelect", dataZoomSelectActive: false});
    assert.equal(buttons[1].attributes["aria-pressed"], "false");
    assert.equal(groups.children[0].textContent, spec.series[0].group);
    assert.equal(groups.children[0].children.length, 0);
    assert.match(groups.children[0].title, /Toggle/);
    assert.equal(series.children[0].textContent, "Candles");
    series.children[0].click();
    assert.equal(controller.Selected().__pg_price, false);
    groups.children[0].click();
    assert.equal(controller.Selected().__pg_overlay_sma, true);
    buttons[2].click();
    assert.equal(controller.Selected().__pg_overlay_sma, false);
    assert.equal(controller.volumeMode, "logarithmic");
    assert.equal(buttons[5].attributes["aria-pressed"], "true");
    assert.equal(buttons[6].attributes["aria-pressed"], "false");
    buttons[4].click();
    assert.equal(created.at(-1).download, "pricegenerator-chart.png");
    assert.match(created.at(-1).href, /^data:image\/png/);
    assert.equal(status.textContent, "PNG exported.");
    controller.Dispose();
    assert.ok(buttons.every((button) => button.listeners.size === 0));
    assert.equal(volumeScale.listeners.size, 0);
    assert.equal(priceScale.listeners.size, 0);
});


test("tooltips format count and fractional volume without full-series guide clutter", () => {
    const spec = Spec();
    spec.candles[0].volume = 1286;
    spec.candles[1].volume = 1286.2482371783417;
    spec.series.push({...spec.series[0], key: "close-max", label: "Maximum close",
        group: "Close limits and trends", values: [105, 105, 105]});
    const options = adapter.BuildOptions(spec, theme, branding, 1280, 760);
    const tooltip = (index) => options.tooltip.formatter([{axisValue: Date.parse(spec.candles[index].datetime),
        seriesName: "__pg_overlay_close-max"}]);
    assert.match(tooltip(0), /2026-01-01 00:00:00 UTC/);
    assert.match(tooltip(0), /Volume 1,286/);
    assert.match(tooltip(1), /Volume 1286\.2482371783417$/);
    assert.doesNotMatch(tooltip(0), /Maximum close/);
    assert.equal(options.yAxis[1].minInterval, 0);
    spec.candles[1].volume = 1;
    assert.equal(adapter.BuildOptions(spec, theme, branding, 1280, 760).yAxis[1].minInterval, 1);
});

test("volume autoscale follows the visible window with hysteresis and an independent manual override", () => {
    const spec = Spec(40);
    spec.candles.forEach((candle) => {candle.volume = 100;});
    spec.candles[10].volume = 900;
    spec.candles[22].volume = 1500;
    spec.candles[38].volume = 2500;
    spec.stress = spec.candles.map(() => [0.5, 1, 1]);
    spec.pressure = spec.candles.map(() => [0, 0, 0]);
    const chart = NewChart(spec);
    const environment = {...Environment(), document: {createElement: () => Canvas()}};
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, environment);
    const time = (index) => Date.parse(spec.candles[index].datetime);
    const zoomTo = (end) => chart.dispatchAction({type: "dataZoom", startValue: time(0), endValue: time(end)});
    const volume = () => chart.getOption().series[1].data;
    const window = () => chart.getOption().dataZoom[0].endValue;
    const label = () => chart.getOption().graphic[0].elements.find(({id}) => id === "volume-scale-label").style.text;
    try {
        assert.equal(controller.volumeMode, "logarithmic");
        assert.equal(label(), "Volume (logarithmic)");
        assert.equal(volume()[38].value[1], Math.log1p(2500));
        assert.equal(chart.getOption().yAxis[1].axisPointer.label.formatter({value: Math.log1p(2500)}), "2,500");
        zoomTo(27);
        assert.equal(controller.volumeMode, "logarithmic", "15× retains logarithmic mode");
        zoomTo(18);
        assert.equal(controller.volumeMode, "linear", "9× returns to linear");
        assert.equal(volume()[10].value[1], 900);
        zoomTo(27);
        assert.equal(controller.volumeMode, "linear", "15× retains linear mode");
        assert.equal(controller.PreviousZoom(), true);
        assert.equal(window(), time(18));
        assert.equal(controller.PreviousZoom(), true);
        assert.equal(window(), time(27));
        controller.FullRange();
        assert.equal(controller.volumeMode, "logarithmic");

        zoomTo(18);
        controller.ToggleGroup("Trend");
        controller.SetVolumeScale("logarithmic");
        controller.SetFuzzyMode("pressure");
        controller.SetTheme({...theme, background: "#ffffff"});
        controller.Resize();
        assert.equal(controller.volumeMode, "logarithmic");
        assert.equal(controller.fuzzyMode, "pressure");
        assert.equal(controller.Selected().__pg_overlay_sma, true);
        assert.equal(window(), time(18));
        assert.equal(label(), "Volume (logarithmic)");
        assert.equal(volume()[10].value[1], Math.log1p(900));
        for (const axis of [1, 2]) {
            assert.equal(chart.convertToPixel({xAxisIndex: axis}, time(10)), chart.convertToPixel({xAxisIndex: 0}, time(10)));
        }
        controller.SetVolumeScale("linear");
        controller.Reset();
        assert.equal(controller.volumeMode, "linear", "Reset keeps the manual override even when the spike returns");
        assert.equal(label(), "Volume (linear)");
        assert.equal(volume()[38].value[1], 2500);
        assert.equal(controller.fuzzyMode, "stress");
        assert.equal(controller.Selected().__pg_overlay_sma, false);
        controller.SetVolumeScale("auto");
        assert.equal(controller.volumeMode, "logarithmic");
        assert.equal(volume()[38].value[1], Math.log1p(2500));
    } finally {
        controller.Dispose();
    }
});

test("volume scale handles zero, short, sparse, fractional, ordinary and multiple-spike input", () => {
    const cases = [
        {name: "all zero", values: Array(20).fill(0), automatic: "linear"},
        {name: "sparse", values: [...Array(18).fill(0), 0.125, 100000], automatic: "linear"},
        {name: "short", values: [0.125], automatic: "linear"},
        {name: "ordinary", values: Array.from({length: 40}, (_, index) => 100 + index), automatic: "linear"},
        {name: "fractional", values: [...Array(18).fill(0.00125), 0, 12.5], automatic: "logarithmic"},
        {name: "two spikes", values: [...Array(18).fill(0.25), 6, 12], automatic: "logarithmic"},
        {name: "sustained high volume", values: [...Array(18).fill(0.25), 6, 8, 12], automatic: "linear"},
        {name: "extreme fractional", values: [...Array(19).fill(1e-300), 1e308], automatic: "logarithmic"},
    ];
    for (const {name, values, automatic} of cases) {
        const spec = Spec(values.length);
        if (values.length < 2) spec.markers = [];
        values.forEach((value, index) => {spec.candles[index].volume = value;});
        const chart = NewChart(spec);
        const controller = adapter.CreateController(chart, spec, theme, branding, {}, Environment());
        try {
            assert.equal(controller.volumeMode, automatic, name);
            controller.SetVolumeScale("logarithmic");
            assert.equal(controller.volumeMode, "logarithmic", name);
            const options = chart.getOption();
            const data = chart.getModel().getSeriesByIndex(1).getData();
            assert.equal(data.count(), values.length, name);
            assert.equal(options.yAxis[1].axisLabel.formatter(0), "0", name);
            for (const [index, raw] of values.entries()) {
                const plotted = options.series[1].data[index].value[1];
                assert.ok(Number.isFinite(plotted) && (raw === 0 ? plotted === 0 : plotted > 0), name);
                assert.ok(Number.isFinite(data.getItemLayout(index).height), name);
                if (raw === 0) assert.equal(Math.abs(data.getItemLayout(index).height), 0, name);
                assert.equal(spec.candles[index].volume, raw, name);
                const tooltip = options.tooltip[0].formatter([{axisValue: Date.parse(spec.candles[index].datetime)}]);
                const displayed = Number(tooltip.split("Volume ").at(-1).replaceAll(",", ""));
                assert.equal(displayed, raw, name);
            }
        } finally {
            controller.Dispose();
        }
    }
});

test("isolated wicks or an extreme body leave the ordinary price band visible in original units", () => {
    for (const kind of ["upper", "lower", "body", "signed"]) {
        const spec = PriceScaleFixture(kind);
        const original = JSON.stringify(spec);
        const chart = NewChart(spec);
        const controller = adapter.CreateController(chart, spec, theme, branding, {}, Environment());
        const data = (series) => chart.getOption().series[series].data;
        const y = (value) => chart.convertToPixel({yAxisIndex: 0}, value);
        const ordinaryHeight = () => Math.abs(y(data(0)[0][3]) - y(data(0)[0][4]));
        const inspect = (index) => chart.getOption().tooltip[0].formatter([{axisValue: Date.parse(spec.candles[index].datetime),
            seriesName: "__pg_price"}]);
        try {
            assert.equal(controller.priceMode, "compressed", kind);
            assert.equal(controller.volumeMode, "logarithmic", kind);
            const displayed = ordinaryHeight();
            assert.ok(displayed > 20, `${kind} ordinary candle must be visible`);
            const spike = spec.candles[158];
            const extremeValue = kind === "signed" || kind === "lower" ? spike.low : spike.high;
            const position = data(0)[158][kind === "signed" || kind === "lower" ? 3 : 4];
            assert.ok(Number.isFinite(y(position)), kind);
            const cross = chart.getOption().yAxis[0].axisPointer.label.formatter;
            assert.equal(Number(cross({value: chart.convertFromPixel({yAxisIndex: 0}, y(position))})), extremeValue, kind);
            assert.ok(inspect(158).includes(kind === "signed" ? "-100000000.00" : kind === "lower" ? "1.00e-100" : "100000000.00"));
            assert.equal(data(2)[12][1], data(0)[12][1], "The overlay must project the same source price to the same point");
            assert.equal(data(3)[0].value[1], data(0)[158][4], "The marker must use the transformed candle high");
            const volume = data(1);
            controller.SetPriceScale("linear");
            assert.equal(controller.priceMode, "linear", kind);
            assert.deepEqual(data(1), volume, "Price scale must not change volume geometry");
            assert.ok(ordinaryHeight() < (kind === "lower" ? 10 : 1), `${kind} manual linear must reproduce the loss of height`);
            assert.equal(JSON.stringify(spec), original, "Changing the display scale altered source data");
        } finally {
            controller.Dispose();
        }
    }
});

test("compressed projection is reversible on both sides and through zero across extreme numeric ranges", () => {
    const scale = CompressedProjection({lower: -2, upper: 3, logWidth: Math.log(5)});
    const values = [-1e308, -50000, -2.01, -2, -1, 0, 1, 3, 3.01, 40000, 1e308];
    const positions = values.map(scale.project);
    assert.ok(positions.every((value, index) => Number.isFinite(value) && (index === 0 || value > positions[index - 1])));
    for (const [index, raw] of values.entries()) {
        assert.ok(Math.abs((scale.unproject(positions[index]) - raw) / (raw || 1)) < 1e-11, String(raw));
    }
    const tiny = CompressedProjection({lower: 0, upper: 1e-301, logWidth: Math.log(1e-301)});
    for (const raw of [-1e308, -1e-302, 0, 5e-302, 1e-301, 1e308]) {
        const projected = tiny.project(raw);
        const restored = tiny.unproject(projected);
        assert.ok(Number.isFinite(projected));
        assert.ok(Math.abs((restored - raw) / (raw || 1)) < 1e-11, String(raw));
    }
});

test("an isolated finite high can coexist with a tiny ordinary source band", () => {
    const spec = PriceScaleFixture("ordinary");
    spec.series = [];
    spec.candles.forEach((candle) => {
        for (const key of ["open", "high", "low", "close"]) candle[key] *= 1e-302;
    });
    spec.candles[158].high = 1e308;
    const chart = NewChart(spec);
    try {
        const options = chart.getOption();
        const price = options.series[0].data;
        assert.ok(price.every((item) => item.every(Number.isFinite)));
        assert.equal(Number(options.yAxis[0].axisLabel.formatter(price[158][4])), 1e308);
        const height = Math.abs(chart.convertToPixel({yAxisIndex: 0}, price[0][3]) -
            chart.convertToPixel({yAxisIndex: 0}, price[0][4]));
        assert.ok(height > 0.5, "The original band must remain separable from the high wick");
    } finally {
        chart.dispose();
    }
});

test("automatic price scale responds to the visible window and preserves manual choices through state changes", () => {
    for (const kind of ["shift", "trend"]) {
        const spec = PriceScaleFixture(kind);
        const timestamps = spec.candles.map(({datetime}) => Date.parse(datetime));
        assert.equal(ChoosePriceBand(spec.candles, timestamps, {startValue: timestamps[0], endValue: timestamps.at(-1)},
            "auto", false), null, `${kind} is a sustained move`);
    }
    const spec = PriceScaleFixture("upper");
    const chart = NewChart(spec);
    const environment = {...Environment(), document: {createElement: () => Canvas()}};
    const controller = adapter.CreateController(chart, spec, theme, branding, {}, environment);
    const time = (index) => Date.parse(spec.candles[index].datetime);
    const zoom = (index) => chart.dispatchAction({type: "dataZoom", startValue: time(0), endValue: time(index)});
    try {
        zoom(130);
        assert.equal(controller.priceMode, "linear");
        assert.equal(controller.volumeMode, "linear");
        assert.equal(controller.PreviousZoom(), true);
        assert.equal(controller.priceMode, "compressed");
        controller.SetVolumeScale("linear");
        controller.SetPriceScale("compressed");
        zoom(130);
        controller.ToggleGroup("Trend");
        controller.SetFuzzyMode("pressure");
        controller.SetTheme({...theme, background: "#ffffff"});
        controller.Resize();
        assert.equal(controller.priceMode, "compressed");
        assert.equal(controller.volumeMode, "linear");
        assert.equal(controller.fuzzyMode, "pressure");
        assert.equal(controller.Selected().__pg_overlay_mean, true);
        assert.equal(chart.getOption().dataZoom[0].endValue, time(130));
        assert.equal(chart.convertToPixel({xAxisIndex: 0}, time(12)), chart.convertToPixel({xAxisIndex: 2}, time(12)));
        controller.SetPriceScale("linear");
        controller.Reset();
        assert.equal(controller.priceMode, "linear");
        assert.equal(controller.volumeMode, "linear");
        controller.SetPriceScale("auto");
        assert.equal(controller.priceMode, "compressed");
    } finally {
        controller.Dispose();
    }
});

test("price band uses distinct entry and exit thresholds near the same visible range", () => {
    const spec = PriceScaleFixture("ordinary");
    const timestamps = spec.candles.map(({datetime}) => Date.parse(datetime));
    const window = {startValue: timestamps[0], endValue: timestamps.at(-1)};
    const typical = ChoosePriceBand(spec.candles, timestamps, window, "compressed");
    spec.candles[158].high = typical.minimum + 6 * (typical.upper - typical.lower);
    assert.equal(ChoosePriceBand(spec.candles, timestamps, window, "auto", false), null);
    assert.ok(ChoosePriceBand(spec.candles, timestamps, window, "auto", true));
    spec.candles[158].high = typical.minimum + 3 * (typical.upper - typical.lower);
    assert.equal(ChoosePriceBand(spec.candles, timestamps, window, "auto", true), null);
});
