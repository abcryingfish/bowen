# 10点按1个百分点分组买入：次日开盘与9:40退出

本研究直接复制 `tenam_percent_bins_research.py` 后独立扩展，不导入旧引擎，不修改生产行情或原研究结果。

## 运行

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -m pytest backtrader/research/test_tenam_bins_open_0940_research.py -q
.venv/Scripts/python.exe -u backtrader/research/tenam_bins_open_0940_research.py
.venv/Scripts/python.exe -u backtrader/research/validate_tenam_bins_open_0940_research.py
```

默认输出 `outputs/tenam_bins_open_0940_research_20260929`。`--extract-only`仅准备快照，`--render-only`仅从已有结果重画报告。重画后重新运行核验脚本附加核验结果。已有账户目录不会自动覆盖。

## 策略

- 买入时点保持原问题的 **10:00分钟收盘选股、10:01分钟开盘买入**。买入涨跌幅相对除权调整昨收，不使用上一轮“收盘跌幅−5%～−3%”信号。
- −10%至+10%，每1个百分点一组，左闭右开，最后一组包含+10%，共20组。端点前对收益四舍五入到10位小数以消除机器精度。
- 20组分别测试下一交易日开盘、下一交易日09:40退出，共40个新账户。各自初始净值1，无手续费、税费、滑点或融资，允许小数份额。
- 开盘卖价为规范日K开盘价，核对09:30分钟开盘和成交量，允许0.011元报价容差。开盘正好位于推定跌停价保守视为受阻，不引用该分钟稍后最高价证明开盘可成交。
- 09:40卖价为09:40分钟收盘价。该分钟无成交、缺报价或疑似封死跌停时，顺延到下一交易日09:40；不开启当天10:00补卖。
- 当天09:30或09:40已实现卖出款可用于10:01再次买入；未卖出持仓仍占用资金且不重复买入。同一交易日禁止卖出刚买的股票。
- 买入预算在检测10:01实际成交条件之前按可用现金等权确定；失败买单的资金留现金，不重新分配给成功订单。
- 最后交易日不新买；受阻未平仓保留并以最后可得价格估值。所有结果包含空仓日。
- 历史ST和盘口不全，成交可得性仅用分钟数据做代理。样本缺历史退市股票，存在幸存者偏差，未模拟整手、容量、冲击和真实分红到账税费。

## 与原结果比较

`comparison.csv`和报告并列新开盘、新09:40、原次日10:00的年化。原次日10:00直接引用 `outputs/tenam_percent_bins_research_20260929` 的已验证结果，不重写原账户。

全部账户使用同一源指纹、日期、买入信号与初始净值。新账户回撤按开盘、09:40、10:00、10:01、收盘五个估值点计算，原账户采样点较少；不可将两者回撤差异完全解释为卖点差异。主要比较年化、累计收益和净值曲线。

## 缓存与输出

先核对 `D:/database` 文件指纹，验证上一轮开盘缓存的每个SHA256，再复制其价格字段并补取09:40分钟。新缓存版本6，从上一轮快照的 `signal_return_1000` 恢复10点涨跌幅，保留 `close_signal_return` 供追溯。

- `cache/panel_*.parquet`：原行情、09:30、09:40、10:00、10:01和收盘快照；`t_close/t_high/t_low/t_volume` 为09:40分钟字段。
- `signals/band=*/year=*/month=*/merged.parquet`：每日互斥分组信号，与原20区间研究逐日指纹一致。
- `<scenario>/trades/sleeve=0/year=*/month=*/merged.parquet`：成交；相同分区的 `blocked_sells`、`rejected_buys` 保留失败原因。
- `<scenario>/daily_nav.parquet`、`intraday_nav.parquet`、`open_positions.json`：逐日、估值点、未平仓。
- `summary.csv`、`yearly.csv`：40个新情景的完整指标与逐年收益。
- `comparison.csv`：开盘、09:40、原10点对照和新增情景的单笔均值、回撤。
- `curves_next_open.png`、`curves_next_0940.png`：净值与累计年化曲线。
- `curves_by_bin.png`：20个区间各自对照三种卖点；`annual_return_heatmap.png`：年化对照。
- `report.html`：可离线缩放、筛选区间的交互曲线；`return_curves.parquet`：完整数值。

## 验证

31项测试包含原资金、复权和边界回归，以及新增开盘/09:40准确退出、T+1、缺失分钟、零成交、开盘价格不符、开盘封板、09:40受阻不改为10点卖、回款后10:01再投资。

独立核验脚本不调用账户引擎，从所有成交和未平仓份额重建40个账户逐日资金与净值，并检查原始价格、复权、信号唯一分组、与原研究逐日信号指纹一致、原10点年化对照、曲线末值和原文件未被改动。
