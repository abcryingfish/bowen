# 10点买入−3%～0%和0%～+3%：零成本对照

用户指定两组信号，各运行收盘退出与次日10点退出，共四个独立账户。原上涨/下跌5%～7%策略和结果均保留。实现复制既有账户逻辑后独立修改，没有引用旧策略模块或建立公共模块。

## 执行

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -m pytest backtrader/research/test_tenam_near_zero_research.py -q
.venv/Scripts/python.exe backtrader/research/tenam_near_zero_research.py
.venv/Scripts/python.exe backtrader/research/validate_tenam_near_zero_research.py
```

输出`outputs/tenam_near_zero_research_20260929`。默认请求2019-01-01至2026-09-29，现有行情截止2026-09-24，最后信号日2026-09-23。缓存版本4，已验证源文件指纹后独立复制价格快照；两个新范围的信号统计重新计算。

## 固定口径

- 区间分别为[-0.03,0]和[0,0.03]，端点包含；0%信号进入两组，不将资金在两组间分配。浮点边界容差1e-10。
- 每日10:00分钟收盘相对除权调整后昨收筛选，10:01分钟开盘买入；10点成交量必须为正。
- 每组每日可用现金等权投入候选。未成交份额留现金，不事后重新分配；已有未卖出持仓不重复买。
- 佣金、印花税、过户费和滑点全部为0，允许小数份额。未模拟整手、市场容量和冲击。
- 收盘退出为T+0理论对照。次日10点退出按下一市场交易日，遇到卖出受阻则逐日同一时点重试。
- 涨停拒买/跌停延期依照已存在的分钟代理规则，缺少精确历史ST和逐笔盘口，不把代理撮合当作真实可成交保证。
- 原始除权事件日+1自然日生效，和生产处理约定一致；期末未平仓按最后可得价格估值。
- 原样本存在明显历史退市缺失与幸存者偏差，结果不是完整历史全市场回测。

## 分批存储和资源控制

新范围累计数百万条信号，四个账户交易数可达千万级。按月保存和释放已完成交易/受阻事件/信号，现金、未平仓持仓和逐日净值跨月连续，不重置本金。每月文件是完整该月数据，不导出巨大逐笔CSV。

- `signals/band=<band>/year=YYYY/month=MM/merged.parquet`
- `<scenario>/trades/year=YYYY/month=MM/merged.parquet`
- `<scenario>/blocked_sells/…`、`<scenario>/rejected_buys/…`
- `<scenario>/daily_nav.parquet`、`intraday_nav.parquet`、`open_positions.json`
- `summary.csv`、`yearly.csv`、`results.json`、`run_config.json`
- `zero_cost_return_curve.png`、`annualized_curve.parquet`、`report.html`、`report.md`

图上半是净值，下半是自2019年起累计计算的年化，满一年后显示；末值等于全期CAGR。年度表保留各年的实际收益，2026为部分年度。

## 验收

保留原账户边界/资金/除权/撮合测试，新增两组0%重叠及跨月清空明细后持仓连续测试。独立验证不调用账户类：从交易金额还原每日证券份额变动，累加成持仓矩阵，与按过去价格前向延续的收盘矩阵相乘，重建全部逐日净值；另核对现金流、信号范围、下一交易日索引、期末持仓、0%重叠、累计年化、100笔/200个原始分钟报价及生产复权参考价。

独立核验使用数值矩阵和DuckDB聚合，避免把千万条交易同时读入Python字典。旧研究关键文件有SHA256保留检查。
