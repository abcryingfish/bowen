const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, 'shared/chart_board_backtest.js'), 'utf8');
function section(start, end) {
    return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
}
function setup() {
    let tag = 'deleted';
    const calls = [], hints = [];
    const runContext = { clearActiveRun: () => { tag = ''; }, setActiveRun: value => { tag = value; } };
    const c = vm.createContext({
        URL, URLSearchParams, API_BASE_URL: 'http://localhost:8000',
        window: { BacktestRunContext: runContext, location: { href: 'http://localhost/quant?run_tag=deleted&run_label=old' },
            history: { replaceState: (_, __, url) => { c.window.location.href = url; } } },
        BacktestRunContext: runContext, getSelectedRunTag: () => tag,
        appendRunTagParam: params => { if (tag) params.set('run_tag', tag); },
        backtestOrderItems: [{ old: true }], applyBacktestOrderMarkers: () => {},
        logUiHint: value => hints.push(value),
        fetch: async url => { calls.push(url); return { ok: false, status: 404, json: async () => ({error:{message:'missing'}}) }; },
        isYkrsCode: () => false, currentInterval: '1day', currentCode: '000012.SZ', barsCache: [{time:1}, {time:2}],
        backtestJobPollTimer: null, showBacktestModal: () => {}, document: { getElementById: () => null },
        localStorage: {setItem: () => {}}, refreshCenterBottomPanel: async () => {},
    });
    for (const [start, end] of [
        ['        async function fetchBacktestOrders(', '        async function fetchLatestBacktestSummary('],
        ['        async function fetchBacktestSummaryForActiveRun(', '        async function submitBacktestRun('],
        ['        async function pollBacktestJob(', '        async function startBacktestJob('],
        ['        async function refreshBacktestOrderMarkers(', '        installCenterBacktestClickDelegation();'],
    ]) vm.runInContext(section(start, end), c);
    return {c, calls, hints, tag: () => tag};
}
async function main() {
    const deleted = setup();
    await deleted.c.refreshBacktestOrderMarkers();
    assert.equal(deleted.tag(), '');
    assert.equal(new URL(deleted.c.window.location.href).searchParams.has('run_tag'), false);
    assert.equal(deleted.c.backtestOrderItems.length, 0);
    await deleted.c.refreshBacktestOrderMarkers();
    assert.equal(deleted.calls.length, 2, '已删除选择只核验一次，不重复请求旧文件');
    assert.equal(deleted.hints.length, 1);

    const incomplete = setup();
    incomplete.c.fetch = async url => url.includes('/orders?')
        ? {ok:false, status:404, json:async()=>({error:{message:'order missing'}})}
        : {ok:true, json:async()=>({item:{summary:{metric:1}}})};
    await incomplete.c.refreshBacktestOrderMarkers();
    assert.equal(incomplete.tag(), 'deleted', '摘要存在时不能把缺订单文件误判为已删除');
    assert.match(incomplete.hints[0], /order missing/);

    const failed = setup();
    failed.c.fetch = async () => ({ok:false, status:500, json:async()=>({error:{message:'server error'}})});
    await failed.c.refreshBacktestOrderMarkers();
    assert.equal(failed.tag(), 'deleted');
    assert.match(failed.hints[0], /server error/);

    const completed = setup();
    completed.c.fetchBacktestJobStatus = async () => ({status:'done', run_tag:'new', summary:{'回测名称':'新回测'}});
    completed.c.fetch = async url => { completed.calls.push(url); return {ok:true, json:async()=>({items:[{side:'BUY'}]})}; };
    await completed.c.pollBacktestJob('j');
    assert.equal(completed.tag(), 'new');
    assert.equal(new URL(completed.c.window.location.href).searchParams.get('run_tag'), 'new');
    assert.match(completed.calls[0], /run_tag=new/);
    assert.equal(completed.c.backtestOrderItems[0].side, 'BUY');

    const stale = setup();
    let resolve;
    stale.c.fetchBacktestOrders = () => new Promise(r => { resolve = r; });
    const pending = stale.c.refreshBacktestOrderMarkers();
    stale.c.BacktestRunContext.setActiveRun('new');
    stale.c.backtestOrderItems = [{side:'BUY'}];
    resolve({items:[{side:'SELL'}]});
    await pending;
    assert.equal(stale.c.backtestOrderItems[0].side, 'BUY', '旧请求不能覆盖新回测标记');
    console.log('已删除选择、缺失订单、服务错误、完成切换与旧请求竞态测试通过');
}
main().catch(error => {console.error(error); process.exitCode=1;});
