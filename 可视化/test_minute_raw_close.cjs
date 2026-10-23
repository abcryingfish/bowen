const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, 'shared/chart_board_core.js'), 'utf8');

function context(names, overrides = {}) {
    const ctx = vm.createContext({
        URLSearchParams, Date, console, API_BASE_URL: 'http://localhost:8000',
        tvDayMinutePrevCloseCache: new Map(), ...overrides,
    });
    for (const name of names) {
        const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
        assert.ok(start >= 0, name);
        const tail = source.slice(start);
        const end = tail.search(/\n(?:async )?function /);
        vm.runInContext(end < 0 ? tail : tail.slice(0, end), ctx);
    }
    return ctx;
}

test('all adjustment modes open the modal with raw previous close', () => {
    for (const adjustedClose of [10, 8, 20, 7.5, 21]) {
        let received;
        const ctx = context(['openTvDayModalForBarIndex'], {
            currentInterval: '1day', currentCode: '000001.SZ',
            isMainChartLineMode: () => false, alignToCurrentInterval: value => value,
            barsCache: [{ time: 100, close: adjustedClose, raw_close: 10 }, { time: 200 }],
            openTvDayModal: (...args) => { received = args; },
        });
        assert.equal(ctx.openTvDayModalForBarIndex(1), true);
        assert.deepEqual(received, ['000001.SZ', 200, 10]);
        ctx.openTvDayModalForBarIndex(0);
        assert.ok(Number.isNaN(received[2]));
    }
});

function chartContext() {
    const series = () => ({ setData(data) { this.data = data; }, applyOptions(options) { this.options = options; } });
    const scales = {};
    const note = {};
    return context(['updateTvDayMinuteChartData'], {
        tvDayMinuteChart: {
            priceScale: key => scales[key] ||= { applyOptions(options) { this.options = options; } },
        },
        scales, note, document: { getElementById: () => note },
        tvDayMinuteCandleSeries: series(), tvDayMinutePercentSeries: series(), tvDayMinuteVolumeSeries: series(),
        tvDayMinuteKeyboardIndex: -1, tvDayMinuteBarsCache: [], getAShareVolumeColor: () => 'red',
    });
}

test('minute percentage is 5% above raw close; missing baseline keeps price and hides percentage', () => {
    const ctx = chartContext();
    const bars = [{ time: 100, close: 10.5, volume: 100 }];
    ctx.updateTvDayMinuteChartData(bars, 10);
    assert.equal(ctx.tvDayMinutePercentSeries.data[0].value, 5);
    for (const invalid of [NaN, 0, null, -1]) {
        ctx.updateTvDayMinuteChartData(bars, invalid);
        assert.equal(ctx.tvDayMinutePercentSeries.data.length, 0);
        assert.equal(ctx.scales.right.options.visible, false);
        assert.equal(ctx.tvDayMinuteCandleSeries.data[0].value, 10.5);
        const originalRange = { priceRange: { minValue: 10, maxValue: 11 } };
        assert.equal(ctx.tvDayMinuteCandleSeries.options.autoscaleInfoProvider(() => originalRange), originalRange);
        assert.match(ctx.note.textContent, /涨跌幅暂不可用/);
    }
    ctx.updateTvDayMinuteChartData(bars, 10);
    assert.equal(ctx.scales.right.options.visible, true);
    assert.equal(ctx.note.textContent, '');
});

function fallbackContext(fetch) {
    return context(['fetchTvDayMinutePrevClose', 'isNoDataErrorResponse'], { fetch });
}

test('fallback uses unadjusted day bars, excludes current day and shares cached request', async () => {
    const calls = [];
    const day = Date.UTC(2026, 9, 8) / 1000;
    const ctx = fallbackContext(async url => {
        calls.push(new URL(url));
        return { ok: true, json: async () => ({ bars: [{ close: 10 }] }) };
    });
    assert.deepEqual(await Promise.all([
        ctx.fetchTvDayMinutePrevClose('000001.SZ', day),
        ctx.fetchTvDayMinutePrevClose('000001.SZ', day),
    ]), [10, 10]);
    assert.equal(await ctx.fetchTvDayMinutePrevClose('000001.SZ', day), 10);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].searchParams.get('adjust'), 'none');
    assert.equal(calls[0].searchParams.get('to'), String(day - 1));
    assert.equal(calls[0].searchParams.get('limit'), '1');
});

test('fallback extends through suspension and stops at available history', async () => {
    const day = Date.UTC(2026, 9, 8) / 1000;
    const calls = [];
    const ctx = fallbackContext(async url => {
        calls.push(new URL(url));
        return { ok: true, json: async () => ({ bars: calls.length === 2 ? [{ close: 10 }] : [] }) };
    });
    assert.equal(await ctx.fetchTvDayMinutePrevClose('000001.SZ', day, day - 100 * 86400), 10);
    assert.equal(calls.length, 2);
    assert.equal(calls[1].searchParams.get('to'), String(Number(calls[0].searchParams.get('from')) - 1));
    assert.ok(Number.isNaN(await ctx.fetchTvDayMinutePrevClose('IPO.SZ', day, day)));
    assert.equal(calls.length, 2);
});

test('network errors are not cached as a missing baseline', async () => {
    let attempts = 0;
    const ctx = fallbackContext(async () => {
        attempts++;
        if (attempts === 1) throw Error('offline');
        return { ok: true, json: async () => ({ bars: [{ close: 10 }] }) };
    });
    const day = Date.UTC(2026, 9, 8) / 1000;
    await assert.rejects(ctx.fetchTvDayMinutePrevClose('000001.SZ', day), /offline/);
    assert.equal(await ctx.fetchTvDayMinutePrevClose('000001.SZ', day), 10);
});

test('normal load needs no daily request; stale popup result cannot overwrite a new popup', async () => {
    let resolveBars, renders = 0;
    const ctx = context(['loadTvDayMinuteChart'], {
        tvDayMinuteRefreshToken: 1, tvDayMinuteModalState: { prevClose: 10 },
        setTvDayMinuteStatus: () => {}, resetTvDayMinuteChart: () => {},
        fetchTvDayMinuteBars: () => new Promise(resolve => { resolveBars = resolve; }),
        fetchTvDayMinutePrevClose: () => { throw Error('unexpected daily request'); },
        renderTvDayMinuteChart: () => { renders++; },
    });
    const loading = ctx.loadTvDayMinuteChart('000001.SZ', 100, 10);
    ctx.tvDayMinuteRefreshToken++;
    ctx.tvDayMinuteModalState = { prevClose: 20 };
    resolveBars([{ close: 10.5 }]);
    await loading;
    assert.equal(renders, 0);
    assert.equal(ctx.tvDayMinuteModalState.prevClose, 20);
});
