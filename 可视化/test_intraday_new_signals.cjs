const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const html = fs.readFileSync(path.join(__dirname, '盘中信号/index.html'), 'utf8');
const core = fs.readFileSync(path.join(__dirname, 'shared/chart_board_core.js'), 'utf8');

function coreFn(name) {
  const start = core.search(new RegExp(`^(?:async )?function ${name}\\(`, 'm'));
  assert.ok(start >= 0, name);
  return core.slice(start, core.indexOf('\n}', start) + '\n}'.length);
}

function fn(name) {
  const pattern = new RegExp(`^  (?:async )?function ${name}\\(`, 'm');
  const start = html.search(pattern);
  assert.ok(start >= 0, name);
  const end = html.indexOf('\n  }', start) + '\n  }'.length;
  return html.slice(start, end);
}

function stock(code, keys, values = {}) {
  return { htsc_code: code, stock_name: '中文股票', signals: keys.map(key => ({ key, name: key,
    first_time: '2026-11-11 09:31:00', last_time: values.last_signal_time || '2026-11-11 10:00:00' })),
    first_time: '2026-11-11 09:31:00', last_signal_time: '2026-11-11 10:00:00',
    first_price: 10, change_pct: 2.345, ...values };
}

test('盘中页面读取结构化API错误、旧字符串错误和未知错误，不把对象显示成文字', async () => {
  for (const [error, message] of [
    [{code:'DATA_NOT_FOUND',message:'2026-11-16 收盘结果尚未就绪，请稍后重试'}, '2026-11-16 收盘结果尚未就绪，请稍后重试'],
    ['历史记录不存在', '历史记录不存在'],
    [{code:'UNKNOWN'}, '请求失败'],
    [{message:{detail:'unexpected'}}, '请求失败'],
  ]) {
    const ctx = vm.createContext({location:{protocol:'http:'}, AbortSignal,
      fetch:async () => ({ok:false,json:async () => ({error})})});
    vm.runInContext(fn('api'), ctx);
    await assert.rejects(ctx.api('/api/market/intraday-new-signals'), exception => exception.message === message);
  }
  const ctx = vm.createContext({location:{protocol:'http:'}, AbortSignal,
    fetch:async () => ({ok:true,json:async () => ({stocks:[],value:null})})});
  vm.runInContext(fn('api'), ctx);
  assert.equal((await ctx.api('/api/market/intraday-new-signals')).value, null);
});

function bars(...days) {
  return {bars: days.map(day => ({time: Date.parse(`${day}T00:00:00Z`) / 1000, close: 3000}))};
}

function context(extra = {}) {
  const elements = new Map();
  const node = () => ({ children: [], dataset: {}, style: {}, hidden: false,
    insertCell() { const cell = node(); this.append(cell); return cell; },
    append(...items) { for (const item of items) this.children.push(...(item.fragment ? item.children : [item])); },
    replaceChildren(...items) { this.children = []; this.append(...items); } });
  const el = id => { if (!elements.has(id)) elements.set(id, node()); return elements.get(id); };
  el('new-signals-dialog').open = true;
  const ctx = vm.createContext({ el, Set, Number, Date, encodeURIComponent, URL, URLSearchParams,
    location: {search: '', protocol: 'http:', origin: 'http://127.0.0.1:8086'}, localStorage: {getItem: () => null},
    document: { createElement: node, createDocumentFragment: () => ({ ...node(), fragment: true }) },
    stockName: s => s.stock_name, signalFilter: null, hongSignalsVisible: false, newSignalsRequest: 0,
    recordScope: {value: 'all'}, poolDays: null, poolError: '', windowForDay: null,
    newSignalsComparison: {day:'2026-11-11',selectionKey:'bottom,buy,sell',baselineDay:'',status:'loading',stocks:[]},
    state: { trading_day: '2026-11-11', available_signal_days: ['2026-11-11', '2026-11-10'], stocks: [],
      available_signals: ['buy','sell','bottom'].map(key => ({key,name:key})) },
    api: async () => { throw new Error('Unexpected API'); }, ...extra });
  for (const name of ['isSignalVisible', 'recordPoolFor', 'selectNewSignalStocks', 'sortStocksByTime', 'newSignalsMarketApiBase',
    'previousTradingDayFromBars', 'readNewSignalTradingDay', 'renderNewSignals', 'loadNewSignalBaseline']) vm.runInContext(fn(name), ctx);
  return ctx;
}

function ready(ctx, stocks = ctx.state.stocks) {
  const keys = ctx.signalFilter === null ? ctx.state.available_signals.map(s=>s.key) : [...ctx.signalFilter];
  ctx.newSignalsComparison = {day:ctx.state.trading_day,selectionKey:keys.sort().join(','),baselineDay:'2026-11-10',
    status:'ready',fetchedAt:Date.now(),meta:{mode:'realtime'},stocks:stocks.map(s => ({htsc_code:s.htsc_code,
      signals:s.signals.map(signal=>({key:signal.key,value:1,source:'intraday'}))}))};
}

function response(stocks = []) {
  return {day:'2026-11-11',baseline_day:'2026-11-10',stocks,meta:{mode:'realtime'}};
}

test('单日新增随范围切换，名单未就绪时清空全市场结果', () => {
  const ctx = context();
  ready(ctx, [stock('A', ['buy']), stock('B', ['buy'])]);
  ctx.renderNewSignals();
  const rows = ctx.el('new-signals-stocks');
  assert.equal(rows.children.length, 2);
  ctx.recordScope.value = 'pool';
  ctx.renderNewSignals();
  assert.equal(rows.children.length, 0);
  assert.match(ctx.el('new-signals-status').textContent, /正在读取股票池/);
  ctx.poolDays = [{day:'2026-11-10', stocks:[['B','乙']]}, {day:'2026-11-11', stocks:[['A','甲']]}];
  ctx.renderNewSignals();
  assert.deepEqual(rows.children.map(row => row.children[0].textContent), ['B']);
  assert.match(ctx.el('new-signals-count').textContent, /新增 1 只/);
  ctx.recordScope.value = 'all';
  ctx.renderNewSignals();
  assert.equal(rows.children.length, 2);
});

test('30 日新增先按信号日股票池筛选，再统计每股日期和标签', async () => {
  const days = ['2026-11-10', '2026-11-11'];
  const ctx = context({
    poolFileDay: days[1], monthRequest: 0, monthQueryKey: null,
    monthDialog: {open:true}, monthEnd: {value:days[1], validity:{valid:true}},
    monthRows: [], monthSortField:'lastDay', monthDescending:true,
    poolDays:[{day:days[0], stocks:[['A','甲']]}],
    readNewSignalWindowDays: async () => days.map((day,i) => ({day, baseline_day:days[i-1] || '2026-11-09'})),
    api: async url => {
      const params = new URL(url).searchParams;
      const day = params.get('day');
      return {day, baseline_day:params.get('baseline_day'), stocks:[stock('A',[day === days[0] ? 'sell' : 'buy']), stock('B',['buy'])]};
    },
  });
  for (const name of ['mergeNewSignalWindow','renderSortedMonthRows','loadNewSignalWindow']) vm.runInContext(fn(name), ctx);
  await ctx.loadNewSignalWindow();
  assert.deepEqual(Array.from(ctx.monthRows, r => r.dayCount), [2,2]);
  ctx.recordScope.value = 'pool';
  await ctx.loadNewSignalWindow();
  assert.deepEqual(Array.from(ctx.monthRows, r => [r.code,r.dayCount,r.firstDay,r.row.children[2].textContent]), [['A',1,days[1],'buy']]);
  ctx.recordScope.value = 'all';
  await ctx.loadNewSignalWindow();
  assert.deepEqual(Array.from(ctx.monthRows, r => r.dayCount), [2,2]);
});

function revealContext() {
  let click;
  const button = {addEventListener: (_, handler) => { click = handler; }, setAttribute() {}};
  const ctx = vm.createContext({el: () => button, state: null, hongSignalsVisible: false, revealClicks: 0, revealStartedAt: 0});
  const start = html.indexOf("  el('signal-reveal').addEventListener('click',");
  assert.ok(start >= 0);
  vm.runInContext(html.slice(start, html.indexOf('\n  });', start) + '\n  });'.length), ctx);
  return {ctx, click: timeStamp => click({timeStamp})};
}

test('3 秒内第十次点击才切换，再十次恢复隐藏', () => {
  const {ctx, click} = revealContext();
  for (let i = 0; i < 9; i++) click(i * 300);
  assert.equal(ctx.hongSignalsVisible, false);
  click(2700);
  assert.equal(ctx.hongSignalsVisible, true);
  for (let i = 0; i < 9; i++) click(3000 + i * 300);
  assert.equal(ctx.hongSignalsVisible, true);
  click(5700);
  assert.equal(ctx.hongSignalsVisible, false);
});

test('3 秒是整组点击窗口，超时的点击重新作为第一次', () => {
  const {ctx, click} = revealContext();
  for (let i = 0; i < 9; i++) click(i * 300);
  click(3001);
  assert.equal(ctx.hongSignalsVisible, false);
  assert.equal(ctx.revealClicks, 1);
  for (let i = 1; i < 9; i++) click(3001 + i * 200);
  assert.equal(ctx.hongSignalsVisible, false);
  click(4801);
  assert.equal(ctx.hongSignalsVisible, true);
});

test('恰好 3 秒内第十次有效，按输入事件时间计时', () => {
  const {ctx, click} = revealContext();
  for (let i = 0; i < 9; i++) click(i * 300);
  click(3000);
  assert.equal(ctx.hongSignalsVisible, true);
});

test('完整代码去重，同股多个标签仍为一行，保留主表顺序', () => {
  const ctx = context();
  const today = [stock('000002.SZ', ['buy', 'sell']), stock('000001.SZ', ['buy', 'sell']), stock('000003.SZ', ['sell'])];
  const yesterday = [stock('000001.SZ', ['buy'])];
  const rows = ctx.selectNewSignalStocks(today, yesterday, null);
  assert.deepEqual(Array.from(rows, s => s.htsc_code), ['000002.SZ', '000003.SZ']);
  assert.equal(rows[0].signals.length, 2);
  assert.equal(rows[0].first_price, 10);
});

test('旧筛选缓存不能绕过默认隐藏，解锁后弹窗重新包含洪信号', () => {
  const ctx = context();
  const hong = {key:'hong_historical_bottom',name:'洪历史大底'};
  ctx.state.available_signals = [{key:'buy',name:'总买入'}, hong];
  ctx.signalFilter = new Set(['buy', hong.key]);
  ctx.state.stocks = [stock('A', ['buy', hong.key]), stock('B', [hong.key])];
  ready(ctx);
  ctx.newSignalsComparison.selectionKey = 'buy';
  ctx.renderNewSignals();
  const rows = ctx.el('new-signals-stocks').children;
  assert.equal(rows.length, 1);
  assert.deepEqual(Array.from(rows[0].children[3].children, tag => tag.textContent), ['总买入']);
  assert.equal(ctx.state.stocks[0].signals.length, 2);
  assert.equal(ctx.signalFilter.has(hong.key), true);
  ctx.hongSignalsVisible = true;
  ready(ctx);
  ctx.renderNewSignals();
  assert.equal(ctx.el('new-signals-stocks').children.length, 2);
  assert.deepEqual(Array.from(ctx.el('new-signals-stocks').children[0].children[3].children, tag => tag.textContent), ['总买入', hong.name]);
  ctx.hongSignalsVisible = false;
  ready(ctx);
  ctx.newSignalsComparison.selectionKey = 'buy';
  ctx.renderNewSignals();
  assert.equal(ctx.el('new-signals-stocks').children.length, 1);
  assert.deepEqual(Array.from(ctx.el('new-signals-stocks').children[0].children[3].children, tag => tag.textContent), ['总买入']);
});

test('两天使用同一 OR 筛选；昨天只有未选信号不排除今天的匹配股票', () => {
  const ctx = context();
  const today = [stock('A', ['buy', 'sell']), stock('B', ['buy']), stock('C', ['sell']), stock('D', ['bottom'])];
  const yesterday = [stock('A', ['sell']), stock('B', ['buy']), stock('D', ['bottom'])];
  assert.deepEqual(Array.from(ctx.selectNewSignalStocks(today, yesterday, new Set(['buy'])), s => s.htsc_code), ['A']);
  assert.deepEqual(Array.from(ctx.selectNewSignalStocks(today, yesterday, new Set(['buy', 'bottom'])), s => s.htsc_code), ['A']);
  assert.equal(ctx.selectNewSignalStocks(today, yesterday, new Set()).length, 0);
});

test('未勾选标签和时间不进入弹窗，所选失效标签也不回填', () => {
  const ctx = context();
  ctx.signalFilter = new Set(['buy']);
  ctx.state.stocks = [stock('000568.SZ',['buy','sell'])];
  ctx.state.stocks[0].signals[0].last_time = '2026-11-11 09:36:12';
  ctx.state.stocks[0].signals[1].last_time = '2026-11-11 10:11:49';
  ready(ctx);
  ctx.renderNewSignals();
  const cells = ctx.el('new-signals-stocks').children[0].children;
  assert.equal(cells[3].children.length,1);
  assert.equal(cells[3].children[0].textContent,'buy');
  assert.equal(cells[4].textContent,'09:36:12');
  assert.equal(ctx.state.stocks[0].signals.length,2);
});

test('打开期间刷新批量当前值，缓存交易日期；新请求不会重复并发', async () => {
  let resolve;
  const calls=[];
  const ctx=context({api:url => {calls.push(url); return new Promise(done=>{resolve=done;});}});
  ctx.state.stocks=[stock('A',['buy'])];
  ready(ctx);
  ctx.newSignalsComparison.fetchedAt=Date.now()-3000;
  ctx.renderNewSignals();
  ctx.renderNewSignals();
  assert.equal(calls.length,1);
  assert.ok(calls[0].includes('/intraday-new-signals?'));
  resolve(response());
  await new Promise(setImmediate);
  assert.equal(ctx.el('new-signals-stocks').children.length,0);
  assert.equal(ctx.newSignalsComparison.status,'ready');
});

test('清空筛选立即清空弹窗且不请求当前值', () => {
  const ctx=context();
  ctx.signalFilter=new Set();
  ctx.renderNewSignals();
  assert.equal(ctx.newSignalsComparison,null);
  assert.match(ctx.el('new-signals-status').textContent,/尚未选择/);
});

test('七列详情及右侧跳转、中文、当前标签、缺失值与所选命中展示正确', () => {
  const ctx = context();
  ctx.state.stocks = [stock('000002.SZ', ['buy', 'sell']), stock('000003.SZ', ['buy'], {change_pct: null, first_price: null})];
  ready(ctx);
  ctx.renderNewSignals();
  const rows = ctx.el('new-signals-stocks').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].children.length, 8);
  assert.equal(rows[0].children[1].textContent, '中文股票');
  assert.equal(rows[0].children[2].textContent, '+2.35%');
  assert.equal(rows[0].children[3].children.length, 2);
  assert.equal(rows[0].children[4].textContent, '10:00:00');
  assert.equal(rows[0].children[5].textContent, '09:31:00');
  assert.equal(rows[0].children[6].textContent, '10.00');
  assert.equal(rows[1].children[2].textContent, '—');
  assert.equal(rows[1].children[6].textContent, '—');
  for (const [index, code] of ['000002.SZ', '000003.SZ'].entries()) {
    const link = rows[index].children[7].children[0];
    const url = new URL(link.href);
    assert.equal(url.origin, 'http://127.0.0.1:8086');
    assert.equal(decodeURIComponent(url.pathname), '/量化因子/index.html');
    assert.equal(url.searchParams.get('code'), code);
    assert.equal(link.target, '_blank');
    assert.equal(link.rel, 'noopener noreferrer');
    assert.equal(link.textContent, '量化因子 ↗');
    assert.ok(link.title.includes(code));
  }
});

test('价格沿用轮询，股票集合按当前值更新；曾触发但当前消失就移除', () => {
  const ctx = context();
  ctx.state.stocks = [stock('A', ['buy'])];
  ready(ctx);
  ctx.renderNewSignals();
  ctx.state.stocks[0].change_pct = -1;
  ctx.state.stocks.unshift(stock('B', ['buy'], {last_signal_time:'2026-11-11 11:00:00'}));
  ready(ctx);
  ctx.renderNewSignals();
  const rows = ctx.el('new-signals-stocks').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[1].children[2].textContent, '-1.00%');
  assert.equal(rows[1].children[2].className, 'change down');
  ready(ctx, [ctx.state.stocks[0]]);
  ctx.renderNewSignals();
  assert.equal(ctx.el('new-signals-stocks').children.length, 1);
  assert.equal(ctx.state.stocks.length, 2);
});

test('先读交易日期，再批量比较正式收盘与实时值；不读取曾触发列表当基准', async () => {
  const calls = [];
  const ctx = context({ api: async url => {
    calls.push(url);
    return url.includes('/api/market/index/bars?') ? bars('2026-11-10')
      : response([stock('A', ['buy'])]);
  } });
  await ctx.loadNewSignalBaseline('2026-11-11');
  assert.equal(ctx.newSignalsComparison.status, 'ready');
  assert.equal(calls.length, 2);
  const query = new URL(calls[0]);
  assert.equal(query.origin, 'http://127.0.0.1:8000');
  assert.equal(query.searchParams.get('code'), '000001.SH');
  assert.equal(Number(query.searchParams.get('to')), Date.parse('2026-11-11T00:00:00Z') / 1000 - 1);
  const comparison = new URL(calls[1]);
  assert.equal(comparison.pathname, '/api/market/intraday-new-signals');
  assert.equal(comparison.searchParams.get('baseline_day'), '2026-11-10');
  assert.equal(comparison.searchParams.get('day'), '2026-11-11');
  assert.equal(comparison.searchParams.get('signals'), 'bottom,buy,sell');
});

test('昨日无命中日志仍可使用正式收盘；正式数据缺失时不把全表判新增', async () => {
  const ctx = context({ api: async url => url.includes('/api/market/index/bars?') ? bars('2026-11-10') : response() });
  ctx.state.available_signal_days = ['2026-11-11', '2026-11-09'];
  ctx.state.stocks = [stock('A', ['buy'])];
  await ctx.loadNewSignalBaseline('2026-11-11');
  assert.equal(ctx.newSignalsComparison.status, 'ready');
  ctx.api = async () => { throw new Error('缺少正式收盘数据'); };
  await ctx.loadNewSignalBaseline('2026-11-11');
  assert.equal(ctx.newSignalsComparison.status, 'error');
  assert.match(ctx.newSignalsComparison.error, /正式收盘/);
  assert.equal(ctx.el('new-signals-stocks').children.length, 0);
});

test('交易日数据落后于已知信号日期时阻止错误比较', async () => {
  const ctx = context({ api: async () => bars('2026-11-09') });
  await ctx.loadNewSignalBaseline('2026-11-11');
  assert.equal(ctx.newSignalsComparison.status, 'error');
  assert.match(ctx.newSignalsComparison.error, /尚未更新/);
});

test('历史请求失败或返回错误日期时显示错误且可重试', async () => {
  for (const broken of ['network', 'date', 'shape']) {
    const ctx = context({ api: async url => {
      if (url.includes('/api/market/index/bars?')) return bars('2026-11-10');
      if (broken === 'network') throw new Error('连接超时');
      return {...response(), baseline_day:broken === 'date' ? '2026-11-09' : '2026-11-10', stocks: broken === 'shape' ? null : []};
    } });
    await ctx.loadNewSignalBaseline('2026-11-11');
    assert.equal(ctx.newSignalsComparison.status, 'error');
    assert.equal(ctx.el('new-signals-retry').hidden, false);
    assert.equal(ctx.el('new-signals-stocks').children.length, 0);
  }
});

test('关闭、跨日、重开后，旧异步请求不覆盖新弹窗', async () => {
  for (const action of ['close', 'day', 'reopen', 'filter']) {
    let resolve;
    const ctx = context({ api: () => new Promise(done => { resolve = done; }) });
    const original = ctx.newSignalsComparison;
    const pending = ctx.loadNewSignalBaseline('2026-11-11');
    if (action === 'close') ctx.el('new-signals-dialog').open = false;
    if (action === 'day') ctx.state.trading_day = '2026-11-12';
    if (action === 'reopen') ctx.newSignalsRequest++;
    if (action === 'filter') ctx.newSignalsComparison = {...original,selectionKey:'buy'};
    resolve(bars('2026-11-10'));
    await pending;
    assert.equal(ctx.newSignalsComparison.status, 'loading');
  }
});

test('整个页面脚本可解析，新增按钮紧邻筛选且使用原生模态对话框', () => {
  for (const match of html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)) new vm.Script(match[1]);
  new vm.Script(core);
  assert.match(html, /<\/details>\s*<button id="new-signals-open"/);
  assert.match(html, /<dialog id="new-signals-dialog"/);
});

test('股票跳转在恢复浏览偏好后生效，保留周期和复权；无参数仍恢复原股票', () => {
  const bootStart = core.indexOf('window.ChartBoardBoot = async function ChartBoardBoot()');
  const start = core.indexOf('    restoreWatchlistState();', bootStart);
  const end = core.indexOf('    updateAdjustModeControlVisibility();', start);
  assert.ok(bootStart >= 0 && start > bootStart && end > start);
  for (const code of ['000026.SZ', '']) {
    for (const raw of [JSON.stringify({code:'600000.SH',interval:'1min',adjustMode:'none'}), null, '{invalid']) {
      const ctx = vm.createContext({
        PAGE_BOOT: {code, allowYkrsCurve:false}, currentCode:'301469.SZ', selectedWatchCode:'000950.SZ',
        watchlistCodes:['000950.SZ'], codeInput:{value:''}, currentInterval:'1day', currentAdjustMode:'forward_ratio',
        intervalSelect:{value:''}, adjustModeSelect:{value:''}, INTERVAL_CONFIG:{'1day':{},'1min':{}},
        VIEW_STORAGE_KEY:'view', localStorage:{getItem:() => raw},
        isYkrsCurveDeniedOnThisSurface:() => false, normalizeAdjustModeKey:value => value || 'forward_ratio',
        restoreWatchlistState:() => {}, runBackgroundTask:() => {}, installRightPanelModelOverlayHandlers:() => {},
      });
      vm.runInContext(coreFn('restoreViewState') + '\n' + core.slice(start, end), ctx);
      const expectedCode = code || (raw?.startsWith('{"') ? '600000.SH' : '000950.SZ');
      assert.equal(ctx.currentCode, expectedCode);
      assert.equal(ctx.codeInput.value, expectedCode);
      if (code) {
        assert.equal(ctx.selectedWatchCode, code);
        assert.ok(ctx.watchlistCodes.includes(code));
      }
      assert.equal(ctx.currentInterval, raw?.startsWith('{"') ? '1min' : '1day');
      assert.equal(ctx.currentAdjustMode, raw?.startsWith('{"') ? 'none' : 'forward_ratio');
    }
  }
});

test('异步自选股不覆盖链接股票或等待期间的手动切换，无参数行为不变', async () => {
  for (const [code, initial, switched, expected] of [
    ['000026.SZ','000026.SZ','', '000026.SZ'],
    ['000026.SZ','000026.SZ','600000.SH', '600000.SH'],
    ['', '301469.SZ','', '000950.SZ'],
  ]) {
    let resolveRemote;
    const cache = new Map();
    const ctx = vm.createContext({
      PAGE_BOOT:{code,allowYkrsCurve:false}, currentCode:initial, codeInput:{value:initial},
      watchlistCodes:[initial], selectedWatchCode:initial, WATCHLIST_STORAGE_KEY:'watchlist',
      shouldSyncWatchlistWithServer:() => true,
      fetchWatchlistFromServer:() => new Promise(resolve => {resolveRemote = resolve;}),
      localStorage:{setItem:(key,value) => cache.set(key,value)},
    });
    vm.runInContext(coreFn('hydrateWatchlistFromServer'), ctx);
    const pending = ctx.hydrateWatchlistFromServer();
    if (switched) ctx.currentCode = switched;
    resolveRemote({codes:['000950.SZ'],selected:'000950.SZ'});
    await pending;
    assert.equal(ctx.currentCode, expected);
    assert.equal(ctx.codeInput.value, expected);
    assert.equal(ctx.selectedWatchCode, expected);
    assert.ok(ctx.watchlistCodes.includes('000950.SZ'));
    assert.ok(ctx.watchlistCodes.includes(expected));
    assert.equal(JSON.parse(cache.get('watchlist')).selected, expected);
  }
});

test('主表按首次出现，弹窗按最近命中；重复命中只重排弹窗，同秒按代码固定', () => {
  const ctx = context();
  const stocks = [stock('B', ['buy'], {first_time:'2026-11-11 10:00:00', last_signal_time:'2026-11-11 15:00:00'}),
    stock('C', ['buy'], {first_time:'2026-11-11 11:00:00'}), stock('A', ['buy'], {first_time:'2026-11-11 11:00:00'})];
  const sorted = ctx.sortStocksByTime(stocks);
  assert.deepEqual(Array.from(sorted, s=>s.htsc_code), ['A','C','B']);
  assert.deepEqual(stocks.map(s=>s.htsc_code), ['B','C','A']);
  ctx.state.stocks = sorted;
  ready(ctx);
  ctx.renderNewSignals();
  assert.deepEqual(ctx.el('new-signals-stocks').children.map(row=>row.children[0].textContent), ['B','A','C']);
  assert.deepEqual(Array.from(ctx.state.stocks, s=>s.htsc_code), ['A','C','B']);
  ctx.state.stocks[0].last_signal_time = '2026-11-11 15:01:00';
  ctx.state.stocks[0].signals[0].last_time = '2026-11-11 15:01:00';
  ctx.renderNewSignals();
  assert.deepEqual(ctx.el('new-signals-stocks').children.map(row=>row.children[0].textContent), ['A','B','C']);
  assert.deepEqual(Array.from(ctx.state.stocks, s=>s.htsc_code), ['A','C','B']);
});

test('周末、长假及跨年按指数交易日期比较，不按自然日或信号日期', () => {
  const ctx = context();
  for (const [day, previous] of [['2026-11-11','2026-11-10'], ['2026-11-09','2026-11-06'],
    ['2026-10-08','2026-09-30'], ['2026-01-05','2025-12-31']]) {
    assert.equal(ctx.previousTradingDayFromBars(bars(previous, day).bars, day), previous);
  }
  assert.equal(ctx.previousTradingDayFromBars([], '2026-11-11'), '');
  assert.equal(ctx.previousTradingDayFromBars([{time:null,close:5},{time:NaN,close:5}, {time:1,close:0}], '2026-11-11'), '');
});

test('上证缺数据时尝试深证；两个数据源都失败时不伪造交易日期', async () => {
  const calls = [];
  const ctx = context({api: async url => { calls.push(url); return url.includes('000001.SH') ? {bars:[]} : bars('2026-11-10'); }});
  assert.equal(await ctx.readNewSignalTradingDay('2026-11-11'), '2026-11-10');
  assert.equal(calls.length, 2);
  ctx.api = async () => { throw new Error('行情 API 不可用'); };
  await assert.rejects(ctx.readNewSignalTradingDay('2026-11-11'), /无法读取上一交易日/);
});

test('指数 API 地址沿用项目 HTTP 8000、HTTPS 同源和显式配置', () => {
  const ctx = context();
  assert.equal(ctx.newSignalsMarketApiBase(), 'http://127.0.0.1:8000');
  ctx.location = {search:'',protocol:'https:',origin:'https://signals.example'};
  assert.equal(ctx.newSignalsMarketApiBase(), 'https://signals.example');
  ctx.location.search = '?api_base=https%3A%2F%2Fapi.example';
  assert.equal(ctx.newSignalsMarketApiBase(), 'https://api.example');
  ctx.location.search += '&api=https%3A%2F%2Fprimary.example&code=000001.SZ&day=2026-11-10';
  ctx.state.stocks = [stock('600000.SH', ['buy'])];
  ready(ctx);
  ctx.renderNewSignals();
  const destination = new URL(ctx.el('new-signals-stocks').children[0].children[7].children[0].href);
  assert.equal(destination.origin, 'https://signals.example');
  assert.equal(destination.searchParams.get('code'), '600000.SH');
  assert.equal(destination.searchParams.get('api'), 'https://primary.example');
  assert.equal(destination.searchParams.get('api_base'), 'https://api.example');
  assert.equal(destination.searchParams.has('day'), false);
});

test('今日轮询不固定旧日期，历史查看仍保留选择的日期', async () => {
  for (const historical of [false, true]) {
    const calls = [];
    const ctx = context({ busy: false, revision: 0, selectedDay: historical ? '2026-11-10' : '2026-11-11',
      setTimeout: () => 1, render: () => {}, showError: () => {}, api: async url => { calls.push(url); return {}; } });
    ctx.state.current_trading_day = '2026-11-11'; ctx.state.historical_view = historical;
    vm.runInContext(fn('poll'), ctx);
    await ctx.poll();
    assert.equal(calls[0], historical ? '/intraday-signals/status?day=2026-11-10' : '/intraday-signals/status');
  }
});

test('快速切换日期时丢弃迟到的旧响应，并使用外网兼容的同源接口', async () => {
  const pending = [], rendered = [];
  const ctx = context({ busy: false, revision: 0, selectedDay: '', calendarMonth: '', calendarOpen: true,
    availableSignalDays: new Set(['2026-11-09', '2026-11-10']), showError: () => {},
    render: data => rendered.push(data.trading_day), api: url => new Promise(resolve => pending.push({url, resolve})) });
  ctx.el('day-picker-toggle').setAttribute = () => {};
  vm.runInContext(fn('selectDay'), ctx);
  ctx.selectDay('2026-11-09'); ctx.selectDay('2026-11-10');
  pending[1].resolve({trading_day:'2026-11-10'});
  await new Promise(setImmediate);
  pending[0].resolve({trading_day:'2026-11-09'});
  await new Promise(setImmediate);
  assert.deepEqual(rendered, ['2026-11-10']);
  assert.deepEqual(pending.map(item=>item.url), ['/intraday-signals/status?day=2026-11-09', '/intraday-signals/status?day=2026-11-10']);
});
