/* Measure the offline browser path using a fresh Chromium profile for each load. */
"use strict";
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {createRequire} = require("node:module");
const {constants, copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync} = require("node:fs");
const os = require("node:os");
const {dirname, join, resolve} = require("node:path");
const {pathToFileURL} = require("node:url");
const {parseArgs} = require("node:util");

const BUDGET = {htmlBytes: 90 * 1024 ** 2, createMs: 90000, usableMs: 6000, liveMemoryBytes: 350 * 1024 ** 2,
    zoomMs: 120, panMs: 120, resizeMs: 250, resetMs: 250, exportMs: 1000};
const WIDE = {width: 1320, height: 1000};
const NARROW = {width: 960, height: 900};
const STRIDE = 7;

function Instrument() {
    const study = window.pgBrowserStudy = {};
    const originalParse = JSON.parse;
    JSON.parse = function (value, ...args) {
        if (typeof value !== "string" || value.length < 100000 || !value.startsWith('{"candles":')) {
            return originalParse.call(this, value, ...args);
        }
        const started = performance.now();
        const data = originalParse.call(this, value, ...args);
        study.jsonDecodeMs = performance.now() - started;
        return data;
    };
    for (const [owner, name] of [[window, "atob"], [Uint8Array, "fromBase64"]]) {
        if (typeof owner[name] !== "function") continue;
        const originalDecode = owner[name];
        owner[name] = function (...args) {
            if (!study.decoding) return originalDecode.apply(this, args);
            const started = performance.now();
            const data = originalDecode.apply(this, args);
            study.binaryDecodeMs += performance.now() - started;
            return data;
        };
    }
    let multiscale;
    Object.defineProperty(window, "PriceGeneratorMultiscale", {get: () => multiscale, set(value) {
        multiscale = {...value, Open(...args) {
            const start = performance.now();
            study.decoding = true;
            study.binaryDecodeMs = 0;
            try {
                return value.Open(...args);
            } finally {
                study.decoding = false;
                study.packedPreparationMs = performance.now() - start;
            }
        }};
    }});
    let view;
    Object.defineProperty(window, "PriceGeneratorView", {get: () => view, set(value) {
        view = {...value, async Mount(...args) {
            const started = performance.now();
            study.controller = await value.Mount(...args);
            study.mountMs = performance.now() - started;
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
            study.usableMs = performance.now();
            return study.controller;
        }};
    }});
}

async function Open(page, filename) {
    const security = [];
    page.on("pageerror", (error) => security.push(error.message));
    page.on("request", (request) => {if (/^https?:/.test(request.url())) security.push(request.url());});
    await page.setOfflineMode(true);
    await page.evaluateOnNewDocument(Instrument);
    await page.goto(pathToFileURL(filename).href, {waitUntil: "domcontentloaded", timeout: 60000});
    await page.waitForFunction(() => window.pgBrowserStudy?.usableMs, {timeout: 30000});
    const timing = await page.evaluate(() => {
        const {controller, usableMs, mountMs, jsonDecodeMs, binaryDecodeMs, packedPreparationMs} = window.pgBrowserStudy;
        const navigation = performance.getEntriesByType("navigation")[0];
        const zoom = controller.chart.getModel().getComponent("dataZoom", 0).option;
        const paint = Object.fromEntries(performance.getEntriesByType("paint").map(({name, startTime}) => [name, startTime]));
        return {usableMs, mountMs, jsonDecodeMs: jsonDecodeMs ?? null, binaryDecodeMs: binaryDecodeMs ?? null,
            packedPreparationMs: packedPreparationMs ?? null, localResponseEndMs: navigation.responseEnd, paint,
            transferBytes: navigation.transferSize, initialRows: controller.chart.getModel().getSeriesByIndex(0).getData().count(),
            range: [zoom.startValue, zoom.endValue]};
    });
    assert.deepEqual(security, [], "The offline session made a remote request or raised a page error");
    return {timing, security};
}

async function ReadyFrame(page, expected, time) {
    await page.waitForFunction(({expected, time}) => {
        const chart = window.pgBrowserStudy.controller.chart;
        const points = chart.getModel().getSeriesByIndex(0).getData();
        return points.count() === expected && (time === null || points.getValues([0], 0)[0] === time);
    }, {timeout: 30000}, {expected, time});
    await page.evaluate(() => new Promise(requestAnimationFrame));
}

async function Zoom(page, source, first) {
    const startValue = source[first * STRIDE];
    const endValue = source[(first + 249) * STRIDE];
    await page.evaluate(({startValue, endValue}) => {
        window.pgBrowserStudy.controller.chart.dispatchAction({type: "dataZoom", startValue, endValue});
    }, {startValue, endValue});
    await ReadyFrame(page, 250, startValue);
}

async function VisibleRows(page) {
    return await page.evaluate(() => {
        const chart = window.pgBrowserStudy.controller.chart;
        const model = chart.getModel();
        const [price, volume, overlay] = [0, 1, 2].map((index) => model.getSeriesByIndex(index).option.data);
        const indices = model.getSeriesByIndex(0).getData().getIndices();
        return Array.from(indices, (index) => [price[index], volume[index].value, overlay[index]]);
    });
}

async function VerifySource(page, source, first, count) {
    const options = await VisibleRows(page);
    assert.equal(options.length, count);
    options.forEach(([prices, volume, average], index) => {
        const offset = (first + index) * STRIDE;
        const row = source.subarray(offset, offset + STRIDE);
        assert.deepEqual(prices, [row[0], row[1], row[4], row[3], row[2]]);
        assert.deepEqual(volume, [row[0], row[5]]);
        assert.deepEqual(average, [row[0], Number.isNaN(row[6]) ? null : row[6]]);
    });
}

async function VerifyOverview(page, source, timing, mode) {
    const count = source.length / STRIDE;
    if (mode === "ordinary") {
        await VerifySource(page, source, count - timing.initialRows, timing.initialRows);
        return;
    }

    const actual = await VisibleRows(page);
    const [start, end] = timing.range;
    const interval = source[STRIDE] - source[0];
    assert.deepEqual(timing.range, [source[0] - interval / 2, source[source.length - STRIDE] + interval / 2]);
    assert.equal(actual.length, timing.initialRows);
    let index = 0;
    for (let bucket = 0; bucket < actual.length; bucket += 1) {
        const open = source[index * STRIDE + 1];
        let high = -Infinity;
        let low = Infinity;
        let volume = 0;
        const first = index;
        while (index < count && Math.floor((source[index * STRIDE] - start) * actual.length / (end - start)) === bucket) {
            const offset = index * STRIDE;
            high = Math.max(high, source[offset + 2]);
            low = Math.min(low, source[offset + 3]);
            volume += source[offset + 5];
            index += 1;
        }
        assert.ok(index > first, "Expected a nonempty overview interval");
        const offset = (index - 1) * STRIDE;
        const time = source[offset];
        const overlay = source[offset + 6];
        assert.deepEqual(actual[bucket], [[time, open, source[offset + 4], low, high], [time, volume],
            [time, Number.isNaN(overlay) ? null : overlay]]);
    }
    assert.equal(index, count);
}

async function Screenshot(page, filename) {
    writeFileSync(filename, await page.screenshot(), {flag: "wx"});
}

async function Measure(action) {
    const started = performance.now();
    await action();
    return performance.now() - started;
}

function DownloadEvent(client) {
    return new Promise((resolve, reject) => {
        const timeout = setTimeout(() => {
            client.off("Browser.downloadProgress", changed);
            reject(new Error("No completed or cancelled browser download"));
        }, 30000);
        function changed(event) {
            if (event.state !== "completed" && event.state !== "canceled") return;
            clearTimeout(timeout);
            client.off("Browser.downloadProgress", changed);
            resolve(event);
        }
        client.on("Browser.downloadProgress", changed);
    });
}

async function ExportImage(page, client, scratch, accepted) {
    const started = performance.now();
    const [result] = await Promise.all([DownloadEvent(client), page.click('[data-action="export"]')]);
    const elapsed = performance.now() - started;
    assert.equal(result.state, "completed");
    const downloaded = join(scratch, result.guid);
    assert.equal(readFileSync(downloaded).subarray(0, 8).toString("hex"), "89504e470d0a1a0a");
    if (accepted) copyFileSync(downloaded, accepted, constants.COPYFILE_EXCL);
    unlinkSync(downloaded);
    return elapsed;
}

async function Interactions(page, client, scratch, directory, source, timing, name, repetitions, result) {
    const middle = Math.floor(source.length / STRIDE / 2);
    await Zoom(page, source, 0);
    await VerifySource(page, source, 0, 250);
    await Zoom(page, source, middle);
    await VerifySource(page, source, middle, 250);
    await Screenshot(page, join(directory, name + "-detail.png"));
    await client.send("Browser.setDownloadBehavior", {behavior: "allowAndName", downloadPath: scratch, eventsEnabled: true});
    const accepted = join(directory, name + "-export.png");
    await ExportImage(page, client, scratch, accepted);
    const {samples, checks} = result;
    checks.exactDetail = true;
    checks.sourceWarmup = true;
    for (let index = 0; index < repetitions; index += 1) {
        const next = index % 2 ? WIDE : NARROW;
        samples.zoom.push(await Measure(() => Zoom(page, source, middle + index)));
        samples.pan.push(await Measure(() => Zoom(page, source, middle + index + 127)));
        await VerifySource(page, source, middle + index + 127, 250);
        checks.exactPan = true;
        const previousWidth = await page.evaluate(() => window.pgBrowserStudy.controller.chart.getWidth());
        samples.resize.push(await Measure(async () => {
            await page.setViewport(next);
            await page.waitForFunction((previous) => {
                const width = window.pgBrowserStudy.controller.chart.getWidth();
                return width !== previous && width === document.getElementById("chart").clientWidth;
            }, {}, previousWidth);
            await ReadyFrame(page, 250, source[(middle + index + 127) * STRIDE]);
        }));
        const expected = name.startsWith("multiscale") ? await page.evaluate(() => {
            const chart = window.pgBrowserStudy.controller.chart;
            const {left, right} = chart.getModel().getComponent("grid", 0).option;
            return Math.min(512, Math.floor((chart.getWidth() - left - right) / 2));
        }) : timing.initialRows;
        samples.reset.push(await Measure(async () => {
            await page.click('[data-action="reset"]');
            await ReadyFrame(page, expected, null);
        }));
        samples.export.push(await ExportImage(page, client, scratch, null));
    }
    const prior = createHash("sha256").update(readFileSync(accepted)).digest("hex");
    await client.send("Browser.setDownloadBehavior", {behavior: "deny", eventsEnabled: true});
    const [cancelled] = await Promise.all([DownloadEvent(client), page.click('[data-action="export"]')]);
    assert.equal(cancelled.state, "canceled");
    checks.cancelledDownloadPreserved = createHash("sha256").update(readFileSync(accepted)).digest("hex") === prior;
    assert.equal(checks.cancelledDownloadPreserved, true);
    result.exportSha256 = prior;
}

async function Study(manifestPath, deps, executable, loads, repetitions, bundled) {
    const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
    const directory = dirname(manifestPath);
    const name = manifest.html.replace(/\.html$/, "");
    const filename = join(directory, manifest.html);
    const report = join(directory, name + "-browser.json");
    for (const artifact of [report, ...["overview", "detail", "export"].map((kind) => join(directory, name + "-" + kind + ".png"))]) {
        if (existsSync(artifact)) throw new Error("Choose a new directory for browser evidence: " + artifact);
    }
    const packages = createRequire(join(resolve(deps), "package.json"));
    const puppeteer = packages("puppeteer-core");
    const browserPackage = bundled ? packages("@sparticuz/chromium").default : null;
    const executablePath = browserPackage ? await browserPackage.executablePath() : executable;
    const binary = readFileSync(manifest.source);
    const source = new Float64Array(binary.buffer, binary.byteOffset, manifest.rows * STRIDE);
    assert.equal(createHash("sha256").update(binary.subarray(0, manifest.source_bytes)).digest("hex"), manifest.source_sha256);
    const results = {budget: BUDGET, host: {platform: os.platform(), release: os.release(), version: os.version(),
        arch: os.arch(), cpu: os.cpus()[0].model, logicalCpus: os.cpus().length, availableParallelism: os.availableParallelism(),
        ramBytes: os.totalmem(), node: process.version}, loads: [], manifest, failed: [],
    toolSha256: createHash("sha256").update(readFileSync(__filename)).digest("hex")};
    for (let attempt = 0; attempt < loads; attempt += 1) {
        const scratch = mkdtempSync(join(os.tmpdir(), "pg-browser-costs-"));
        let browser;
        try {
            browser = await puppeteer.launch({executablePath, args: browserPackage?.args || ["--disable-background-networking",
                "--disable-component-update", "--no-first-run"], headless: bundled ? "shell" : true,
            userDataDir: join(scratch, "profile"), defaultViewport: WIDE});
            results.browser = await browser.version();
            const page = await browser.newPage();
            const client = await page.createCDPSession();
            const {timing, security} = await Open(page, filename);
            const heap = await client.send("Runtime.getHeapUsage");
            results.loads.push({...timing, heap, liveMemoryBytes: heap.usedSize + (heap.backingStorageSize || 0)});
            if (attempt === loads - 1) {
                results.interactions = {samples: {zoom: [], pan: [], resize: [], reset: [], export: []}, checks: {}};
                await VerifyOverview(page, source, timing, manifest.mode);
                results.interactions.checks.exactOverview = true;
                await Screenshot(page, join(directory, name + "-overview.png"));
                await Interactions(page, client, scratch, directory, source, timing, name, repetitions, results.interactions);
            }
            assert.deepEqual(security, []);
        } catch (error) {
            results.failed.push({attempt: attempt + 1, error: error.message});
            break;
        } finally {
            if (browser) await browser.close();
            rmSync(scratch, {recursive: true, force: true, maxRetries: 3});
        }
    }
    const p95 = (values) => [...values].sort((a, b) => a - b)[Math.ceil(0.95 * values.length) - 1];
    const {samples} = results.interactions || {samples: {}};
    results.p95 = Object.fromEntries(Object.entries(samples).filter(([, values]) => values.length).map(([name, values]) => [name, p95(values)]));
    const prepareMs = manifest.prepare_ms + manifest.render_html_ms + manifest.write_html_ms;
    const worstMemory = Math.max(...results.loads.map(({liveMemoryBytes}) => liveMemoryBytes));
    results.budgetMisses = Object.keys(results.p95).filter((name) => results.p95[name] > BUDGET[name + "Ms"]);
    if (prepareMs > BUDGET.createMs) results.budgetMisses.push("create");
    if (manifest.html_bytes > BUDGET.htmlBytes) results.budgetMisses.push("file-size");
    if (worstMemory > BUDGET.liveMemoryBytes) results.budgetMisses.push("live-memory");
    if (results.loads.some(({usableMs}) => usableMs > BUDGET.usableMs)) results.budgetMisses.push("usable-paint");
    writeFileSync(report, JSON.stringify(results, null, 2) + "\n", {flag: "wx"});
    console.log(report);
    if (results.failed.length) process.exitCode = 1;
}

const {values, positionals} = parseArgs({options: {browser: {type: "string"}, deps: {type: "string"},
    bundled: {type: "boolean"}, loads: {type: "string", default: "3"}, runs: {type: "string", default: "12"}}, allowPositionals: true});
const loads = Number(values.loads);
const runs = Number(values.runs);
if (positionals.length !== 1 || !values.deps || Boolean(values.browser) === Boolean(values.bundled) ||
    !Number.isSafeInteger(loads) || loads < 1 || !Number.isSafeInteger(runs) || runs < 1) {
    throw new Error("Usage: node tools/browser_costs.cjs <manifest.json> --deps <path> (--browser <path> | --bundled) [--loads 3] [--runs 12]");
}
Study(resolve(positionals[0]), values.deps, values.browser, loads, runs, values.bundled).catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
