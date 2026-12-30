/* Continuous price projection and visible-window evidence for the offline chart. */
(function (root) {
    "use strict";

    const TAIL = 0.25;

    function FirstVisible(timestamps, time) {
        let first = 0;
        let last = timestamps.length;
        while (first < last) {
            const middle = Math.floor((first + last) / 2);
            if (timestamps[middle] < time) first = middle + 1;
            else last = middle;
        }
        return first;
    }

    function LogDistance(high, low) {
        const distance = high - low;
        return Number.isFinite(distance) ? Math.log(distance) : Math.log(high / 2 - low / 2) + Math.LN2;
    }

    function PriceBand(candles, timestamps, {startValue, endValue}) {
        const first = FirstVisible(timestamps, startValue);
        const lows = [];
        const highs = [];
        for (let index = first; index < timestamps.length && timestamps[index] <= endValue; index += 1) {
            lows.push(candles[index].low);
            highs.push(candles[index].high);
        }
        if (!lows.length) return null;
        lows.sort((left, right) => left - right);
        highs.sort((left, right) => left - right);
        const count = lows.length;
        let lower = lows[Math.floor((count - 1) * 0.1)];
        let upper = highs[Math.ceil((count - 1) * 0.9)];
        if (lower === upper) {
            // A flat centre still needs a nonzero reference width in source units.
            const padding = Math.max(Math.abs(lower) * 1e-6, Number.MIN_VALUE);
            lower = Math.max(-Number.MAX_VALUE, lower - padding);
            upper = Math.min(Number.MAX_VALUE, upper + padding);
        }
        const minimum = lows[0];
        const maximum = highs[count - 1];
        const logWidth = LogDistance(upper, lower);
        const logRatio = LogDistance(maximum, minimum) - logWidth;
        return {lower, upper, minimum, maximum, logWidth, logRatio, first, count};
    }

    function SustainedExcursion(candles, band) {
        let above = 0;
        let below = 0;
        const threshold = band.logWidth + Math.LN2;
        for (let index = band.first; index < band.first + band.count; index += 1) {
            // Use whole bodies to identify a level shift. A cluster of long wicks remains a tail.
            const {open, close} = candles[index];
            const base = Math.min(open, close);
            const top = Math.max(open, close);
            above = base > band.upper && LogDistance(base, band.upper) > threshold ? above + 1 : 0;
            below = top < band.lower && LogDistance(band.lower, top) > threshold ? below + 1 : 0;
            if (above >= 3 || below >= 3) return true;
        }
        return false;
    }

    function ChoosePriceBand(candles, timestamps, window, preference, wasCompressed) {
        if (preference === "linear") return null;
        const band = PriceBand(candles, timestamps, window);
        if (preference === "compressed") {
            return band || PriceBand(candles, timestamps, {startValue: timestamps[0], endValue: timestamps.at(-1)});
        }
        const threshold = Math.log(wasCompressed ? 4 : 8);
        return band && band.count >= 20 && band.logRatio >= threshold && !SustainedExcursion(candles, band) ? band : null;
    }

    function CompressedProjection({lower, upper, minimum, maximum, logWidth}) {
        const width = upper - lower;
        const tailWidth = width * TAIL;
        const logTail = logWidth + Math.log(TAIL);

        function TailPosition(high, low) {
            const ratio = (high - low) / tailWidth;
            if (tailWidth > 0 && Number.isFinite(tailWidth) && Number.isFinite(ratio)) return TAIL * Math.log1p(ratio);
            const logRatio = LogDistance(high, low) - logTail;
            return TAIL * (logRatio > 40 ? logRatio : Math.log1p(Math.exp(logRatio)));
        }

        function TailPrice(position, edge, sign) {
            const exponent = position / TAIL;
            const direct = Math.expm1(exponent) * tailWidth;
            if (tailWidth > 0 && Number.isFinite(direct)) return edge + sign * direct;
            const logDistance = logTail + (exponent > 40 ? exponent : Math.log(Math.expm1(exponent)));
            const halfDistance = Math.exp(logDistance - Math.LN2);
            return (edge / 2 + sign * halfDistance) * 2;
        }

        function project(value) {
            if (value < lower) return -TailPosition(lower, value);
            if (value > upper) return 1 + TailPosition(value, upper);
            return Number.isFinite(width) ? (value - lower) / width : (value / 2 - lower / 2) / (upper / 2 - lower / 2);
        }

        const endpoints = [minimum, maximum].filter(Number.isFinite).map((value) => [project(value), value]);
        return {lower, upper, minimum, maximum, project, unproject(value) {
            // Near an observed extreme the inverse can lose a near-zero price to cancellation.
            // Recover its exact input after a pixel round-trip within floating-point precision.
            for (const [position, original] of endpoints) {
                if (Math.abs(value - position) <= 16 * Number.EPSILON * Math.max(1, Math.abs(position))) return original;
            }
            if (value < 0) return TailPrice(-value, lower, -1);
            if (value > 1) return TailPrice(value - 1, upper, 1);
            return lower * (1 - value) + upper * value;
        }};
    }

    const api = {FirstVisible, ChoosePriceBand, CompressedProjection};
    if (typeof module !== "undefined" && module.exports) module.exports = api;
    else root.PriceGeneratorPriceScale = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
