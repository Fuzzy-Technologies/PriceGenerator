/* Decode one offline history and prepare bounded snapshots for the shared chart adapter. */
(function (root) {
    "use strict";

    function Decode(text) {
        if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(text);
        const bytes = new Uint8Array(text.length * 3 / 4 - (text.endsWith("==") ? 2 : text.endsWith("=") ? 1 : 0));
        let write = 0;
        for (let offset = 0; offset < text.length; offset += 65536) {
            const binary = atob(text.slice(offset, offset + 65536));
            for (let index = 0; index < binary.length; index += 1) bytes[write++] = binary.charCodeAt(index);
        }
        return bytes;
    }

    function Open(meta, element) {
        const bytes = Decode(element.textContent);
        element.remove();
        // The packed file is little-endian across all Python hosts.
        if (new Uint8Array(Uint16Array.of(1).buffer)[0] !== 1) {
            const reader = new DataView(bytes.buffer);
            const floats = new Float64Array(bytes.buffer);
            for (let index = 0; index < floats.length; index += 1) floats[index] = reader.getFloat64(index * 8, true);
        }
        const data = new Float64Array(bytes.buffer);
        const seriesCount = meta.series.length;
        const extraColumns = seriesCount + (meta.fuzzy ? 6 : 0);
        const stride = 6 + extraColumns;
        const source = PriceGeneratorVisibleRange.CreateVisibleRange(data, Array.from({length: extraColumns}, (_, index) => String(index)));
        if (!source.count) throw new RangeError("The offline history is empty");
        let interval = Infinity;
        for (let offset = stride; offset < data.length; offset += stride) {
            interval = Math.min(interval, data[offset] - data[offset - stride]);
        }
        if (!Number.isFinite(interval)) interval = 3600000;
        const bounds = {interval, startValue: data[0] - interval / 2,
            endValue: data[data.length - stride] + interval / 2};
        const overview = source.View(bounds.startValue, bounds.endValue, 384).rows.map((row) => [row.lastTime, row.close]);
        const markers = new Map();
        for (const marker of meta.markers) {
            if (!markers.has(marker.candle_index)) markers.set(marker.candle_index, []);
            markers.get(marker.candle_index).push(marker);
        }
        let full = null;
        let fullBudget = null;

        function Project({startValue, endValue}, pixels) {
            const fullRange = startValue === bounds.startValue && endValue === bounds.endValue;
            if (fullRange && pixels === fullBudget) return full;
            const view = source.View(startValue, endValue, pixels);
            const candles = [];
            const points = [];
            const series = meta.series.map((item) => ({...item, values: []}));
            const stress = [];
            const pressure = [];
            for (const row of view.rows) {
                if (row.volume === null) throw new RangeError("Volume total is outside the finite chart range; zoom in to a shorter interval");
                const datetime = new Date(row.lastTime).toISOString();
                const bucket = row.aggregate ? {firstTime: new Date(row.firstTime).toISOString(), barCount: row.barCount,
                    volumeExact: row.volumeExact} : null;
                if (!row.aggregate && markers.has(row.firstIndex)) {
                    for (const item of markers.get(row.firstIndex)) points.push({...item, candle_index: candles.length});
                }
                candles.push({datetime, open: row.open, high: row.high, low: row.low, close: row.close, volume: row.volume, bucket});
                series.forEach((item, index) => item.values.push(row.series[index]));
                if (meta.fuzzy) {
                    stress.push(row.series.slice(seriesCount, seriesCount + 3));
                    pressure.push(row.series.slice(seriesCount + 3));
                }
            }
            const label = view.barCount === 0 ? "No candles in this interval" : view.aggregate ?
                `${view.rows.length.toLocaleString("en-US")} groups · ${view.barCount.toLocaleString("en-US")} source candles` :
                `${view.barCount.toLocaleString("en-US")} original candles`;
            const snapshot = {...meta, candles, series, markers: points, ...(meta.fuzzy ? {stress, pressure} : {}),
                viewport: {...bounds, overview, label, markers: markers.size > 0}};
            if (fullRange) {
                fullBudget = pixels;
                full = snapshot;
            }
            return snapshot;
        }
        return {bounds, Project};
    }

    root.PriceGeneratorMultiscale = {Open};
})(typeof globalThis !== "undefined" ? globalThis : this);
