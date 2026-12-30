/* PriceGenerator's offline adapter. User strings are text, never HTML or code. */
(function (root) {
    "use strict";

    const PRICE = "__pg_price";
    const VOLUME = "__pg_volume";
    const MARKERS = "__pg_markers";
    const STRESS = "__pg_stress";
    const FUZZY_AXIS = "fuzzy-balance";
    const FUZZY_LEGEND = "fuzzy-mode";
    const FUZZY_LABELS = {stress: "Market Stress", pressure: "Bulls/Bears"};
    const READY = "Ready. Drag to pan; use the wheel to zoom. All timestamps are UTC.";
    const GROUP_HINTS = new Map([
        ["Close limits and trends", "Highest, lowest and first-to-last close guides. They use the entire series."],
        ["Midpoint", "Mark the price halfway between each candle’s high and low."],
        ["SMA 5 / 20", "Simple averages of the last 5 and 20 closing prices."],
        ["SMA 50 / 200", "Simple averages of the last 50 and 200 closing prices. SMA 200 needs 200 candles."],
        ["HMA 5 / 20", "Hull moving averages, weighted to respond faster to price changes."],
        ["VWMA 5 / 20", "Moving averages that give higher-volume candles more weight."],
        ["Bollinger bands", "Three lines that show a moving average and how widely prices vary around it."],
        ["PSAR", "Points above or below price that follow the current trend."],
        ["Alligator (SMMA median price)", "Three shifted, smoothed averages of the high–low midpoint."],
        ["Zig-Zag", "Connect swings confirmed by later candles. Historical pivots are marked retrospectively."],
    ]);

    function SeriesName(series) {
        return "__pg_overlay_" + series.key;
    }

    function NumberText(number, precision) {
        const absolute = Math.abs(number);
        return absolute > 0 && (absolute < 10 ** -precision || absolute >= 1e21) ?
            number.toExponential(Math.min(precision, 6)) : number.toFixed(precision);
    }

    const COUNT_FORMAT = new Intl.NumberFormat("en-US");

    function VolumeText(value) {
        if (Number.isSafeInteger(value)) return COUNT_FORMAT.format(value);
        return String(Number(value.toPrecision(8)));
    }

    function ScaledText(number, scale, precision, volume = false) {
        const product = number * scale;
        if (!Number.isFinite(product)) return NumberText(number, precision) + " × " + scale.toExponential(2);
        return volume ? VolumeText(product) : NumberText(product, precision);
    }

    function ViewportAxisText(number, scale, precision, viewport, volume = false) {
        const original = number * scale;
        if (viewport && Number.isFinite(original) && Math.abs(original) >= 1e7) {
            return original.toExponential(Math.min(precision, 3));
        }
        return ScaledText(number, scale, precision, volume);
    }

    function Layout(width, height, stress) {
        const left = width < 640 ? (stress ? 72 : 62) : 82;
        const right = 28;
        const top = 80;
        const usable = Math.max(116, height - top - 100);
        if (stress) {
            const priceHeight = Math.floor(usable * 0.58);
            const stressTop = top + priceHeight + 23;
            const stressHeight = Math.max(32, Math.floor(usable * 0.2));
            const volumeTop = stressTop + stressHeight + 16;
            return {left, right, top, priceHeight, volumeTop, stressTop, stressHeight,
                volumeHeight: Math.max(25, usable + top - volumeTop), width};
        }
        const priceHeight = Math.floor(usable * 0.73);
        return {left, right, top, priceHeight, volumeTop: top + priceHeight + 25,
            volumeHeight: Math.max(25, usable - priceHeight - 25), width};
    }

    function ViewportBudget(layout, reduced = false) {
        // A group needs room for both the body and its separation from a neighbor.
        return Math.max(1, Math.min(reduced ? 128 : 512, Math.floor((layout.width - layout.left - layout.right) / 2)));
    }

    function BrandingGraphics(branding, layout) {
        const graphics = [{id: "brand-emblem", type: "image", silent: true, z: 6,
            clipPath: {type: "circle", shape: {cx: 43, cy: 38, r: 23}},
            style: {image: branding.emblem, x: 20, y: 15, width: 46, height: 46}}];
        const available = layout.width - layout.left - layout.right;
        const watermarkWidth = Math.min(210, available - 16);
        graphics.push({id: "watermark-price", type: "image", silent: true, z: 6,
            style: {image: branding.watermark || branding.wordmark, x: layout.left + 8,
                y: layout.top + layout.priceHeight - watermarkWidth * 0.18 - 8,
                width: watermarkWidth, height: watermarkWidth * 0.18, opacity: 0.9}});
        return graphics;
    }

    function ViewportGraphics(spec, theme, layout, height) {
        if (!spec.viewport) return [];
        const {overview, startValue, endValue, label} = spec.viewport;
        const available = layout.width - layout.left - layout.right;
        const closes = overview.map(([, close]) => close);
        const units = Math.max(...closes.map(Math.abs)) || 1;
        const low = Math.min(...closes) / units;
        const high = Math.max(...closes) / units;
        const points = overview.map(([time, close]) => [layout.left + (time - startValue) / (endValue - startValue) * available,
            height - 31 - (close / units - low) / (high - low || 1) * 13]);
        return [{id: "viewport-resolution", type: "text", silent: true, z: 6,
            style: {x: layout.left + 4, y: layout.top - 17, text: label, font: "12px system-ui, sans-serif", fill: theme.text}},
        {id: "viewport-overview", type: "polyline", silent: true, z: 6,
            shape: {points}, style: {stroke: theme.accent, opacity: 0.8, lineWidth: 1.2}}];
    }

    function ResponsiveOptions(spec, theme, branding, width, height) {
        const layout = Layout(width, height, spec.stress);
        const grid = (top, height) => ({left: layout.left, right: layout.right, top, height,
            backgroundColor: theme.panel, show: true, borderWidth: 0, outerBoundsMode: "none"});
        const grids = [grid(layout.top, layout.priceHeight), grid(layout.volumeTop, layout.volumeHeight)];
        if (spec.stress) grids.push(grid(layout.stressTop, layout.stressHeight));
        return {
            title: {text: spec.title, left: 80, top: 21,
                textStyle: {fontSize: 19, fontWeight: 600, color: theme.text,
                    width: Math.max(120, width - 110), overflow: "truncate"}},
            grid: grids,
            graphic: [...BrandingGraphics(branding, layout), ...ViewportGraphics(spec, theme, layout, height)],
            dataZoom: [{id: "time-slider", left: layout.left, right: layout.right}],
            series: (spec.markers.length || spec.viewport?.markers) ? [{id: MARKERS, labelLayout: MarkerLayout(layout)}] : [],
            ...(spec.pressure ? {legend: [{id: FUZZY_LEGEND, top: layout.stressTop - 22, right: layout.right}]} : {}),
        };
    }

    function MarkerLayout(layout) {
        return (parameters) => ({
            x: Math.min(Math.max(parameters.labelRect.x, layout.left + 4),
                layout.width - layout.right - parameters.labelRect.width - 4),
            y: Math.min(Math.max(parameters.labelRect.y, layout.top + 4),
                layout.top + layout.priceHeight - parameters.labelRect.height - 4),
            align: "left", verticalAlign: "top",
        });
    }

    function TooltipFormatter(spec, mode) {
        const timeIndices = new Map(spec.candles.map((candle, index) => [Date.parse(candle.datetime), index]));
        const markers = new Map();
        spec.markers.forEach((marker) => {
            if (!markers.has(marker.candle_index)) markers.set(marker.candle_index, []);
            markers.get(marker.candle_index).push(marker.text);
        });
        return function (parameters) {
            const entries = Array.isArray(parameters) ? parameters : [parameters];
            if (!entries.length) return "";
            const index = timeIndices.get(entries[0].axisValue);
            if (index === undefined) return "";
            const candle = spec.candles[index];
            const format = (number) => NumberText(Number(number), spec.price_precision);
            const price = spec.viewport ? String : format;
            const timestamp = candle.datetime.replace("T", " ").replace(/(?:\.000)?Z$/, " UTC");
            const bucket = candle.bucket;
            const volume = bucket?.volumeExact ?? (spec.viewport && !Number.isSafeInteger(candle.volume) ?
                String(candle.volume) : VolumeText(candle.volume));
            const lines = [bucket ? "To " + timestamp : timestamp, "O " + price(candle.open) + "    H " + price(candle.high),
                "L " + price(candle.low) + "    C " + price(candle.close), "Volume " + volume];
            if (bucket) lines.unshift(`${bucket.barCount} source candles · group`, "From " + bucket.firstTime.replace("T", " ").replace(/(?:\.000)?Z$/, " UTC"));
            else if (spec.viewport) lines.unshift("Original candle");
            const visible = new Set(entries.map((entry) => entry.seriesName));
            spec.series.forEach((series) => {
                if (series.group !== "Close limits and trends" && visible.has(SeriesName(series)) && series.values[index] !== null) {
                    lines.push(series.label + ": " + format(series.values[index]));
                }
            });
            if (visible.has(MARKERS)) (markers.get(index) || []).forEach((text) => lines.push("Marker: " + text));
            if (mode === "pressure") {
                const [score, efficiency, body] = spec.pressure[index];
                const signed = (value) => value === null ? "unavailable" : (value > 0 ? "+" : "") + value.toFixed(3);
                lines.push("Bulls/Bears: " + signed(score), "Close path efficiency: " + signed(efficiency),
                    "Body balance: " + signed(body));
            } else if (spec.stress) {
                const [score, volatility, activity] = spec.stress[index];
                const ratio = (value) => value === null ? "unavailable" : NumberText(value, 2) + "×";
                lines.push("Market Stress: " + (score === null ? "unavailable" : score.toFixed(3)),
                    "Relative volatility: " + ratio(volatility), "Relative activity: " + ratio(activity));
            }
            return lines.join("\n");
        };
    }

    function FuzzyAxis(mode, theme) {
        const pressure = mode === "pressure";
        return {id: FUZZY_AXIS, type: "value", gridIndex: 2, min: pressure ? -1 : 0, max: 1,
            interval: pressure ? 1 : 0.5, name: FUZZY_LABELS[mode], nameLocation: "end", nameGap: 8,
            nameTextStyle: {color: theme.text, align: "left"},
            axisLabel: {color: theme.muted, fontSize: 10, formatter: (value) => pressure ?
                ["−1 Bearish", "0 Neutral", "+1 Bullish"][value + 1] : String(value)},
            splitLine: {show: true, showMinLine: !pressure, showMaxLine: !pressure,
                lineStyle: {color: pressure ? theme.muted : theme.grid, width: pressure ? 1.5 : 1,
                    type: pressure ? "dashed" : "solid"}}};
    }

    function FuzzySeries(spec, timestamps, mode, theme) {
        const readings = spec[mode];
        return {id: STRESS, name: spec.pressure ? FUZZY_LABELS[mode] : STRESS, type: "line", xAxisIndex: 2, yAxisIndex: 2,
            progressive: 0, encode: {x: 0, y: 1}, connectNulls: false, symbol: "none", symbolSize: 5,
            data: readings.map(([score], index) => {
                const value = [timestamps[index], score];
                const isolated = readings[index - 1]?.[0] == null && readings[index + 1]?.[0] == null;
                return score !== null && isolated ? {value, symbol: "circle"} : value;
            }),
            lineStyle: {color: theme.secondary, width: 2}, itemStyle: {color: theme.secondary}};
    }

    function BuildOptions(spec, theme, branding, width, height, mode = "stress") {
        if (spec.schema_version !== 1) throw new Error("Unsupported chart schema version");
        const layout = Layout(width, height, spec.stress);
        const responsive = ResponsiveOptions(spec, theme, branding, width, height);
        const timeAxes = responsive.grid.map((_, index) => index);
        const timestamps = spec.candles.map((candle) => Date.parse(candle.datetime));
        let interval = Infinity;
        let magnitude = 0;
        let minimumMagnitude = Infinity;
        let volumeMagnitude = 0;
        let wholeVolumes = true;
        spec.candles.forEach((candle, index) => {
            if (index) interval = Math.min(interval, timestamps[index] - timestamps[index - 1]);
            magnitude = Math.max(magnitude, Math.abs(candle.low), Math.abs(candle.high));
            [candle.open, candle.close, candle.low, candle.high].forEach((value) => {
                if (value !== 0) minimumMagnitude = Math.min(minimumMagnitude, Math.abs(value));
            });
            volumeMagnitude = Math.max(volumeMagnitude, candle.volume);
            wholeVolumes = wholeVolumes && Number.isSafeInteger(candle.volume);
        });
        spec.series.forEach((overlay) => overlay.values.forEach((value) => {
            if (value !== null) {
                magnitude = Math.max(magnitude, Math.abs(value));
                if (value !== 0) minimumMagnitude = Math.min(minimumMagnitude, Math.abs(value));
            }
        }));
        if (spec.viewport) interval = spec.viewport.interval;
        if (!Number.isFinite(interval)) interval = 3600000;
        // Extreme finite domains need normalization before ECharts computes differences/ticks.
        const priceScale = magnitude > 1e100 || (magnitude > 0 && magnitude < 1e-100) ? magnitude : 1;
        if (priceScale !== 1 && minimumMagnitude / magnitude < 1e-12) {
            throw new RangeError("Interactive charts cannot preserve this mixed numeric range; rescale prices/overlays or remove extreme outlier series");
        }
        const volumeScale = volumeMagnitude > 1e100 || (volumeMagnitude > 0 && volumeMagnitude < 1e-100) ? volumeMagnitude : 1;
        const priceText = (value) => ViewportAxisText(value, priceScale, spec.price_precision, spec.viewport);
        const volumeText = (value) => ViewportAxisText(value, volumeScale, 2, spec.viewport, true);
        const firstVisible = spec.candles.length > 5000 ? spec.candles.length - 1000 : 0;
        const initialWindow = {startValue: spec.viewport?.startValue ?? timestamps[firstVisible] - interval / 2,
            endValue: spec.viewport?.endValue ?? timestamps[timestamps.length - 1] + interval / 2};
        const selected = {};
        selected[PRICE] = true;
        selected[VOLUME] = true;
        const series = [{id: PRICE, name: PRICE, type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, progressive: 0,
            encode: {x: 0, y: [1, 2, 3, 4]},
            data: spec.candles.map((candle, index) => [timestamps[index], candle.open / priceScale,
                candle.close / priceScale, candle.low / priceScale, candle.high / priceScale]),
            itemStyle: {color: theme.panel, color0: theme.down, borderColor: theme.up, borderColor0: theme.down},
            emphasis: {itemStyle: {borderWidth: 2}}, barMaxWidth: 20},
        {id: VOLUME, name: VOLUME, type: "bar", xAxisIndex: 1, yAxisIndex: 1, progressive: 0,
            itemStyle: {color: theme.up, opacity: 0.62},
            encode: {x: 0, y: 1},
            data: spec.candles.map((candle, index) => ({value: [timestamps[index], candle.volume / volumeScale],
                itemStyle: {color: candle.close >= candle.open ? theme.up : theme.down, opacity: 0.62}})),
            barMaxWidth: 20}];
        spec.series.forEach((overlay, index) => {
            const name = SeriesName(overlay);
            const midpoint = overlay.key === "midpoint-points";
            const palette = [theme.accent, theme.secondary, theme.warning, theme.up, theme.down];
            const color = overlay.color || (midpoint ? theme.text : overlay.key === "midpoint-line" ?
                theme.muted : palette[index % palette.length]);
            selected[name] = overlay.visible;
            series.push({id: name, name, type: overlay.kind === "points" ? "scatter" : "line", progressive: 0,
                xAxisIndex: 0, yAxisIndex: 0, encode: {x: 0, y: 1},
                data: overlay.values.map((value, candleIndex) => [timestamps[candleIndex], value === null ? null : value / priceScale]), connectNulls: false,
                showSymbol: false, symbolSize: Math.max(midpoint ? 6 : 3, overlay.width * 2),
                lineStyle: {color, width: overlay.width, type: overlay.dashed ? "dashed" : "solid"},
                itemStyle: {color}, emphasis: {disabled: true}, z: midpoint ? 5 : 4});
        });
        if (spec.markers.length || spec.viewport?.markers) {
            selected[MARKERS] = true;
            series.push({id: MARKERS, name: MARKERS, type: "scatter", xAxisIndex: 0, yAxisIndex: 0, progressive: 0,
                symbolSize: 5, z: 6, itemStyle: {color: theme.warning}, labelLayout: MarkerLayout(layout),
                data: spec.markers.map((marker) => {
                    const candle = spec.candles[marker.candle_index];
                    const price = marker.position === "above" ? candle.high : marker.position === "below" ?
                        candle.low : candle.high / 2 + candle.low / 2;
                    return {value: [timestamps[marker.candle_index], price / priceScale], itemStyle: {color: marker.color || theme.warning},
                        label: {show: true, formatter: () => marker.text,
                            position: marker.position === "below" ? "bottom" : marker.position === "center" ? "inside" : "top",
                            color: marker.color || theme.warning, fontSize: 11, distance: 5,
                            width: 180, overflow: "truncate"}};
                })});
        }
        if (spec.stress) series.push(FuzzySeries(spec, timestamps, mode, theme));
        // The half-bar margins already cover edge candles. ECharts adds extra
        // shape padding for bars at full-range ends but leaves line axes alone.
        const axis = (gridIndex) => ({type: "time", gridIndex, containShape: !spec.stress && !spec.viewport,
            min: spec.viewport?.startValue ?? timestamps[0] - interval / 2,
            max: spec.viewport?.endValue ?? timestamps[timestamps.length - 1] + interval / 2,
            axisLine: {lineStyle: {color: theme.grid}}, axisTick: {show: false},
            axisLabel: {show: gridIndex === 1, hideOverlap: true, color: theme.muted, lineHeight: 15, fontSize: 10,
                alignMinLabel: "left", alignMaxLabel: "right",
                formatter: (value) => {
                    const [date, time] = new Date(value).toISOString().split("T");
                    return date + "\n" + time.slice(0, interval < 1000 ? 12 : 8) + " UTC";
                }},
            axisPointer: {show: true, label: {show: !spec.stress || gridIndex === 0,
                backgroundColor: theme.panel, color: theme.text}},
            splitLine: {show: false}});
        const fuzzyAxis = spec.stress ? [FuzzyAxis(mode, theme)] : [];
        const legend = [{show: false, selected, data: series.map((item) => item.name)}];
        if (spec.pressure) legend.push({...responsive.legend[0], show: true, selectedMode: false,
            itemWidth: 16, itemHeight: 8, textStyle: {color: theme.text, fontSize: 10}, data: [FUZZY_LABELS[mode]]});
        return {
            animation: false, useUTC: true, backgroundColor: theme.background,
            textStyle: {fontFamily: "system-ui, sans-serif", color: theme.text},
            title: responsive.title,
            legend,
            // The toolbox owns the native brush controller. Its controls are HTML buttons.
            toolbox: {show: spec.show_controls, left: -1000, top: 0, showTitle: false,
                feature: {dataZoom: {yAxisIndex: false, xAxisIndex: timeAxes}}},
            grid: responsive.grid,
            xAxis: timeAxes.map(axis),
            yAxis: [{type: "value", gridIndex: 0, scale: true,
                axisLabel: {color: theme.muted, formatter: priceText},
                splitLine: {lineStyle: {color: theme.grid}}, axisPointer: {label: {
                    formatter: (parameters) => priceText(parameters.value)}}},
            {type: "value", gridIndex: 1, min: 0, minInterval: wholeVolumes ? 1 : 0, splitNumber: 2,
                axisLabel: {color: theme.muted, formatter: volumeText}, splitLine: {lineStyle: {color: theme.grid}},
                axisPointer: {label: {formatter: (parameters) => volumeText(parameters.value)}},
                name: "Volume", nameLocation: "middle", nameGap: 48,
                nameTextStyle: {color: theme.muted}}, ...fuzzyAxis],
            axisPointer: {link: [{xAxisIndex: timeAxes}], lineStyle: {color: theme.accent, type: "dashed"}},
            tooltip: {trigger: "axis", renderMode: "richText", confine: true,
                backgroundColor: theme.panel, borderColor: theme.grid, textStyle: {color: theme.text},
                axisPointer: {type: "cross", lineStyle: {color: theme.accent}},
                formatter: TooltipFormatter(spec, mode)},
            dataZoom: [{id: "time-inside", type: "inside", xAxisIndex: timeAxes, filterMode: "filter",
                ...initialWindow,
                zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false,
                minValueSpan: (spec.viewport || spec.candles.length > 1) ? interval : 0},
            {id: "time-slider", type: "slider", xAxisIndex: timeAxes, filterMode: "filter",
                ...initialWindow,
                show: spec.show_controls, bottom: 7, height: 21, left: layout.left, right: layout.right,
                borderColor: theme.grid, backgroundColor: theme.panel, fillerColor: theme.accent + "25",
                handleStyle: {color: theme.accent}, ...(spec.viewport ? {showDataShadow: false} : {}),
                showDetail: false, textStyle: {color: theme.muted}}],
            graphic: responsive.graphic, series,
        };
    }

    function CreateController(chart, spec, theme, branding, container, environment, viewport, status) {
        let disposed = false;
        let boxZoom = false;
        let observer = null;
        const listeners = [];
        const groups = new Map();
        const seriesLabels = new Map([[PRICE, "Candles"], [VOLUME, "Volume"]]);
        if (spec.markers.length || spec.viewport?.markers) seriesLabels.set(MARKERS, "Markers");
        spec.series.forEach((series) => {
            seriesLabels.set(SeriesName(series), series.label);
            if (series.group !== null) {
                if (!groups.has(series.group)) groups.set(series.group, []);
                groups.get(series.group).push(SeriesName(series));
            }
        });
        function Selected() {
            return {...chart.getModel().getComponent("legend", 0).option.selected};
        }
        const zoomHistory = [];
        let fuzzyMode = "stress";
        let inspectedTime;
        let timestamps = spec.pressure ? spec.candles.map((candle) => Date.parse(candle.datetime)) : [];
        if (spec.pressure) chart.on("updateaxispointer", ({dataIndex}) => {
            if (Number.isInteger(dataIndex)) inspectedTime = timestamps[dataIndex];
        });
        function ZoomRange() {
            // Reading the live range avoids cloning all candle and overlay data on a drag.
            const {startValue, endValue} = chart.getModel().getComponent("dataZoom", 0).option;
            return {startValue, endValue};
        }
        let zoom = ZoomRange();
        let viewRequest = null;
        let reduced = false;
        function ViewSignature(pixels) {
            return `${zoom.startValue}:${zoom.endValue}:${pixels}:${reduced}`;
        }
        let displayed = viewport ? ViewSignature(ViewportBudget(Layout(chart.getWidth(), chart.getHeight(), spec.stress))) : null;
        function UpdateViewLabel() {
            if (!spec.viewport) return;
            const fuzzy = spec.stress ? ", " + FUZZY_LABELS[fuzzyMode] : "";
            container.setAttribute("aria-label", "Candlestick price" + fuzzy + " and volume chart. " + spec.viewport.label);
        }
        UpdateViewLabel();
        function SyncView() {
            if (!viewport || disposed) return;
            if (viewRequest !== null) environment.cancelAnimationFrame(viewRequest);
            viewRequest = null;
            const width = chart.getWidth();
            const height = chart.getHeight();
            const layout = Layout(width, height, spec.stress);
            const pixels = ViewportBudget(layout, reduced);
            const signature = ViewSignature(pixels);
            if (displayed === signature) return;
            const snapshot = viewport.Project(zoom, pixels);
            const next = reduced ? {...snapshot, viewport: {...snapshot.viewport, label: "Reduced view · " + snapshot.viewport.label}} : snapshot;
            const options = BuildOptions(next, theme, branding, width, height, fuzzyMode);
            chart.setOption({yAxis: options.yAxis, tooltip: {formatter: options.tooltip.formatter},
                graphic: [options.graphic.find(({id}) => id === "viewport-resolution")],
                series: options.series.map(({id, data}) => ({id, data}))});
            const previousNotice = spec.viewport.notice;
            spec = next;
            if (spec.pressure) timestamps = spec.candles.map((candle) => Date.parse(candle.datetime));
            displayed = signature;
            UpdateViewLabel();
            if (next.viewport.notice) status.textContent = next.viewport.notice;
            else if (previousNotice && status.textContent?.includes(previousNotice)) status.textContent = READY;
        }
        function ScheduleView() {
            if (!viewport || viewRequest !== null) return;
            viewRequest = environment.requestAnimationFrame(() => {
                try {
                    SyncView();
                } catch (error) {
                    status.textContent = "Chart action failed: " + error.message;
                }
            });
        }
        chart.on("datazoom", () => {
            const next = ZoomRange();
            if (next.startValue === zoom.startValue && next.endValue === zoom.endValue) return;
            if (zoomHistory.length === 32) zoomHistory.shift();
            zoomHistory.push(zoom);
            zoom = next;
            ScheduleView();
        });
        function PreviousZoom() {
            const previous = zoomHistory.pop();
            if (!previous) return false;
            chart.dispatchAction({type: "dataZoom", ...previous}, {silent: true});
            zoom = ZoomRange();
            ScheduleView();
            return true;
        }
        function Reset() {
            SetFuzzyMode("stress");
            chart.dispatchAction({type: "restore"});
            zoom = ZoomRange();
            zoomHistory.length = 0;
            inspectedTime = undefined;
            boxZoom = false;
            chart.dispatchAction({type: "takeGlobalCursor", key: "dataZoomSelect", dataZoomSelectActive: false});
            displayed = null;
            ScheduleView();
        }
        function SetBoxZoom(active) {
            boxZoom = Boolean(active);
            chart.dispatchAction({type: "takeGlobalCursor", key: "dataZoomSelect", dataZoomSelectActive: boxZoom});
        }
        function FullRange() {
            chart.dispatchAction({type: "dataZoom", start: 0, end: 100});
        }
        function ToggleReduced() {
            reduced = !reduced;
            SyncView();
            return reduced;
        }
        function ToggleGroup(group) {
            const members = groups.get(group);
            if (!members) throw new Error("Unknown overlay group");
            const selected = Selected();
            const hide = members.every((name) => selected[name] !== false);
            members.forEach((name) => chart.dispatchAction({type: hide ? "legendUnSelect" : "legendSelect", name}));
        }
        function SetFuzzyMode(mode) {
            if (!spec.pressure || mode === fuzzyMode) return;
            fuzzyMode = mode;
            const label = FUZZY_LABELS[mode];
            chart.setOption({
                yAxis: [FuzzyAxis(mode, theme)],
                series: [FuzzySeries(spec, timestamps, mode, theme)],
                tooltip: {formatter: TooltipFormatter(spec, mode)},
                legend: [{data: [...seriesLabels.keys(), label]}, {id: FUZZY_LEGEND, data: [label]}],
            });
            if (viewport) UpdateViewLabel();
            else container.setAttribute?.("aria-label", "Candlestick price, " + label + " and volume chart");
            const {startValue, endValue} = ZoomRange();
            const time = inspectedTime;
            if (time >= startValue && time <= endValue) {
                const x = chart.convertToPixel({xAxisIndex: 0}, time);
                const priceGrid = chart.getModel().getComponent("grid", 0).coordinateSystem.getRect();
                chart.dispatchAction({type: "updateAxisPointer", x, y: priceGrid.y + priceGrid.height / 2});
            }
        }
        function SetTheme(nextTheme) {
            const selected = Selected();
            SetBoxZoom(false);
            theme = nextTheme;
            branding = {...branding, watermark: TintWatermark(branding.wordmark, theme, environment)};
            chart.setOption(BuildOptions(spec, theme, branding, chart.getWidth(), chart.getHeight(), fuzzyMode), {notMerge: true});
            chart.dispatchAction({type: "dataZoom", ...zoom}, {silent: true});
            zoom = ZoomRange();
            const initial = Selected();
            Object.entries(selected).forEach(([name, visible]) => {
                if (initial[name] !== visible) {
                    chart.dispatchAction({type: visible ? "legendSelect" : "legendUnSelect", name}, {silent: true});
                }
            });
        }
        function ExportPNG() {
            SyncView();
            return chart.getDataURL({type: "png", pixelRatio: 2, backgroundColor: theme.background,
                excludeComponents: ["toolbox", "dataZoom", "legend", "tooltip", "axisPointer"]});
        }
        function Resize() {
            if (disposed) return;
            chart.resize();
            const width = chart.getWidth();
            const height = chart.getHeight();
            // Preserve zoom and selected legends while replacing only layout-dependent components.
            chart.setOption(ResponsiveOptions(spec, theme, branding, width, height), {replaceMerge: ["graphic"]});
            ScheduleView();
        }
        function Listen(element, type, handler) {
            element.addEventListener(type, handler);
            listeners.push(() => element.removeEventListener(type, handler));
        }
        function Dispose() {
            if (disposed) return;
            disposed = true;
            if (viewRequest !== null) environment.cancelAnimationFrame(viewRequest);
            if (observer) observer.disconnect();
            listeners.forEach((remove) => remove());
            chart.dispose();
        }
        chart.on("globalcursortaken", (event) => {
            boxZoom = event.key === "dataZoomSelect" && Boolean(event.dataZoomSelectActive);
        });
        if (environment.ResizeObserver) {
            observer = new environment.ResizeObserver(Resize);
            observer.observe(container);
        } else {
            Listen(environment, "resize", Resize);
        }
        Listen(environment, "pagehide", Dispose);
        if (viewport) Listen(container, "keydown", (event) => {
            const key = event.key;
            if (!["ArrowLeft", "ArrowRight", "+", "=", "-", "Home"].includes(key)) return;
            event.preventDefault();
            if (key === "Home") {
                FullRange();
                return;
            }
            const {startValue: floor, endValue: ceiling, interval} = viewport.bounds;
            const span = zoom.endValue - zoom.startValue;
            const center = zoom.startValue + span / 2;
            const shift = key === "ArrowLeft" ? -span / 4 : key === "ArrowRight" ? span / 4 : 0;
            const factor = key === "-" ? 2 : key === "+" || key === "=" ? 0.5 : 1;
            const target = Math.min(ceiling - floor, Math.max(interval, span * factor));
            const startValue = Math.min(ceiling - target, Math.max(floor, center + shift - target / 2));
            chart.dispatchAction({type: "dataZoom", startValue, endValue: startValue + target});
        });
        return {Reset, SetBoxZoom, FullRange, PreviousZoom, ToggleGroup, ToggleReduced, SetFuzzyMode, SetTheme, ExportPNG, Resize,
            Dispose, Listen, groups, seriesLabels, Selected, chart, get fuzzyMode() {return fuzzyMode;}, get boxZoom() {return boxZoom;},
            get viewportNotice() {return spec.viewport?.notice || "";}};
    }

    function LoadBranding(branding, environment) {
        const entries = Object.entries(branding).map(([key, source]) => new Promise((resolve, reject) => {
            const image = new environment.Image();
            image.onload = () => resolve([key, image]);
            image.onerror = () => reject(new Error("A required branding image could not be decoded"));
            image.src = source;
        }));
        return Promise.all(entries).then((loaded) => Object.fromEntries(loaded));
    }

    function TintWatermark(image, theme, environment) {
        const canvas = environment.document.createElement("canvas");
        canvas.width = image.naturalWidth || image.width;
        canvas.height = image.naturalHeight || image.height;
        const context = canvas.getContext("2d");
        context.drawImage(image, 0, 0);
        context.globalCompositeOperation = "source-in";
        context.fillStyle = theme.text;
        context.fillRect(0, 0, canvas.width, canvas.height);
        return canvas;
    }

    function AttachControls(controller, controls, status, environment, themes, initialTheme) {
        const buttons = controls.querySelectorAll("button[data-action]");
        const box = controls.querySelector('[data-action="box"]');
        let themeName = initialTheme;
        const actions = {
            pan: () => controller.SetBoxZoom(false),
            box: () => controller.SetBoxZoom(!controller.boxZoom),
            previous: () => controller.PreviousZoom() ? "Previous zoom restored." : "No previous zoom yet.",
            reset: () => controller.Reset(),
            full: () => controller.FullRange(),
            reduce: (button) => {
                const reduced = controller.ToggleReduced();
                button.setAttribute("aria-pressed", String(reduced));
                return reduced ? "Reduced view active. Up to 128 groups." : "Standard multiscale view active.";
            },
            stress: () => {controller.SetFuzzyMode("stress"); return "Market Stress shown.";},
            pressure: () => {controller.SetFuzzyMode("pressure"); return "Bulls/Bears shown.";},
            theme: (button) => {
                const next = themeName === "dark" ? "light" : "dark";
                controller.SetTheme(themes[next]);
                themeName = next;
                environment.document.documentElement.dataset.theme = next;
                button.textContent = next === "dark" ? "Light theme" : "Dark theme";
                return next === "dark" ? "Dark theme on." : "Light theme on.";
            },
            export: () => {
                const link = environment.document.createElement("a");
                link.download = "pricegenerator-chart.png";
                link.href = controller.ExportPNG();
                link.click();
                return "PNG exported.";
            },
        };
        buttons.forEach((button) => controller.Listen(button, "click", () => {
            try {
                const message = actions[button.dataset.action](button);
                const feedback = message || (controller.boxZoom ?
                    "Drag a rectangle to zoom the time range." : "Drag to pan; use the wheel to zoom.");
                status.textContent = controller.viewportNotice ? feedback + " " + controller.viewportNotice : feedback;
                box.setAttribute("aria-pressed", String(controller.boxZoom));
                UpdateModeButtons();
            } catch (error) {
                status.textContent = "Chart action failed: " + error.message;
            }
        }));
        const groupButtons = new Map();
        const seriesButtons = new Map();
        function ToggleButton(container, label, hint, action) {
            const button = environment.document.createElement("button");
            button.type = "button";
            button.textContent = label;
            button.title = hint;
            controller.Listen(button, "click", () => {action(); UpdateButtons();});
            container.appendChild(button);
            return button;
        }
        const groups = controls.querySelector("[data-groups]");
        const series = controls.querySelector("[data-series]");
        controller.groups.forEach((members, name) => {
            groupButtons.set(name, ToggleButton(groups, name,
                GROUP_HINTS.get(name) || "Toggle this group of chart overlays.", () => controller.ToggleGroup(name)));
        });
        controller.seriesLabels.forEach((label, name) => {
            seriesButtons.set(name, ToggleButton(series, label, "Show or hide " + label + ".",
                () => controller.chart.dispatchAction({type: "legendToggleSelect", name})));
        });
        function UpdateModeButtons() {
            buttons.forEach((button) => {
                if (Object.hasOwn(FUZZY_LABELS, button.dataset.action)) {
                    button.setAttribute("aria-pressed", String(button.dataset.action === controller.fuzzyMode));
                }
            });
        }
        function UpdateButtons() {
            const selected = controller.Selected();
            controller.groups.forEach((members, name) => {
                const visible = members.filter((member) => selected[member] !== false).length;
                groupButtons.get(name).setAttribute("aria-pressed",
                    visible === members.length ? "true" : visible === 0 ? "false" : "mixed");
            });
            seriesButtons.forEach((button, name) => button.setAttribute("aria-pressed", String(selected[name] !== false)));
        }
        controller.chart.on("legendselectchanged", UpdateButtons);
        controller.chart.on("restore", UpdateButtons);
        controller.chart.on("globalcursortaken", () => box.setAttribute("aria-pressed", String(controller.boxZoom)));
        UpdateButtons();
    }

    async function Mount(container, spec, theme, branding, controls, status, runtime, environment, themes, viewport) {
        const images = await LoadBranding(branding, environment);
        images.watermark = TintWatermark(images.wordmark, theme, environment);
        const chart = runtime.init(container, null, {renderer: "canvas"});
        let controller;
        try {
            if (viewport) {
                const width = chart.getWidth();
                const layout = Layout(width, chart.getHeight(), spec.fuzzy);
                spec = viewport.Project(viewport.bounds, ViewportBudget(layout));
            }
            chart.setOption(BuildOptions(spec, theme, images, chart.getWidth(), chart.getHeight()));
            controller = CreateController(chart, spec, theme, images, container, environment, viewport, status);
            if (spec.show_controls) AttachControls(controller, controls, status, environment, themes, spec.theme);
            status.textContent = controller.viewportNotice || READY;
            return controller;
        } catch (error) {
            if (controller) controller.Dispose();
            else chart.dispose();
            throw error;
        }
    }

    const api = {BuildOptions, CreateController, LoadBranding, TintWatermark, AttachControls, Mount};
    if (typeof module !== "undefined" && module.exports) module.exports = api;
    else root.PriceGeneratorView = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
