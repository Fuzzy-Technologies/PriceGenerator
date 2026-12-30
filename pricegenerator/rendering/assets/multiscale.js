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

    function VolumeReference(data, stride) {
        // Sort a scratch column once. Projections may contain grouped totals, a tail or no candles.
        const positive = new Float64Array(data.length / stride);
        let count = 0;
        for (let offset = 5; offset < data.length; offset += stride) {
            if (data[offset] > 0) positive[count++] = data[offset];
        }
        if (!count) return 1;
        positive.subarray(0, count).sort();
        const middle = Math.floor(count / 2);
        const median = count % 2 ? positive[middle] :
            positive[middle - 1] + (positive[middle] - positive[middle - 1]) / 2;
        return Math.max(median / 100, Number.MIN_VALUE);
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
        function TimeIndex(time, includeEqual) {
            let first = 0;
            let end = source.count;
            while (first < end) {
                const index = Math.floor((first + end) / 2);
                const candidate = data[index * stride];
                if (candidate < time || (includeEqual && candidate === time)) first = index + 1;
                else end = index;
            }
            return first;
        }

        function CloseOverview() {
            // The context line reads the last close in each time bin. It needs no volume total.
            const count = Math.min(384, source.count);
            const span = bounds.endValue - bounds.startValue;
            const points = [];
            let previous = 0;
            for (let bin = 1; bin <= count; bin += 1) {
                const end = count === source.count ? bin : bin === count ? source.count :
                    TimeIndex(bounds.startValue + span * (bin / count), false);
                if (end > previous) {
                    const tail = (end - 1) * stride;
                    points.push([data[tail], data[tail + 4]]);
                }
                previous = end;
            }
            return points;
        }

        function BoundedView(start, end, pixels) {
            let view;
            try {
                view = source.View(start, end, pixels);
            } catch (error) {
                if (!(error instanceof RangeError) || error.message !== "Fractional volume total exceeds the finite chart range") {
                    throw error;
                }
            }
            if (view && view.rows.every((row) => row.volume !== null)) return {view, omitted: 0};

            const first = view?.firstIndex ?? TimeIndex(start, false);
            const stop = view?.endIndex ?? TimeIndex(end, true);
            const tail = Math.max(first, stop - Math.min(1000, Math.floor(pixels)));
            // A complete exact window never sums volumes. Retain the original buffer for later zoom.
            return {view: source.View(data[tail * stride], data[(stop - 1) * stride], pixels), omitted: tail - first};
        }

        const overview = CloseOverview();
        const volumeReference = VolumeReference(data, stride);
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
            const {view, omitted} = BoundedView(startValue, endValue, pixels);
            const candles = [];
            const points = [];
            const series = meta.series.map((item) => ({...item, values: []}));
            const stress = [];
            const pressure = [];
            for (const row of view.rows) {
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
            const available = view.barCount.toLocaleString("en-US");
            const requested = (view.barCount + omitted).toLocaleString("en-US");
            const notice = omitted ? `Volume totals exceed the finite chart range. Showing the last ${available} of ${requested} original candles. Zoom to inspect earlier candles.` : "";
            const label = omitted ? `Volume overflow · last ${available} of ${requested} original candles` :
                view.barCount === 0 ? "No candles in this interval" : view.aggregate ?
                `${view.rows.length.toLocaleString("en-US")} groups · ${view.barCount.toLocaleString("en-US")} source candles` :
                `${available} original candles`;
            const snapshot = {...meta, candles, series, markers: points, ...(meta.fuzzy ? {stress, pressure} : {}),
                viewport: {...bounds, overview, volumeReference, label, notice, markers: markers.size > 0}};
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
