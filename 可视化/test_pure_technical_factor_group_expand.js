const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const source = fs.readFileSync(
    path.join(__dirname, "量化因子/board_quant.js"),
    "utf8",
);

assert.match(
    source,
    /function\s+isFactorGroupWithoutCore\s*\(/,
    "应明确识别没有核心因子的目录组",
);

assert.match(
    source,
    /function\s+toggleFactorSnapshotGroup\s*\(/,
    "组头和展开按钮应复用同一展开切换逻辑",
);

assert.match(
    source,
    /const\s+groupHeader\s*=\s*event\.target\.closest\("\.factor-group-header"\)/,
    "点击组头应能展开或收起因子组",
);

assert.match(
    source,
    /const\s+keepAsDirectoryEntry\s*=\s*isFactorGroupWithoutCore\(group\)/,
    "核心快照没有该组值时，纯技术组仍应保留为目录入口",
);

assert.match(
    source,
    /const\s+childNames\s*=\s*\(isUngrouped\s*\|\|\s*isDirectoryOnlyGroup\)[\s\S]{0,100}:\s*\[summaryCol,\s*\.\.\.group\.children\.filter\(\(c\)\s*=>\s*c\s*!==\s*summaryCol\)\]/,
    "组的核心因子应作为组内因子项渲染",
);

const snapshotRenderStart = source.indexOf("function renderFactorSnapshotToRightPanel(");
const snapshotRenderEnd = source.indexOf("\nfunction ", snapshotRenderStart + 1);
assert.notEqual(snapshotRenderStart, -1, "应存在因子快照渲染函数");
assert.notEqual(snapshotRenderEnd, -1, "应能定位因子快照渲染函数边界");
const snapshotRenderSource = source.slice(snapshotRenderStart, snapshotRenderEnd);
assert.match(
    snapshotRenderSource,
    /factor-group-title[^\n]*escapeHtml\(groupTitle\)/,
    "组标题应仅显示组名，不显示因子数值",
);
assert.doesNotMatch(
    snapshotRenderSource,
    /factor-group-summary-row factor-snapshot-item/,
    "组标题不应再承载因子值或因子选择行为",
);

console.log("纯技术因子组展开测试通过");
