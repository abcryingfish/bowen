const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '结果展示/index.html'), 'utf8');
const start = source.indexOf('        function metricsSource(');
const end = source.indexOf('        function stableGroupDomId(', start);
assert.ok(start >= 0 && end > start);
const context = vm.createContext({});
vm.runInContext(source.slice(start, end), context);

function groupFor(values) {
    return context.buildDisplayGroups(values.map((value, index) => ({
        id: `run_${index}`,
        strategy_name: '夏普回归验证',
        mtime: 1789459200 + index,
        preview: { '夏普比率': value, '年化收益率 (%)': '0.0%' },
    })))[0];
}

// 真实故障：历史摘要中的零值必须参与平均，而非被当成坏数据。
const group = groupFor([0.11, 0, 0.11]);
assert.equal(group.shStats.usedCount, 3);
assert.equal(group.shStats.anomaly, false);
assert.ok(Math.abs(group.shStats.mean - 0.22 / 3) < 1e-12);
assert.equal(context.toDisplay(group.shStats.mean), '0.07');
assert.equal(group.retStats.mean, 0);
assert.equal(group.retStats.anomaly, false);
assert.equal(groupFor([0, -0, '0.00']).shStats.anomaly, false);
assert.equal(groupFor([-0.1, 0, 0.1]).shStats.mean, 0);

// 真正缺失或不可计算的指标仍需提示；不能因接纳零值而把空白当作零。
for (const invalid of [null, undefined, '', '  ', '%', '--', 'NaN', NaN, Infinity, -Infinity]) {
    const stats = groupFor([0, invalid, 0.3]).shStats;
    assert.equal(stats.anomaly, true);
    assert.equal(stats.usedCount, 2);
    assert.equal(stats.mean, 0.15);
}
const missing = groupFor([null, null]).shStats;
assert.ok(Number.isNaN(missing.mean));
assert.equal(missing.anomaly, true);
assert.equal(context.meanWithFlags([]).anomaly, true);

// 新回测完整精度参与汇总，最终显示时才舍入。
const precise = groupFor([0.001665266365627961, 0, 0.11]);
assert.ok(Math.abs(precise.shStats.mean - 0.111665266365627961 / 3) < 1e-12);
assert.equal(context.toDisplay(precise.shStats.mean), '0.04');
console.log('Backtest history metrics regression checks passed.');
