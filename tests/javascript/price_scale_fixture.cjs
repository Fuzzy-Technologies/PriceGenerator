/* Shared source fixtures for model and raster regressions. */
"use strict";

function PriceScaleFixture(kind = "upper") {
    const count = 160;
    const candles = Array.from({length: count}, (_, index) => {
        const middle = (kind === "signed" ? -2 : 100) + index % 9 * 0.1;
        return {datetime: new Date(Date.UTC(2026, 0, 1) + index * 60000).toISOString(),
            open: middle - 0.25, close: middle + (index % 2 ? 0.25 : -0.5), high: middle + 0.8,
            low: middle - 1, volume: 2000 + index};
    });
    const spike = candles[158];
    if (kind === "upper") spike.high = 1e8;
    if (kind === "lower") spike.low = 1e-100;
    if (kind === "body") spike.close = spike.high = 1e8;
    if (kind === "signed") {
        candles[30] = {...candles[30], open: 0, close: 0, high: 1};
        spike.low = -1e8;
    }
    if (kind === "shift" || kind === "trend") {
        candles.forEach((candle, index) => {
            const move = kind === "trend" ? index * 125 : index >= 148 ? 5000 : 0;
            for (const key of ["open", "high", "low", "close"]) candle[key] += move;
        });
    }
    spike.volume = 3982858;
    return {schema_version: 1, candles, title: "Adaptive price scale acceptance", series: [{key: "mean", label: "Overlay",
        values: candles.map(({open}) => open), group: "Trend", visible: false, kind: "line", width: 1, dashed: false}],
        markers: [{candle_index: 158, text: "Extreme", position: "above", color: null}], summary: [], theme: "dark",
        width: 1280, height: 760, price_precision: 2, show_controls: false,
        stress: candles.map(() => [0.5, 1, 1]), pressure: candles.map(() => [0.25, 1, 1])};
}

module.exports = {PriceScaleFixture};
