# 模型有效性页面

## 入口与职责

- 正式入口：`http://127.0.0.1:8086/模型有效性/index.html`
- 兼容入口：`../模型有效性.html`
- 前端：`index.html`、`model_validity.js`、`model_validity.css`
- 查询服务：`../style_monitor_service.py`
- 更新任务：`../style_monitor_job_service.py`
- 组合实现：`../../backtrader/models/style_portfolio_monitor/`

页面用于比较个股风格模型高分腿、低分腿和组合曲线，并查看持仓与交易明细。它不是普通策略回测结果页，也不使用前端回测模型注册表。

## 主要 API

- `GET /api/style-monitor/summary`
- `GET /api/style-monitor/curves`
- `GET /api/style-monitor/positions`
- `GET /api/style-monitor/trades`

曲线和明细来自持久化风格组合账本。因子生成完成后的更新 hook、复权行情、调仓日期、目标股票数和高低分方向必须保持一致。

每日调用 `$daily-signal-incremental-update` 时，必须在普通因子完整落盘后更新该账本，并核验全部已注册模型（当前 12 个）的 `latest_date`、摘要 API 的 `as_of` 和页面“账本日期”均等于当次目标交易日，最近更新任务状态为成功。主生成器 hook 已执行时仍会通过更新任务入口再次做幂等验收；已到目标日会跳过，不重算历史。

## 修改检查

- 前端对账本摘要、曲线和明细请求排队，避免本机 DuckDB 并发打开冲突。切换周期或基准时使旧图表批次失效；切换模型、高低分腿或明细页签时忽略过期响应。
- 回归应覆盖快速切换周期后仍为 12 张卡片、慢持仓响应不覆盖最新选择、明细请求失败可见。页面内排队不能代替服务端跨页面/跨客户端并发保护。

- 不要在页面端重新计算组合收益或用图表点反推持仓。
- 修改模型 ID、显示名、账本 schema 或高低分腿语义时同步前端、服务、repository 和测试。
- 复权方式必须与因子生成器一致；缺失复权因子不能静默按 1.0 处理。
- 修改回看天数时验证 URL、API 参数和图表范围同步。
- 运行 `test_style_monitor_api.py`、`test_style_monitor_job_service.py` 和 `backtrader/tests/style_portfolio_monitor/`。
