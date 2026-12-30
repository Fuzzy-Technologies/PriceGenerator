/* Run with node --test tests/javascript/test_multiscale_study.cjs. */
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {View} = require("../../tools/multiscale_study.cjs");

const input = Float64Array.from([
    0, 1, 200, 0.1, 3, 100, NaN,
    60, 3, 9, 2, 4, 7, NaN,
    120, 4, 10, 3, 7, 42, NaN,
    180, 7, 8, 1, 6, 12, 4.5,
    240, 6, 12, 3, 9, 31, 8,
    300, 9, 11, 6, 8, 20, 7.25,
    360, 8, 50, 0.2, 10, 500, 7.75
]);

test("Aggregate only inside the window and preserve the source indicator at each bucket end", () => {
    assert.deepEqual(View(input, 1, 6, 3), {width: 2, rows: [
        [120, 3, 7, 2, 10, 49, null],
        [240, 7, 9, 1, 12, 43, 8],
        [300, 9, 8, 6, 11, 20, 7.25]
    ]});
});

test("Zoom restores exact price, count and indicator samples at the threshold", () => {
    assert.deepEqual(View(input, 2, 4, 2), {width: 1, rows: [
        [120, 4, 7, 3, 10, 42, null], [180, 7, 6, 1, 8, 12, 4.5]
    ]});
    assert.equal(View(input, 0, 7, 6).width, 2);
    assert.deepEqual(View(input, 0, 7, 1).rows, [[360, 1, 10, 0.1, 200, 712, 7.75]]);
});

test("Reject invalid windows, unsupported volume and loss of integer precision", () => {
    for (const args of [[-1, 1, 1], [1, 1, 1], [1, 8, 1], [1, 6, 0], [1.5, 6, 1]]) {
        assert.throws(() => View(input, ...args), RangeError);
    }
    for (const value of [-1, 0.1, NaN, Number.MAX_SAFE_INTEGER]) {
        const altered = input.slice();
        altered[5] = value;
        assert.throws(() => View(altered, 0, 2, 1), RangeError);
    }
});

require("./test_visible_range.cjs");

test("packed volume overflow falls back to bounded original candles and recovers on zoom", () => {
    globalThis.PriceGeneratorVisibleRange = require("../../pricegenerator/rendering/assets/visible_range.js");
    require("../../pricegenerator/rendering/assets/multiscale.js");
    const time = (index) => Date.UTC(2026, 0, 1) + index * 60000;
    const packed = Buffer.alloc(4000 * 7 * 8);
    for (let index = 0; index < 4000; index += 1) {
        const volume = index >= 2000 && index <= 2010 ? Number.MAX_VALUE : .125;
        const values = [time(index), -2, -1, -3, -1.5, volume, index + .5];
        values.forEach((value, column) => packed.writeDoubleLE(value, (index * 7 + column) * 8));
    }

    const input = {textContent: packed.toString("base64"), remove() {}};
    const chart = globalThis.PriceGeneratorMultiscale.Open({series: [{key: "test"}], markers: []}, input);
    const fallback = chart.Project(chart.bounds, 128);
    assert.equal(fallback.candles.length, 128);
    assert.equal(Date.parse(fallback.candles[0].datetime), time(3872));
    assert.equal(fallback.series[0].values[127], 3999.5);
    assert.match(fallback.viewport.label, /last 128 of 4,000 original candles/);
    assert.match(fallback.viewport.notice, /Volume totals exceed the finite chart range/);
    assert.deepEqual(fallback.viewport.overview.at(-1), [time(3999), -1.5]);
    assert.equal(chart.Project(chart.bounds, 128), fallback);

    const extremes = {startValue: time(2000), endValue: time(2010)};
    const pureOverflow = chart.Project(extremes, 3);
    assert.equal(pureOverflow.candles.length, 3);
    assert.match(pureOverflow.viewport.label, /last 3 of 11 original candles/);
    assert.equal(Date.parse(pureOverflow.candles[0].datetime), time(2008));
    assert.ok(pureOverflow.candles.every((candle) => candle.volume === Number.MAX_VALUE && candle.bucket === null));

    const exact = chart.Project(extremes, 128);
    assert.equal(exact.candles.length, 11);
    assert.equal(exact.viewport.notice, "");
    assert.ok(exact.candles.every((candle) => candle.volume === Number.MAX_VALUE && candle.bucket === null));

    const ordinary = chart.Project({startValue: time(0), endValue: time(999)}, 128);
    assert.equal(ordinary.candles.length, 128);
    assert.equal(ordinary.viewport.notice, "");
    assert.equal(ordinary.candles.reduce((count, row) => count + (row.bucket?.barCount ?? 1), 0), 1000);
    assert.equal(ordinary.candles.reduce((total, row) => total + row.volume, 0), 125);
});

test("every viewport uses the positive median of the original volume observations", () => {
    globalThis.PriceGeneratorVisibleRange = require("../../pricegenerator/rendering/assets/visible_range.js");
    require("../../pricegenerator/rendering/assets/multiscale.js");
    const time = (index) => Date.UTC(2026, 0, 1) + index * 60000;
    for (const [volumes, expected] of [
        [[...Array(20).fill(10), ...Array(80).fill(1000)], 10],
        [[8, 0, 2, 0, 104, 52], .3],
        [[0, .125, 0, 0, 0], .00125],
        [[0, 0, 0, 0], 1],
        [[0, Number.MIN_VALUE, 0, 0], Number.MIN_VALUE],
        [[0, Number.MAX_VALUE, Number.MAX_VALUE, 0], Number.MAX_VALUE / 100],
    ]) {
        const packed = Buffer.alloc(volumes.length * 6 * 8);
        volumes.forEach((volume, index) => {
            const row = [time(index), 100, 103, 99, 102, volume];
            row.forEach((value, column) => packed.writeDoubleLE(value, (index * 6 + column) * 8));
        });
        const source = {textContent: packed.toString("base64"), remove() {}};
        const chart = globalThis.PriceGeneratorMultiscale.Open({series: [], markers: []}, source);
        const zoom = {startValue: time(0), endValue: time(Math.min(volumes.length - 2, 19))};
        for (const view of [chart.Project(chart.bounds, 512), chart.Project(chart.bounds, 2), chart.Project(zoom, 512)]) {
            assert.equal(view.viewport.volumeReference, expected, view.viewport.label);
        }
        assert.deepEqual(chart.Project(chart.bounds, 512).candles.map(({volume}) => volume), volumes);
    }
});
