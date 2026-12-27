/* Offline study only. The public HTML adapter and its limits are unchanged. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const {performance} = require("node:perf_hooks");
const {CreateHarness} = require("./chart_runtime/canvas_environment.cjs");
const STRIDE = 7;

function View(source, first, stop, budget) {
    const count = source.length / STRIDE;
    if (![count, first, stop, budget].every(Number.isSafeInteger) ||
        first < 0 || first >= stop || stop > count || budget < 1) {
        throw new RangeError("Invalid source, half-open viewport or row budget");
    }
    const width = Math.ceil((stop - first) / budget);
    const rows = [];
    for (let begin = first; begin < stop; begin += width) {
        const end = Math.min(begin + width, stop);
        const tail = (end - 1) * STRIDE;
        let high = -Infinity, low = Infinity, volume = 0;
        for (let i = begin * STRIDE; i < end * STRIDE; i += STRIDE) {
            high = Math.max(high, source[i + 2]);
            low = Math.min(low, source[i + 3]);
            const value = source[i + 5];
            if (!Number.isSafeInteger(value) || value < 0 || !Number.isSafeInteger(volume + value)) {
                throw new RangeError("This experiment requires exact count-volume buckets");
            }
            volume += value;
        }
        // Keep the source indicator at the last observation, including its original warmup.
        const sma = source[tail + 6];
        rows.push([source[tail], source[begin * STRIDE + 1], source[tail + 4], low, high, volume,
            Number.isNaN(sma) ? null : sma]);
    }
    return {width, rows};
}

function Verify(source, first, stop, view) {
    let high = -Infinity, low = Infinity, total = 0n;
    for (let i = first; i < stop; i++) {
        high = Math.max(high, source[i * STRIDE + 2]);
        low = Math.min(low, source[i * STRIDE + 3]);
        total += BigInt(source[i * STRIDE + 5]);
    }
    assert.equal(view.rows.reduce((sum, row) => sum + BigInt(row[5]), 0n), total);
    assert.equal(Math.max(...view.rows.map(row => row[4])), high);
    assert.equal(Math.min(...view.rows.map(row => row[3])), low);
    for (const [k, row] of view.rows.entries()) {
        const start = first + k * view.width;
        const tail = (Math.min(start + view.width, stop) - 1) * STRIDE;
        assert.equal(row[0], source[tail]);
        assert.equal(row[1], source[start * STRIDE + 1]);
        assert.equal(row[2], source[tail + 4]);
        assert.equal(row[6], Number.isNaN(source[tail + 6]) ? null : source[tail + 6]);
        if (view.width === 1) assert.deepEqual(row.slice(3, 6), [source[tail + 3], source[tail + 2], source[tail + 5]]);
    }
}

function Draw(chart, rows) {
    const axis = rows.map(row => String(row[0]));
    chart.setOption({animation: false,
        grid: [{top: 20, bottom: 160}, {height: 100, bottom: 35}],
        xAxis: [0, 1].map(gridIndex => ({gridIndex, type: "category", data: axis})),
        yAxis: [0, 1].map(gridIndex => ({gridIndex, type: "value", scale: true})),
        series: [
            {type: "candlestick", large: false, progressive: 0, data: rows.map(row => row.slice(1, 5))},
            {type: "line", showSymbol: false, progressive: 0, data: rows.map(row => row[6])},
            {type: "bar", xAxisIndex: 1, yAxisIndex: 1, large: false, progressive: 0, data: rows.map(row => row[5])}
        ]}, {notMerge: true});
    chart.getZr().flush();
}

function Main(file) {
    if (os.endianness() !== "LE") throw new Error("The generated study fixture is little-endian");
    const bytes = fs.readFileSync(file);
    const source = new Float64Array(bytes.buffer, bytes.byteOffset, bytes.byteLength / 8);
    const n = source.length / STRIDE;
    const middle = Math.floor(n / 2);
    const actions = [["overview", 0, n], ["zoom", middle, middle + 250],
        ["pan", middle + 127, middle + 377], ["edge", 19, n - 17], ["reset", 0, n]];
    const harness = CreateHarness();
    const chart = harness.runtime.init(harness.Canvas(1280, 720), null, {renderer: "canvas"});
    const report = {rows: n, source_bytes: bytes.byteLength, node: process.version, echarts: harness.engine.version,
        platform: os.platform(), cpu: os.cpus()[0].model, actions: {}};
    try {
        for (let pass = 0; pass <= 5; pass++) {
            for (const [name, first, stop] of actions) {
                const started = performance.now();
                const view = View(source, first, stop, 1000);
                const reduced = performance.now();
                Draw(chart, view.rows);
                const rendered = performance.now();
                for (let i = 0; i < 3; i++) {
                    assert.equal(chart.getModel().getSeriesByIndex(i).getData().count(), view.rows.length);
                }
                if (!pass) {
                    Verify(source, first, stop, view);
                    report.actions[name] = {width: view.width, drawn: view.rows.length,
                        view_json_bytes: Buffer.byteLength(JSON.stringify(view.rows)), reduce_ms: [], total_ms: []};
                } else {
                    report.actions[name].reduce_ms.push(reduced - started);
                    report.actions[name].total_ms.push(rendered - started);
                }
            }
        }
        report.node_peak_rss_bytes = process.resourceUsage().maxRSS * 1024;
        console.log(JSON.stringify(report));
    } finally {
        chart.dispose();
    }
}

if (require.main === module) Main(process.argv[2]);
module.exports = {View};
