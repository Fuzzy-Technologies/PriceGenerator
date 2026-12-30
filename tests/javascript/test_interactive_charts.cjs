/* Execute the actual vendored ECharts model plus a deterministic drawing surface. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../..");
const adapter = require(path.join(root, "pricegenerator/rendering/assets/interactive.js"));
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
    const selectors = {"[data-groups]": groups, "[data-series]": series, '[data-action="box"]': buttons[1]};
    const controls = {querySelectorAll: () => buttons, querySelector: (selector) => selectors[selector]};
    const created = [];
    environment.document = {createElement: (name) => {const element = Element();
        element.tagName = name; created.push(element); return element;}};
    const status = Element();
    adapter.AttachControls(controller, controls, status, environment);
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
    assert.equal(buttons[5].attributes["aria-pressed"], "true");
    assert.equal(buttons[6].attributes["aria-pressed"], "false");
    buttons[4].click();
    assert.equal(created.at(-1).download, "pricegenerator-chart.png");
    assert.match(created.at(-1).href, /^data:image\/png/);
    assert.equal(status.textContent, "PNG exported.");
    controller.Dispose();
    assert.ok(buttons.every((button) => button.listeners.size === 0));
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
    assert.match(tooltip(1), /Volume 1286\.2482$/);
    assert.doesNotMatch(tooltip(0), /Maximum close/);
    assert.equal(options.yAxis[1].minInterval, 0);
    spec.candles[1].volume = 1;
    assert.equal(adapter.BuildOptions(spec, theme, branding, 1280, 760).yAxis[1].minInterval, 1);
});

test("multiscale redraw projects only the latest UTC range and keeps the selected overlays", () => {
    const source = Spec(80);
    const interval = 3600000;
    const time = (index) => Date.parse(source.candles[index].datetime);
    const bounds = {startValue: time(0) - interval / 2, endValue: time(79) + interval / 2, interval};
    const requests = new Map();
    const rendered = [];
    let nextRequest = 0;
    let accessible = "";
    const viewport = {bounds, Project(range, pixels) {
        rendered.push({range, pixels});
        const indices = source.candles.flatMap((candle, index) => {
            const milliseconds = Date.parse(candle.datetime);
            return milliseconds >= range.startValue && milliseconds <= range.endValue ? [index] : [];
        });
        return {...source, candles: indices.map((index) => source.candles[index]), markers: [],
            series: source.series.map((series) => ({...series, values: indices.map((index) => series.values[index])})),
            viewport: {...bounds, overview: [[time(0), 102], [time(79), 105]], label: `${indices.length} original candles`}};
    }};
    const initial = viewport.Project(bounds);
    const chart = NewChart(initial);
    const container = {setAttribute(_name, value) {accessible = value;}, addEventListener() {}, removeEventListener() {}};
    const environment = {...Environment(), requestAnimationFrame(action) {
        requests.set(++nextRequest, action);
        return nextRequest;
    }, cancelAnimationFrame(id) {requests.delete(id);}};
    const controller = adapter.CreateController(chart, initial, theme, branding, container, environment, viewport, {});
    try {
        controller.ToggleGroup("Trend");
        chart.dispatchAction({type: "dataZoom", startValue: time(15), endValue: time(22)});
        chart.dispatchAction({type: "dataZoom", startValue: time(35), endValue: time(43)});
        assert.equal(requests.size, 1, "One frame must batch multiple viewport requests");
        requests.values().next().value();
        assert.deepEqual(rendered.at(-1).range, {startValue: time(35), endValue: time(43)});
        assert.equal(chart.getModel().getSeriesByIndex(0).getData().count(), 9);
        assert.equal(chart.getOption().series[0].data[0][0], time(35));
        assert.equal(controller.Selected().__pg_overlay_sma, true);
        assert.match(accessible, /9 original candles/);
        assert.equal(chart.getOption().graphic[0].elements.filter(({id}) => id === "viewport-overview").length, 1);
        assert.equal(chart.getOption().yAxis[0].axisLabel.formatter(5e11), "5.00e+11");
        assert.equal(controller.ToggleReduced(), true);
        assert.equal(rendered.at(-1).pixels, 128);
        assert.match(accessible, /Reduced view · 9 original candles/);
    } finally {
        controller.Dispose();
    }
});
