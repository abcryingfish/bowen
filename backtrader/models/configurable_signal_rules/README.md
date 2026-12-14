# 可配置因子买卖规则（configurable_signal_rules）

- **用途**：首日按现金等权买入；之后根据前端传入的 **`buy_rules` / `sell_rules`**（因子中文名 + 阈值）与 **AND/OR** 组合成 `buy_signal`、`sell_signal`；同时合并 **MAC总 / KDJ信号 / OBV多头排列** 用于「总买入调整」与持仓满一年腰斩禁买等逻辑（与原先 `configurable_backtest.ConfigurableSignalStrategy` 一致）。
- **数据**：日线 `stock_basic_data_daily` + `signal_daily` 分区 parquet。
- **资金与手续费**：由 `settings.run_zxw_backtest` / `create_cerebro` 使用全局默认。

## 未知因子输入（R01，2026-11-18已接入并隔离验证）

条件区分满足、不满足、未知。OR有一个已知满足即成立，AND有一个已知不满足即不成立；其余依赖未知输入时保留未知。原始NULL/非有限输入不补0，真实0按原阈值判断；未配置规则是明确停用，不是未知。

只暂停无法确定的依赖动作，其他有效买卖条件和独立风控照常；不因NULL自动清仓，不跳过整只股票。相同因子只读取一次，但买入、卖出与辅助规则的列别名分别补齐。原有首日等权建仓不依赖这些因子，保持不变。

169项测试及10项subtests通过；未重跑生产历史回测、未改因子库或持久状态。决定、修复范围及边界见`outputs/r01_unknown_actions_20261118/R01_decisions.json`和`R01实施与验收.md`；R02最终按用户决定不新增用途拦截，V2继续生成保存供label使用，用户自行注意。
