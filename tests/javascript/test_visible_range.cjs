/* Loaded from the multiscale study suite in the chart runtime gate. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {CreateVisibleRange} = require("../../pricegenerator/rendering/assets/visible_range.js");

const input = Float64Array.from([
    0, 1, 200, 0.1, 3, 100, NaN, 0.5,
    60, 3, 9, 2, 4, 7, NaN, NaN,
    120, 4, 10, 3, 7, 42, NaN, 1.5,
    180, 7, 8, 1, 6, 12, 4.5, 0.5,
    910, 6, 12, 3, 9, 31, 8, 3.5,
    950, 9, 11, 6, 8, 20, 7.25, NaN,
    1000, 8, 50, 0.2, 10, 500, 7.75, 4.5,
]);

function Digest(source) {
    return createHash("sha256").update(Buffer.from(source.buffer, source.byteOffset, source.byteLength)).digest("hex");
}

function VerifyCounts(source, stride, view) {
    const offset = (index, column) => source[index * stride + column];
    const selected = [];
    for (let index = 0; index < source.length / stride; index += 1) {
        if (offset(index, 0) >= view.start && offset(index, 0) <= view.end) selected.push(index);
    }
    assert.equal(view.barCount, selected.length);
    let next = selected[0];
    let total = 0n;
    for (const row of view.rows) {
        const last = row.endIndex - 1;
        assert.equal(row.firstIndex, next);
        assert.equal(row.barCount, row.endIndex - row.firstIndex);
        assert.equal(row.aggregate, row.barCount > 1);
        assert.equal(row.firstTime, offset(next, 0));
        assert.equal(row.lastTime, offset(last, 0));
        assert.equal(row.open, offset(next, 1));
        assert.equal(row.close, offset(last, 4));
        let high = -Infinity, low = Infinity, volume = 0n;
        for (let index = next; index <= last; index += 1) {
            high = Math.max(high, offset(index, 2));
            low = Math.min(low, offset(index, 3));
            volume += BigInt(offset(index, 5));
        }
        assert.equal(row.high, high);
        assert.equal(row.low, low);
        assert.equal(BigInt(row.volumeExact ?? row.volume), volume);
        assert.deepEqual(row.series, Array.from({length: stride - 6}, (_, i) => {
            const value = offset(last, i + 6);
            return Number.isNaN(value) ? null : value;
        }));
        total += volume;
        next = row.endIndex;
    }
    if (selected.length) assert.equal(next, selected.at(-1) + 1);
    assert.equal(total, selected.reduce((sum, index) => sum + BigInt(offset(index, 5)), 0n));
    assert.ok(view.rows.length <= view.budget);
}

test("UTC bins retain exact partial edges, real gaps, extrema and source series timestamps", () => {
    const reducer = CreateVisibleRange(input, ["sma", "diagnostic"]);
    const view = reducer.View(55, 960, 4.9);
    assert.equal(view.budget, 4);
    assert.equal(view.aggregate, true);
    assert.deepEqual(view.rows.map((row) => [row.firstIndex, row.endIndex]), [[1, 4], [4, 6]]);
    assert.deepEqual(view.rows.map((row) => [row.lastTime, ...row.series]), [[180, 4.5, 0.5], [950, 7.25, null]]);
    VerifyCounts(input, 8, view);
    assert.deepEqual(reducer.View(181, 909, 1).rows, [], "Empty time intervals must not invent candles");
    const detail = reducer.View(120, 120, 1);
    assert.equal(detail.aggregate, false);
    assert.deepEqual(detail.rows[0].series, [null, 1.5]);
    assert.equal(detail.rows[0].volume, 42);
    VerifyCounts(input, 8, detail);

    const full = reducer.View(0, 1000, 1);
    VerifyCounts(input, 8, full);
    assert.equal(full.rows[0].high, 200);
    assert.equal(full.rows[0].low, 0.1);
});

test("Count totals remain exact beyond the safe integer range and fractional errors are bounded", () => {
    const Pack = (values) => Float64Array.from(values.flatMap((volume, index) => [index, 1, 2, 0, 1, volume]));
    const overflow = CreateVisibleRange(Pack([Number.MAX_SAFE_INTEGER, 2])).View(0, 1, 1).rows[0];
    assert.equal(overflow.volumeExact, "9007199254740993");
    assert.equal(overflow.volume, 9007199254740992);
    assert.ok(overflow.volumeErrorBound >= 1);
    const outsidePlotRange = CreateVisibleRange(Pack([Number.MAX_VALUE, Number.MAX_VALUE])).View(0, 1, 1).rows[0];
    assert.equal(outsidePlotRange.volume, null);
    assert.equal(BigInt(outsidePlotRange.volumeExact), BigInt(Number.MAX_VALUE) * 2n);

    const amounts = [9007199254740992, 0.25, 0.5, 0.75, 0, 0.125];
    const fractional = CreateVisibleRange(Pack(amounts)).View(0, 5, 1).rows[0];
    const exactEighths = BigInt(amounts[0]) * 8n + 13n;
    const roundedEighths = BigInt(fractional.volume) * 8n;
    assert.equal(fractional.volumeExact, null);
    assert.ok(fractional.volumeErrorBound >= Math.abs(Number(roundedEighths - exactEighths)) / 8);
    const subnormal = CreateVisibleRange(Pack([Number.MIN_VALUE, 0, Number.MIN_VALUE])).View(0, 2, 1).rows[0];
    assert.equal(subnormal.volume, 2 * Number.MIN_VALUE);
    assert.ok(subnormal.volumeErrorBound >= Number.MIN_VALUE);
});

test("Invalid source and viewport inputs fail without inventing timestamps, values or series", () => {
    for (const args of [[0, -1, 3], [NaN, 3, 3], [0, Infinity, 4], [0, 3, 0.9]]) {
        assert.throws(() => CreateVisibleRange(input, ["a", "b"]).View(...args), RangeError);
    }
    assert.throws(() => CreateVisibleRange(input, ["a"]), RangeError);
    assert.throws(() => CreateVisibleRange(input, ["a", "a"]), TypeError);
    assert.throws(() => CreateVisibleRange(input, Array(2)), TypeError);
    for (const [index, invalid] of [[5, -1], [6, Infinity], [8, 0], [8, 60.5], [11, 10]]) {
        const source = input.slice();
        source[index] = invalid;
        assert.throws(() => CreateVisibleRange(source, ["a", "b"]), RangeError);
    }
});

test("One million rows remain immutable through overlap, resize and repeated exact 250-bar views", () => {
    const count = 1_000_000;
    const stride = 7;
    const source = new Float64Array(count * stride);
    for (let index = 0; index < count; index += 1) {
        const offset = index * stride;
        source[offset] = 946684800000 + index * 60000;
        source[offset + 1] = 100 + index % 20;
        source[offset + 2] = index === 732469 ? 1e8 : 122;
        source[offset + 3] = 98;
        source[offset + 4] = 100 + (index + 1) % 20;
        source[offset + 5] = 1000 + index % 133;
        source[offset + 6] = index < 19 ? NaN : 109 + index % 10 / 2;
    }
    const before = Digest(source);
    const reducer = CreateVisibleRange(source, ["SMA20"]);
    const lookup = (first, last, pixels) => reducer.View(source[first * stride], source[last * stride], pixels);
    const overview = lookup(0, count - 1, 1280);
    assert.equal(overview.rows.length, 1000);
    assert.equal(Math.max(...overview.rows.map((row) => row.high)), 1e8);
    VerifyCounts(source, stride, overview);

    const zoom = lookup(500000, 500249, 1280);
    const pan = lookup(500127, 500376, 1280);
    assert.equal(zoom.rows.length, 250);
    assert.deepEqual(zoom.rows.slice(127), pan.rows.slice(0, 123));
    const narrow = lookup(500127, 500376, 128);
    assert.ok(narrow.aggregate && narrow.rows.length <= 128);
    for (const view of [zoom, pan, narrow, lookup(19, count - 17, 256)]) VerifyCounts(source, stride, view);
    assert.deepEqual(lookup(500000, 500249, 1280), zoom);
    assert.deepEqual(lookup(0, count - 1, 1280), overview);
    assert.equal(Digest(source), before, "Viewport changes modified the source buffer");
});
