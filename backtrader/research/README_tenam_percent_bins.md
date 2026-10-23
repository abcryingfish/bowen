# 每天10点按1个百分点分组：三种退出方式

独立复制 `tenam_near_zero_research.py` 后扩展，不导入或修改旧研究引擎，也不注册网页生产策略。仅只读 `D:/database` 行情及复权数据。

## 运行

在项目根目录使用 PowerShell，文件均为 UTF-8，CSV 为 UTF-8 BOM：

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -m pytest backtrader/research/test_tenam_percent_bins_research.py -q
.venv/Scripts/python.exe -u backtrader/research/tenam_percent_bins_research.py
.venv/Scripts/python.exe -u backtrader/research/validate_tenam_percent_bins_research.py
```

默认输出 `outputs/tenam_percent_bins_research_20260929`，默认请求 2019-01-01 至 2026-09-29，实际停止于已存在行情的最后交易日。最后交易日不新买，留给前一天持仓退出。只重画图可用 `--render-only`，重画后须再次运行核验脚本附加核验结果。已有账户目录不会被主入口覆盖。

## 策略和资金口径

- 10:00分钟收盘价相对除权调整昨收选股，10:01分钟开盘买入。
- 从 −10% 到 +10%，每1个百分点一组，共20组。左闭右开；最后一组含+10%。浮点收益先四舍五入至10位小数处理机器精度，未按行情界面显示百分比归组。恰好0%只属于0%～+1%。区间外股票不入选。
- 每个区间分别建立当天收盘、次日10点、次日收盘三个独立资金账户，共60个情景。无佣金、税费及滑点，使用小数证券份额，无融资。
- 当天收盘为T+0理论对照。当天收盘和次日10点账户初始资金1，每日用可用现金等权分配候选；次日10点先卖后买。
- 次日收盘账户由两份各0.5的初始资金组成，按市场交易日索引奇偶轮流买入，各自复利。每份资金每日尝试卖出所有到期持仓，收盘款只能在下一交易日使用。总净值相加，不平均每日收益，不每天将两份资金重新均分。
- 每份资金内已持有股票不重复买；两份资金可以持有同一股票的不同批次。买单失败的预分配资金留现金。受阻持仓占用资金时不假设仍能维持计划买入额。
- 买入缺分钟报价、零成交量或疑似封死涨停拒单；卖出缺报价、零成交量或疑似封死跌停延后至下一交易日的原定时点。最后仍卖不掉的持仓保留、以最后可得价格估值。
- 封板仅是分钟OHLC代理，历史ST和盘口不全。未模拟整手、容量、冲击、分红到账和税费。复权单位计算总回报近似。
- 样本缺失历史退市股票，存在明显幸存者偏差。60种设置的排序是样本内探索，不构成样本外检验。
- CAGR按实际自然日跨度计算，累计年化曲线满一年后显示。最大回撤按每天10:00、买入后、收盘三个估值点，非逐分钟回撤。

## 存储和效率

全市场价格快照经过生产源文件指纹核对后，从上一轮研究复制并核对每个Parquet的SHA256；否则重新提取。生产源不写入。

- `cache/`：价格、交易日历、复权事件、源指纹。
- `signals/band=*/year=*/month=*/merged.parquet`：互不重叠的股票日信号。
- `<scenario>/trades/sleeve=*/year=*/month=*/merged.parquet`：已完成交易，含初始分配资金、收到资金、原价、复权、时点、袖套编号等。
- `<scenario>/blocked_sells/`、`rejected_buys/`：相同袖套与年月分区。
- `<scenario>/daily_nav.parquet`、`intraday_nav.parquet`、`open_positions.json`：合并账户。
- `<scenario>/sleeve_*/daily_nav.parquet`：各份资金的逐日账户。
- `summary.csv`、`comparison.csv`、`yearly.csv`：60情景汇总、20区间对照、逐年收益。
- `return_curves.parquet`：日期、情景、净值、累计收益、累计年化。
- `report.html`：离线可用的交互式收益曲线及报告。
- `curves_same_close.png`、`curves_next_10.png`、`curves_next_close.png`：按卖出方式展示20个区间。
- `curves_by_bin.png`：每个区间分别对照三种退出。
- `annual_return_heatmap.png`：年化收益对比。

明细按月落盘并释放，持仓和资金跨月连续。已修复原复制代码固定绝对现金阈值的问题：极小净值下也使用相对阈值，避免极端亏损账户被人为停止并出现收益下限。

## 验证

24项单元测试覆盖边界、资金闭合、失败买卖、T+1、复权生效日、月间持仓、极小净值、两份资金轮动和次日收盘卖出时点。

独立核验脚本不调用账户引擎，从所有成交和未平仓份额重建60个情景全部逐日现金与持仓净值；逐份资金核对当天买入预算，不提前借用收盘卖出款。另以独立floor映射验证全部信号唯一归组，抽查原始分钟价格，核对生产复权参考价，复核曲线末值、脚本与快照指纹，并验证旧研究文件没有变化。
