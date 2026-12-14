const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const quant = fs.readFileSync(path.join(__dirname, "量化因子/board_quant.js"), "utf8");
const core = fs.readFileSync(path.join(__dirname, "shared/chart_board_core.js"), "utf8");

function fn(source, name) {
    let start = source.indexOf("function " + name + "(");
    assert(start >= 0, name);
    if (source.slice(start - 6, start) === "async ") start -= 6;
    const next = source.indexOf("\nfunction ", start + 1);
    const asyncNext = source.indexOf("\nasync function ", start + 1);
    const end = Math.min(...[next, asyncNext, source.length].filter((v) => v >= 0));
    return source.slice(start, end);
}

test("未计算或非法值显示缺失，真实零值保留", () => {
    const ctx = vm.createContext({});
    vm.runInContext(fn(quant, "formatFactorSnapshotValue"), ctx);
    for (const value of [null, undefined, NaN, Infinity, -Infinity]) {
        assert.equal(ctx.formatFactorSnapshotValue(value), "缺失");
    }
    assert.equal(Number(ctx.formatFactorSnapshotValue(0)), 0);
});

test("量化副图缺失日期用空白，正式零仍显示零", () => {
    const ctx = vm.createContext({ PAGE_VIEW: "quant", currentInterval: "1day",
        barsCache: [{ time: 1 }, { time: 2 }, { time: 3 }], alignToCurrentInterval: (t) => t, toChartTime: (t) => t });
    vm.runInContext(fn(core, "buildSignalSeriesData"), ctx);
    const output = ctx.buildSignalSeriesData([{ time: 1, value: 0 }, { time: 2, value: null }]);
    assert.deepEqual(JSON.parse(JSON.stringify(output)), [{ time: 1, value: 0 }, { time: 2 }, { time: 3 }]);
});

test("盘中缓存过期后同一天重新请求，正式结果替换盘中值", async () => {
    let now = Date.UTC(2026, 10, 9, 8);
    let calls = 0;
    let displayed;
    const target = Date.UTC(2026, 10, 9) / 1000;
    const ctx = vm.createContext({
        Date: { now: () => now }, currentInterval: "1day", currentCode: "000001.SZ", lastBarTime: target,
        isRightPanelSnapshotSurfaceActive: () => true, shouldUseBacktestPositionSnapshotPanel: () => false,
        normalizeTimeToSeconds: Number, factorCatalogReady: true,
        getSnapshotRequestSignature: () => ({ mode: "core", cacheToken: "core", groupIds: [] }),
        lastRenderedSnapshotKey: "", rightPanelSnapshotCache: new Map(), snapshotRequestSeq: 0,
        snapshotDebounceTimer: null, currentFactorSnapshotTime: null,
        renderFactorSnapshotStatus: () => {}, renderFactorSnapshotToRightPanel: (data) => { displayed = data; },
        fetchFactorSnapshot: async () => {
            calls++;
            return { factors: { total_buy_signal: calls === 1 ? 1 : 0 }, meta: { provisional: calls === 1 } };
        },
    });
    vm.runInContext(fn(quant, "isFactorSnapshotCacheFresh") + fn(quant, "scheduleFactorSnapshotForRightPanel"), ctx);
    ctx.scheduleFactorSnapshotForRightPanel(target, true);
    await new Promise(setImmediate);
    assert.equal(displayed.factors.total_buy_signal, 1);
    now += 1000;
    ctx.scheduleFactorSnapshotForRightPanel(target, true);
    await new Promise(setImmediate);
    assert.equal(calls, 1);
    now += 11000;
    ctx.scheduleFactorSnapshotForRightPanel(target, true);
    await new Promise(setImmediate);
    assert.equal(calls, 2);
    assert.equal(displayed.factors.total_buy_signal, 0);
    assert.equal(displayed.meta.provisional, false);
});

test("历史盘中/缺失快照也会过期，不永久锁住旧结果", () => {
    const ctx = vm.createContext({});
    vm.runInContext(fn(quant, "isFactorSnapshotCacheFresh"), ctx);
    const now = Date.UTC(2026, 10, 9, 8);
    const prior = Date.UTC(2026, 10, 6) / 1000;
    for (const data of [{ meta: { provisional: true } }, { no_data: true }, { meta: { missing_factors: ["x"] } }]) {
        assert.equal(ctx.isFactorSnapshotCacheFresh({ ...data, fetchedAtMs: now - 11000 }, prior, now), false);
    }
    assert.equal(ctx.isFactorSnapshotCacheFresh({ fetchedAtMs: now - 61000, meta: {} }, prior, now), false);
});

test("刷新已加载的待替换范围后移除临时来源标记", () => {
    const pending = new Map();
    const ctx = vm.createContext({ provisionalSignalTimesByKey: pending });
    vm.runInContext(fn(quant, "getQuantSignalRefreshStart") + fn(quant, "rememberQuantSignalSources"), ctx);
    ctx.rememberQuantSignalSources("stock|factor", { meta: { provisional_times: [5, 6, 9] } }, 1, 9);
    assert.equal(ctx.getQuantSignalRefreshStart("stock|factor", 1, 9, false), 5);
    ctx.rememberQuantSignalSources("stock|factor", { meta: { provisional_times: [9] } }, 5, 9);
    assert.equal(ctx.getQuantSignalRefreshStart("stock|factor", 1, 9, false), 9);
    ctx.rememberQuantSignalSources("stock|factor", { meta: { source: "formal" } }, 9, 9);
    assert.equal(pending.has("stock|factor"), false);
});

test("新增因子读取失败时保留其他已选因子的信号", async () => {
    const existingPoints = [{ time: 1, value: 0.5 }];
    const existingExtra = [{ time: 2, value: 0.25 }];
    const fetchCalls = [];
    const notices = [];
    const ctx = vm.createContext({
        currentCode: "000001.SZ", currentInterval: "1day", selectedFactorName: "existing",
        activeFactorNames: ["existing", "new"], signalPoints: existingPoints, lastSignalTime: 1,
        barsCache: [{ time: 1 }, { time: 2 }], missingFactorKeys: new Set(),
        extraSignalPointsByFactor: new Map([["new", existingExtra]]),
        extraLastSignalTimeByFactor: new Map([["new", 2]]),
        isYkrsCode: () => false, buildMissingFactorKey: () => "stock|new|1day",
        computeSignalRangeFromBars: () => ({ fromTs: 1, toTs: 2 }),
        getFactorLastSeenTime: () => null, getQuantSignalRefreshStart: (_key, fromTs) => fromTs,
        computeSignalInitialLimit: () => 300, FACTOR_FETCH_LIMIT_INCREMENTAL: 300,
        fetchFactorSignals: async (...args) => { fetchCalls.push(args); throw Error("network unavailable"); },
        getFactorPoints: () => existingExtra, mergeFactorPoints: (left) => left,
        rememberQuantSignalSources: () => {}, logUiHint: message => notices.push(message),
        getDisplayLabelForFactorColumn: name => name,
    });
    vm.runInContext(fn(quant, "refreshSingleFactorData"), ctx);

    await ctx.refreshSingleFactorData("new", true);

    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0][0], "000001.SZ");
    assert.equal(fetchCalls[0][1], "new");
    assert.equal(ctx.signalPoints, existingPoints);
    assert.equal(ctx.extraSignalPointsByFactor.get("new"), existingExtra);
    assert.match(notices[0], /network unavailable/);
});

test("保留旧因子时使用该因子的原始时间，不借用其他因子的最新时间", () => {
    const ctx = vm.createContext({ currentFactorSnapshotPayload: { meta: {
        factor_sources: { buy: "intraday", sell: "formal" }, quote_cutoff_time: "2026-11-09 14:00:00",
        factor_quote_times: { buy: "2026-11-09 10:00:00" },
        factor_calculated_times: { buy: "2026-11-09 10:00:02" },
    } } });
    vm.runInContext(fn(quant, "getFactorSnapshotValueTitle"), ctx);
    assert.match(ctx.getFactorSnapshotValueTitle("buy"), /10:00:00/);
    assert.match(ctx.getFactorSnapshotValueTitle("buy"), /10:00:02/);
    assert.doesNotMatch(ctx.getFactorSnapshotValueTitle("buy"), /14:00:00/);
    assert.equal(ctx.getFactorSnapshotValueTitle("sell"), "正式因子");
});

test("北京时间跨日立即使盘中缓存失效，即使缓存刚取得", () => {
    const ctx = vm.createContext({});
    vm.runInContext(fn(quant, "isFactorSnapshotCacheFresh"), ctx);
    const midnight = Date.UTC(2026, 10, 9, 16);
    const day = Date.UTC(2026, 10, 9) / 1000;
    const cache = { fetchedAtMs: midnight - 2, meta: { provisional: true } };
    assert.equal(ctx.isFactorSnapshotCacheFresh(cache, day, midnight - 1), true);
    assert.equal(ctx.isFactorSnapshotCacheFresh(cache, day, midnight), false);
});

test("跨日重读正式历史和原耦合选择，清除旧盘中缓存且仅执行一次", async () => {
    const day = Date.UTC(2026, 10, 9) / 1000;
    const calls = [];
    const ctx = vm.createContext({
        Date: { now: () => Date.UTC(2026, 10, 9, 16) }, quantSignalCalendarDay: day,
        quantCalendarRefreshPending: false, currentCode: "000001.SZ", currentFactorSnapshotTime: day, lastBarTime: day,
        coupledSignalPoints: [{ time: day, value: 1 }], coupledSignalRequest: { code: "000001.SZ", factors: ["original"] },
        rightPanelSnapshotCache: new Map([["old", {}]]), provisionalSignalTimesByKey: new Map([["old", [day]]]),
        lastRenderedSnapshotKey: "old", snapshotRequestSeq: 0,
        document: { getElementById: () => null }, renderFactorSnapshotStatus: () => {},
        refreshSlotBoundSignalData: async initial => calls.push(["slots", initial]),
        refreshSignalData: async initial => calls.push(["factors", initial]),
        scheduleFactorSnapshotForRightPanel: (time, immediate) => calls.push(["snapshot", time, immediate]),
        fetchFactorCoupleSeries: async (code, factors) => {
            calls.push(["couple", code, [...factors]]);
            return { series: [{ time: day, value: 0 }] };
        },
        updateCoupledSignalOverlay: () => {}, logUiHint: message => { throw Error(message); },
    });
    ctx.clearCoupledSignalLayer = () => { ctx.coupledSignalPoints = []; };
    vm.runInContext(fn(quant, "refreshQuantCalendarDay"), ctx);
    assert.equal(await ctx.refreshQuantCalendarDay(), true);
    assert.equal(ctx.rightPanelSnapshotCache.size, 0);
    assert.equal(ctx.provisionalSignalTimesByKey.size, 0);
    assert.equal(ctx.coupledSignalPoints[0].value, 0);
    assert.deepEqual(calls, [["slots", true], ["factors", true], ["snapshot", day, true], ["couple", "000001.SZ", ["original"]]]);
    assert.equal(await ctx.refreshQuantCalendarDay(), false);
    assert.equal(calls.length, 4);
});
