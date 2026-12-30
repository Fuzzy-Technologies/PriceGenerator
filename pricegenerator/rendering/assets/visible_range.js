/* Reduce a validated local window without modifying its source observations. */
(function (root) {
    "use strict";

    const OHLCV_WIDTH = 6;
    const MAX_BUCKETS = 1000;

    /**
     * Read interleaved rows [UTC epoch ms, open, high, low, close, volume, ...series].
     * Supply NaN for null source overlays. Readings are held at each bucket's last source timestamp.
     * The caller owns the source buffer and must keep it unchanged for the lifetime of the reducer.
     * View selects both UTC endpoints inclusively. Returned ordinal intervals are half-open.
     * The smaller of 1000 and the pixel width rounded down is the row budget. When the input
     * exceeds that budget, equal-duration bins partition the viewport. Empty bins are omitted.
     * Safe count sums are exact. Unsafe integer sums carry the exact decimal string alongside an
     * approximate plot value, or null if no finite plot value exists. Fractional sums carry an
     * absolute Float64 error bound over the supplied binary values, excluding input quantization.
     */
    function CreateVisibleRange(source, seriesKeys = []) {
        if (!(source instanceof Float64Array) || !Array.isArray(seriesKeys)) {
            throw new TypeError("Expected interleaved Float64 observations and unique source series keys");
        }
        const keys = Object.freeze([...seriesKeys]);
        if (keys.some((key) => typeof key !== "string" || !key) || new Set(keys).size !== keys.length) {
            throw new TypeError("Expected unique nonempty source series keys");
        }
        const stride = OHLCV_WIDTH + keys.length;
        const count = source.length / stride;
        if (!Number.isSafeInteger(count)) throw new RangeError("Source observations have incomplete rows");

        let previousTime = -Infinity;
        for (let offset = 0; offset < source.length; offset += stride) {
            const time = source[offset];
            const open = source[offset + 1];
            const high = source[offset + 2];
            const low = source[offset + 3];
            const close = source[offset + 4];
            const volume = source[offset + 5];
            if (!Number.isSafeInteger(time) || time <= previousTime ||
                !Number.isFinite(open) || !Number.isFinite(high) || !Number.isFinite(low) ||
                !Number.isFinite(close) || !Number.isFinite(volume) ||
                high < Math.max(open, close) || low > Math.min(open, close) || volume < 0) {
                throw new RangeError("Invalid source observation at index " + offset / stride);
            }
            for (let column = OHLCV_WIDTH; column < stride; column += 1) {
                const value = source[offset + column];
                if (!Number.isFinite(value) && !Number.isNaN(value)) {
                    throw new RangeError("Invalid source series value at index " + offset / stride);
                }
            }
            previousTime = time;
        }

        function Bound(time, afterEqual) {
            let first = 0;
            let end = count;
            while (first < end) {
                const middle = Math.floor((first + end) / 2);
                const candidate = source[middle * stride];
                if (candidate < time || (afterEqual && candidate === time)) first = middle + 1;
                else end = middle;
            }
            return first;
        }

        function PairwiseVolume(first, end) {
            if (end - first === 1) return source[first * stride + 5];
            const middle = Math.floor((first + end) / 2);
            return PairwiseVolume(first, middle) + PairwiseVolume(middle, end);
        }

        function Bucket(first, end) {
            const head = first * stride;
            const tail = (end - 1) * stride;
            const barCount = end - first;
            let high = source[head + 2];
            let low = source[head + 3];
            let volume = source[head + 5];
            let wholeVolume = Number.isInteger(volume);
            let exact = wholeVolume && barCount > 1 && !Number.isSafeInteger(volume) ? BigInt(volume) : null;
            for (let offset = head + stride; offset <= tail; offset += stride) {
                high = Math.max(high, source[offset + 2]);
                low = Math.min(low, source[offset + 3]);
                if (!wholeVolume) continue;
                const amount = source[offset + 5];
                if (!Number.isInteger(amount)) {
                    wholeVolume = false;
                    exact = null;
                } else if (exact !== null || !Number.isSafeInteger(volume + amount)) {
                    exact = (exact ?? BigInt(volume)) + BigInt(amount);
                } else {
                    volume += amount;
                }
            }
            let volumeErrorBound = 0;
            if (exact !== null) {
                volume = Number(exact);
                if (Number.isFinite(volume)) {
                    const difference = exact - BigInt(volume);
                    const magnitude = difference < 0n ? -difference : difference;
                    volumeErrorBound = Number(magnitude) * (1 + Number.EPSILON);
                } else {
                    volume = null;
                    volumeErrorBound = null;
                }
            } else if (!wholeVolume) {
                volume = PairwiseVolume(first, end);
                if (!Number.isFinite(volume)) throw new RangeError("Fractional volume total exceeds the finite chart range");
                if (barCount > 1) {
                    const roundoff = Math.ceil(Math.log2(barCount)) * Number.EPSILON / 2;
                    // Pairwise summation's relative bound, expressed against the computed sum.
                    volumeErrorBound = Math.max(Number.MIN_VALUE, volume * (2 * roundoff / (1 - 2 * roundoff)));
                }
            }
            // Every series takes its reading at the original final bar, including warm-up or other gaps.
            const series = keys.map((_, index) => {
                const value = source[tail + OHLCV_WIDTH + index];
                return Number.isNaN(value) ? null : value;
            });
            return {firstIndex: first, endIndex: end, firstTime: source[head], lastTime: source[tail], barCount,
                aggregate: barCount > 1, open: source[head + 1], high, low, close: source[tail + 4], volume,
                volumeExact: exact === null ? null : String(exact), volumeErrorBound, series};
        }

        function View(start, end, pixels) {
            if (!Number.isFinite(start) || !Number.isFinite(end) || start > end || !Number.isFinite(end - start) ||
                !Number.isFinite(pixels) || pixels < 1) {
                throw new RangeError("Expected ordered UTC millisecond endpoints and at least one plot pixel");
            }
            const budget = Math.min(MAX_BUCKETS, Math.floor(pixels));
            const first = Bound(start, false);
            const stop = Bound(end, true);
            const rows = [];
            if (stop - first <= budget) {
                for (let index = first; index < stop; index += 1) rows.push(Bucket(index, index + 1));
            } else {
                // Start each bin at its UTC boundary and keep the final viewport endpoint inclusive.
                const span = end - start;
                let begin = first;
                for (let pixel = 1; pixel < budget; pixel += 1) {
                    const limit = Math.min(stop, Bound(start + span * (pixel / budget), false));
                    if (begin < limit) rows.push(Bucket(begin, limit));
                    begin = limit;
                }
                if (begin < stop) rows.push(Bucket(begin, stop));
            }
            return {start, end, firstIndex: first, endIndex: stop, barCount: stop - first, budget,
                aggregate: rows.some((row) => row.aggregate), rows};
        }

        return Object.freeze({seriesKeys: keys, count, View});
    }

    const api = {CreateVisibleRange};
    if (typeof module !== "undefined" && module.exports) module.exports = api;
    else root.PriceGeneratorVisibleRange = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
