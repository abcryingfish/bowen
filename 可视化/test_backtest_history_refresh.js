const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

async function main() {
    const source = fs.readFileSync(path.join(__dirname, '结果展示/index.html'), 'utf8');
    const listeners = {};
    const timers = new Map();
    let timerId = 0;
    let requests = 0;
    let release;
    const firstRequest = new Promise(resolve => { release = resolve; });
    const c = vm.createContext({
        console,
        backtestData: [{ id: 'old', mtime: 1, summary: { metric: 7 }, config: { codes: ['000012.SZ'], run_name: '原名' } }],
        refreshActiveRunBadge() {}, updateNameFilterClearVisibility() {},
        renderCards() {}, updateRecordCountDuringLoad() {},
        recordCount: {}, emptyState: { style: {}, querySelector: () => ({}) },
        HISTORY_PAGE_SIZE: 100, HISTORY_PAGE_DELAY_MS: 0,
        fetchBacktestHistoryPage: async () => {
            requests++;
            if (requests === 1) return firstRequest;
            return { items: [{ id: 'new', mtime: 2 }, { id: 'old', mtime: 1 }], meta: { total: 2, next_offset: 2 } };
        },
        setTimeout: fn => { timers.set(++timerId, fn); return timerId; },
        clearTimeout: id => timers.delete(id),
        window: { addEventListener: (type, fn) => { listeners[type] = fn; } },
        document: { visibilityState: 'visible', addEventListener: (type, fn) => { listeners[type] = fn; } },
    });
    vm.runInContext(source.slice(source.indexOf('        let historyLoading ='),
        source.indexOf('        container.addEventListener("dragover"')), c);
    const loading = vm.runInContext('init()', c);
    await vm.runInContext('init()', c);
    assert.equal(requests, 1, '刷新并发不能启动第二条分页链');
    release({ items: [{ id: 'old', mtime: 1, config: { run_name: '更新名称' } }], meta: { total: 1, next_offset: 1 } });
    await loading;
    assert.equal(c.backtestData[0].summary.metric, 7, '刷新应保留已加载详情');
    assert.deepEqual(c.backtestData[0].config.codes, ['000012.SZ'], '摘要的精简配置不能覆盖详情配置');
    assert.equal(c.backtestData[0].config.run_name, '更新名称');
    assert.equal(timers.size, 1, '加载中的完成通知必须安排补刷新');
    const runPending = async () => {
        const pending = [...timers.values()]; timers.clear();
        pending.forEach(fn => fn());
        await new Promise(resolve => setImmediate(resolve));
    };
    await runPending();
    assert.equal(c.backtestData.length, 2);
    listeners.focus(); listeners.visibilitychange();
    assert.equal(timers.size, 1, 'focus 和 visibility 事件应合并');
    await runPending();
    listeners.storage({ key: 'unrelated' });
    assert.equal(timers.size, 0);
    listeners.storage({ key: 'BACKTEST_HISTORY_UPDATED' });
    await runPending();
    assert.equal(requests, 4);

    const board = fs.readFileSync(path.join(__dirname, 'shared/chart_board_backtest.js'), 'utf8');
    const start = board.indexOf('        async function pollBacktestJob(');
    const end = board.indexOf('        async function startBacktestJob(', start);
    const writes = [];
    const p = vm.createContext({
        backtestJobPollTimer: null, fetchBacktestJobStatus: async () => ({ status: 'done', job_id: 'j', run_tag: 'r' }),
        showBacktestModal() {}, document: { getElementById: () => null }, logUiHint() {},
        localStorage: { setItem: (...args) => writes.push(args) },
        window: {}, refreshBacktestOrderMarkers: async () => {},
        refreshCenterBottomPanel: async () => { assert.equal(writes.length, 1); },
    });
    vm.runInContext(board.slice(start, end), p);
    await vm.runInContext('pollBacktestJob("j")', p);
    assert.equal(writes[0][0], 'BACKTEST_HISTORY_UPDATED');
    assert.equal(JSON.parse(writes[0][1]).run_tag, 'r');
    console.log('历史页刷新、并发去重、详情保留与回测完成通知测试通过');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
