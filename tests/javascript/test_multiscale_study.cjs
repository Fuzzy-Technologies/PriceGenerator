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
