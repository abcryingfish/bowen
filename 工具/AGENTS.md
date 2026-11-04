# Agent instructions — `工具/` (华泰 Insight + 本地 Parquet)

> 全仓库目录地图见 [`../AGENTS.md`](../AGENTS.md)。

## Scope

- Working directory context: `python_venv/工具/` (this folder).
- Default Python (Windows): `c:\Users\Administrator\Desktop\python_venv\.venv\Scripts\python.exe`
- Default data roots: under `D:\database\...` unless CLI `--base-dir` overrides.
- Before edits: assume Insight login may be required for live pulls; confirm `BASE_DIR` / `--base-dir` and stock universe source (API vs CSV vs notebook `BASE_PATH`) when behavior depends on them.

## Data roots (script → default path)

| Default path | Written by | Notes |
|--------------|------------|-------|
| `D:\database\stock_basic_data_daily` | `获得股票日频数据.py` | 日 K OHLCV；`time` + `htsc_code` |
| `D:\database\qmt_turnover_data` | `获得股票日频换手率.py` | QMT 日 K + Capital 计算换手率、总市值、流通市值和自由流通市值；股本按 `max(report_date, announce_date)` 生效 |
| `D:\database\qmt_company_data\table=factor_fundamental_valuation` | `qmt公司数据获取.py` | QMT 估值字段；与 market_equity 同属财报父目录 |
| `D:\database\stock_adj_daily_raw` | `qmt获得股票日频复权因子.py` | QMT 原始除权除息事件，按 `event_date` 年月分区 |
| `D:\database\stock_adj_daily` | `qmt获得股票日频复权因子.py` | 处理后的 `adj_factor_segments.parquet`、`wide_xdy` 宽表和 `adj_factor_daily` 长表 |
| `D:\database\stock_basic_data_mins` | `获得股票分钟级数据.py` | 1min K 线 |
| `D:\database\index_data_daily` | `获得指数日频数据.py` | 默认 000001.SH / 399001.SZ |
| `D:\database\index_data_daily` | `获得同花顺板块和成分股.py` | 同花顺 881/882/885/886 指数，代码后缀 `.THS`，并同步板块元数据和成分快照 |
| `D:\database\signal_daily` | `ZXW因子/ZXW策略技术因子生成.py` + `增量信号保存.py` | `factor=*/year=*/month=*/` |
| `D:\database\signal_daily\factor=*粉丝*` | `获得股票粉丝特征.py` | 东方财富每日粉丝特征四因子；股票池来自 `全市场股票代码/universe.parquet`；默认每 0.5 秒启动一只、8 线程并发 |
| `D:\database\signal_daily\factor=*趋势*` | `获得股票历史趋势排名.py` | 东方财富 `chart2wrap` 历史趋势排名；保存 7 个数值因子，默认每 0.5 秒启动一只、8 线程并发 |

## Shared partition layout (most daily scripts)

- Hive-style: `{base_dir}/year=YYYY/month=MM/{timestamp}_year_YYYY_month_MM.parquet`
- After run: rebuild `merged.parquet` per touched month; dedupe key **`htsc_code` + `time`** (keep last).
- Date column on disk: **`time`** (API `trading_day` mapped to day-truncated datetime).
- DuckDB read pattern: `read_parquet('{base}/year=*/month=*/merged.parquet', hive_partitioning=1, union_by_name=true)`

## QMT 复权数据四层结构

`qmt获得股票日频复权因子.py` 维护四层数据，默认起点为 `2010-01-01`：

| 层级 | 路径 | 作用 |
|------|------|------|
| raw 原始事件 | `D:\database\stock_adj_daily_raw\year=YYYY\month=MM\merged.parquet` | 保存 QMT `get_divid_factors` 原始除权除息事件，如 `event_date`、`interest`、`stockBonus`、`stockGift`、`allotNum`、`allotPrice`、`dr` |
| segments 分段 | `D:\database\stock_adj_daily\adj_factor_segments.parquet` | 将 raw 事件转换为 `htsc_code + begin_date + end_date + xdy` 连续区间 |
| wide_xdy 每日展开 | `D:\database\stock_adj_daily\wide_xdy\year=YYYY\month=MM\merged.parquet` | 将 segments 展开为按月宽表，列为日期，供 `ZXW因子/ZXW策略技术因子生成.py` 快速读取并做比例后复权 |
| adj_factor_daily 每日长表 | `D:\database\stock_adj_daily\adj_factor_daily\year=YYYY\month=MM\merged.parquet` | 将 segments 展开为 `htsc_code + time + adj_factor`，供生成器和风格组合快速连接 |

加工链路：`raw` → `adj_factor_segments.parquet` → `wide_xdy` + `adj_factor_daily`。
同一 `(htsc_code, begin_date)` 的分段冲突必须由本次 raw 转换结果覆盖旧值，包括倍率和结束日期；不得按结束日期取较长的旧分段。增量补入新事件后，旧末段必须缩短至下一事件生效日前一天。验收除四层倍率一致外，还需检查分段无重叠；历史 raw 更正后，要同步重建受影响股票的两种每日表示。回归测试：`.venv\Scripts\python.exe -m pytest 工具/test_qmt_adjustment_factors.py -q`。
删除或改复权起点时要四层同步：只删任一每日展开目录不够，`adj_factor_segments.parquet` 里早期分段仍可能在重建时重新展开到后续日期；如果要彻底改变起点，应先过滤 raw/segments，再重建两种每日表示。

当前本地口径已按 `2010-01-01` 起点处理：raw 与 `wide_xdy` 最小年份为 2010，segments 中 `begin_date < 2010-01-01` 的行应为 0。正常增量运行不会补回 2010 年前数据；只有手动传入类似 `--no-incremental --default-start 2004-01-01` 才会重新请求早期事件。

## Scripts (edit in place; preserve incremental + partition layout unless task says otherwise)

| Path | API / source | Purpose |
|------|----------------|---------|
| `获得股票日频数据.py` | QMT 沪深A股 + batch daily K | All-market daily OHLCV → `stock_basic_data_daily`; exports universe CSV with pinyin. |
| `获得股票日频换手率.py` | local QMT daily K + Capital | 本地计算 `turnover_rate = volume / circulating_capital * 100`、`total_market_val = close * total_capital`、`floating_market_val = close * circulating_capital`、`free_float_market_val = close * freeFloatCapital` → `qmt_turnover_data`；股本按 `max(report_date, announce_date)` 生效；`freeFloatCapital <= 0` 或大于流通股本时按缺失处理，并沿用上一条有效值。 |
| `qmt公司数据获取.py` | QMT company data + daily close | 财报下载后派生日频估值 → `qmt_company_data/table=factor_fundamental_valuation`. Saves: `htsc_code`, `exchange`, `time`, `pe`, `pettm`, `pb`, `pc`, `pcttm`, `ps`, `psttm`, `floating_market_val`, `total_market_val`. 公司脚本还下载原始财务三表、主要指标及 Capital（默认 tables=all）；这些是独立 table 分区。估值表不保存 `avg_vol_per_deal`、`avg_value_per_deal`。 |
| `qmt获得股票日频复权因子.py` | QMT `get_divid_factors` | Raw events → `stock_adj_daily_raw`; segments → `adj_factor_segments.parquet`; daily outputs → `wide_xdy` + `adj_factor_daily`. |
| `获得股票分钟级数据.py` | QMT 沪深A股 + 1m K | Serial 1 stock × 1 year; default `--max-year` 为当前年; → `stock_basic_data_mins`. |
| `获得指数日频数据.py` | QMT 1d K (one index per call) | Default indices 000001.SH / 399001.SZ → `index_data_daily`. |
| `获得同花顺板块和成分股.py` | 同花顺年度日线接口 + 客户端名称表 | 881/882/885/886 指数 → `index_data_daily`，并写板块元数据、来源成分和可分析成分快照。缺成分占位仅保留 raw，标记不 eligible；`本地市场ID`、`成分排序` 保持 nullable int64，空字符串转换为 null。验收按有效股票代码统计成分覆盖，不将占位算作已覆盖。 |
| `获得股票粉丝特征.py` | 东方财富股吧粉丝历史接口 | 本地股票池逐票抓取；只落新/老粉丝占比及其变化四项，按前端契约写入 `signal_daily/factor=*/year=*/month=*/merged.parquet`；`htsc_code + time` 去重。 |
| `获得股票历史趋势排名.py` | 东方财富股吧历史趋势接口 | `chart2wrap` 对应 `rank/history/year/{SH|SZ}{CODE}.js?type=0`；按股票池增量抓取，失败首轮后重试一次；默认以本地股票日线最新交易日作为完成目标，可用 `--target-date` 固定截止日、`--factor-ids` 只补指定字段。完成判断严格命中目标交易日，并同时检查当月 `merged.parquet` 与未合并 `part_*.parquet`，不能用未来日期记录代替目标日。 |
| `增量信号保存.py` | local `part_*.parquet` | Merge under `factor=*/year=*/month=*` → `merged.parquet`; dedupe `time + htsc_code`; **old value wins**. |
| `各类数据检查.ipynb` | DuckDB | Sanity checks over daily / liquidity / index / signal / adj paths. |

## 市场 PE 曲线导出

`生成市场PE曲线.py --output-dir <输出目录>` 只读现有估值表及股票日线，导出每日 `market_pe_daily.parquet`、PE 与 Earnings on Price 曲线 HTML/PNG 和 UTF-8 `口径与核验.json`；加 `--data-only` 可跳过离线图表，只导出 Parquet 和口径元数据。使用实际字段 `total_market_val`、`net_profit_parent_ttm`，不依赖上表历史字段名 `pettm`。市值加权平均 PE 为盈利股 `sum(M * (M/E))/sum(M)`；全市场 Earnings on Price（E/P）为 `sum(E)/sum(M)`，曲线包含亏损股，不绘制仅盈利股 E/P 曲线。缺失利润不填零，合计利润非正时 PE 留空。覆盖率仅针对本地沪深 A 股库，不保证历史退市股或北交所覆盖；2010 年 TTM 缺失、2011 年预热不完整，建议主要使用 2012 年起数据。量化模型页读取项目根 `outputs/market_earnings_yield_current/market_pe_daily.parquet`；刷新本地数据：`.venv\Scripts\python.exe 工具\生成市场PE曲线.py --output-dir outputs\market_earnings_yield_current --data-only`。验证：`.venv\Scripts\python.exe -m pytest 工具/test_market_pe_curve.py -q`。

## Downstream consumers (do not break paths silently)

融资手续费情景：`回测市场EP动态融资仓位.py` 与 `核对市场EP融资_Backtrader.py` 均支持 `--cost 0.0003`（单边0.03%）和 `--interest-rate 0.04`，默认保留历史0.1%以便复现。先生成同费率参照目录，再将其传入BT的 `--reference-dir`；BT入口检查费率、利率一致，图表与元数据记录实际参数。用户当前0.03%情景分别存入 `outputs/market_ep_dynamic_financing_cost003_20260923` 和 `outputs/market_ep_backtrader_cost003_20260923`；旧0.1%结果保留，滑点仍为0。

`核对市场EP融资_Backtrader.py` 是独立离线交叉验证入口，不新增网页策略注册。读取冻结的 `outputs/market_ep_margin_inputs_20260923/融资场景共同输入.parquet`（六目标已滞后一日），将隔夜/日内收益还原为合成证券开收盘价，使用已安装 Backtrader 的原生 `BackBroker` 开盘市价成交、手续费、小数份额及持仓估值；独立扩展只记借款、ACT/365利息和月度付息，不调用旧融资模拟器。`broker.getvalue()` 是含借款的总资产，须减借款及未付息后再计算净资产绩效。平均实际仓位统一为股票市值/自有净资产；订单数是合成篮子调整次数。保持原版2个百分点归一化漂移与超额度减仓假设，完整保留原市场代理的数据限制。默认输出 `outputs/market_ep_backtrader_compare_20260923`：逐日账户、原生成交、逐日差异Parquet、差异/指标JSON及HTML/PNG曲线；只与原结果比较，不覆盖。运行：`.venv\Scripts\python.exe 工具/核对市场EP融资_Backtrader.py`；手算边界验证：`.venv\Scripts\python.exe -m pytest 工具/test_market_ep_backtrader.py -q`。首次开盘用 `prenext_open` 覆盖确保执行，订单只能读取已滞后目标与当日开盘；不改变原生撮合。买单可临时多借1分钱避免浮点负现金拒单，成交后当日立即归还，不增加隔夜借款或利息。

`回测市场EP动态融资仓位.py` 是用户更正后的动态融资版本，独立复制融资研究工具，不覆盖原固定额度结果。初始净资产1,000万元、可借本金随扣费后净资产1:1变化，目标股票市值=2×目标仓位×净资产；为应付利息预留额度，开盘检查本金+应付息≤净资产。所有策略目标变化或实际仓位偏离目标达2个百分点时再平衡；超动态额度开盘减仓不受2%门槛限制，日内超额保留记录待下一开盘处理（非券商强平模拟）。收益/回撤基于自有净资产，实际借款ACT/365计息、月初结息，成交次数拆分初始/信号/漂移/额度收缩。输出 `outputs/market_ep_dynamic_financing_4pct_20260923`，利率默认4%，沿用有已知覆盖问题的历史收益代理，仅为条件估算。测试：`.venv\Scripts\python.exe -m pytest 工具/test_market_ep_dynamic_financing.py -q`。

`回测市场EP融资仓位.py --output-dir <目录> --interest-rate 0.04` 是独立融资情景估算，默认读取 `outputs/market_ep_margin_inputs_20260923/融资场景共同输入.parquet` 已滞后一日的6种目标及既有收益快照。初始自有资金1,000万元、授信固定1,000万元，目标基数为扣费后净资产加固定额度，利润复投但授信不扩大；按实际借款本金ACT/365计息、月初付息，期末未付息从净资产扣除。实际现金优先还本金，满额度且现金不足结息时卖出股票并计成交次数；净资产绩效不包含未用额度。未模拟券商强平、折算率和融资股票名单；130%只是开收盘担保比观察线。继承原收益代理覆盖缺陷，只能标为条件情景估算。测试：`.venv\Scripts\python.exe -m pytest 工具/test_market_ep_financing.py -q`。核验包括零额度重现原6策略、融资上限、逐日利息和账本守恒。

E/P仓位研究新增 `sine20`（20日平滑正弦）：先以20交易日简单均值平滑E/P（含当天、满20条才有效），再代入正弦函数并取2个百分点网格；不是平滑仓位。保留当天原始E/P≤4%/≥8%的50%/100%硬边界及次日开盘执行。输出 `outputs/market_ep_sine20_20260923`，图例和报告记录含建仓次数/后续调仓次数；新增顺序、预热、缺失、硬边界与滞后测试，原7种方案逐日结果不变。

E/P仓位研究新增 `sine`：当天原始E/P归一化 `x=clip((EP-0.04)/0.04,0,1)`，连续目标 `0.50+0.50*sin(pi*x/2)`，按2个百分点半格向上舍入，不做时间平滑。`--market-file <已核验市场代理收益与EP.parquet>` 可使用冻结收益快照；信号在完整E/P交易日历上预热及滞后一日，再与快照对齐，逐日检查前一交易日一致，防止截取快照后首日缺信号。正弦对照产出位于 `outputs/market_ep_sine_20260923`；与原v2目录的6种既有策略逐日结果完全一致。

`回测市场EP仓位.py --output-dir <输出目录>` 为独立 E/P 仓位研究工具：默认读取前述 E/P 导出、`qmt_turnover_data` 的开收盘及总市值、`adj_factor_daily`，比较原始线性、20/60日平滑、平方曲线、全仓及固定76%目标。原始 E/P≤4%/≥8% 时目标50%/100%，中间目标按2个百分点舍入；平滑不改变两端硬边界。前收盘信号次日开盘执行，分开计算旧仓隔夜和新仓日内收益，维护股票/现金漂移和真实调仓费用。2%是目标网格，不代表每笔成交金额≥2%；目标不变时不交易。默认单边10bp、现金0%，另给敏感性、分段及上证/深证价格指数对照。收益样本仅采用相邻交易日行情与两日有效复权因子，缺失不补1，并输出市值覆盖率；历史退市/停牌、底层股票重构成本及财报修订偏差未完整覆盖，结果仅是样本代理研究，不能标为完整全A可交易或严格无前视回测。验收：`.venv\Scripts\python.exe -m pytest 工具/test_market_ep_position.py -q`。本任务中间v1输出已废弃，以 `outputs/market_ep_position_v2_20260923` 为准。

- `ZXW因子/筹码结构因子.py` → reads turnover from `D:\database\qmt_turnover_data` (`DEFAULT_TURNOVER_BASE_DIR`).
- `ZXW因子/ZXW策略技术因子生成.py` → `TURNOVER_BASE_PATH` same as above.
- Renaming `qmt_turnover_data` or `qmt_company_data/table=factor_fundamental_valuation` requires `rg` over the whole repo and updates to generator constants and tests.
- The generator currently prefers `adj_factor_daily` and can fall back to `wide_xdy`. 当前 wide_xdy 是生效分段的单次 xdy，adj_factor_daily 是按事件日期累乘值；验收应分别对照 segments，不直接比较两表原值。不同事件即使乘数相同也必须分别参与累乘；无原始事件代码单列异常，不自动补 1。

## Dependencies

- Python: `polars`, `pandas`, `duckdb` (daily scripts use duckdb for scan/merge).
- Live market: 当前股票/指数/ETF/分钟主链路为 `xtquant` + 本机已连接的 QMT；历史脚本可能仍依赖 `insight_python`。
- Optional: `pypinyin` (日频 universe export in `获得股票日频数据.py`).

## Constraints (unless user explicitly overrides)

- Do not replace “stock pool must come from API” in `获得股票日频数据.py` / `获得股票日频换手率.py` / `qmt公司数据获取.py` without explicit user request.
- Minute script: 当前股票池来自 QMT `沪深A股` API；保留现有股票池和增量范围，不擅自改为固定 CSV 或旧 signal_daily 股票池。
- Keep merge semantics in `增量信号保存.py` unless user asks to change priority/key.
- `qmt_turnover_data` and `qmt_company_data/table=factor_fundamental_valuation` are separate QMT-derived stores; overlapping columns (e.g. market cap) may exist in both until user consolidates.

## CLI templates (replace paths)

```powershell
$py = c:\Users\Administrator\Desktop\python_venv\.venv\Scripts\python.exe

& $py 工具/获得股票日频数据.py --base-dir D:\database\stock_basic_data_daily
& $py 工具/获得股票日频换手率.py --base-dir D:\database\qmt_turnover_data
& $py 工具/qmt公司数据获取.py --base-dir D:\database\qmt_company_data
& $py 工具/qmt获得股票日频复权因子.py --final-base-dir D:\database\stock_adj_daily --raw-base-dir D:\database\stock_adj_daily_raw
& $py 工具/获得股票分钟级数据.py
& $py 工具/获得指数日频数据.py --base-dir D:\database\index_data_daily
& $py 工具/获得同花顺板块和成分股.py --base-dir D:\database\index_data_daily --sector-base-dir D:\database\sector_information
& $py 工具/获得股票粉丝特征.py --sleep-sec 0.5 --workers 8 --output-dir D:\database\signal_daily
& $py 工具/获得股票历史趋势排名.py --target-date 2026-08-31 --factor-ids history_rank_change history_rank_change_rank hot_rank_score daily_rank_change hourly_rank_change market_stock_count
& $py 工具/增量信号保存.py --base-dir D:\database\signal_daily --factor <FACTOR> --year <Y> --month <M>
```

Common flags (liquidity / valuation / daily OHLC): `--default-start 2010-01-01`, `--end` (default today), `--listing-state 上市交易`, `--sleep-sec`. `获得股票日频换手率.py` 统一历史口径时可显式使用 `--replace-existing-partitions`，日常增量不要启用。

## Task routing

### 盘中行情采集与网页双开关

`实时行情写入SQLite.py` 用 QMT 沪深 A 股 `get_full_tick` 每 3 秒写入当天 `D:/database/temp_today_data/market_cache_YYYY-MM-DD.sqlite`，快照仍按原 60 秒策略落盘。`实盘环境/实时因子/盘中信号网页服务.py` 提供独立采集与信号开关，规则见 `实盘环境/README.md`。采集独立于盘前状态，计算只在采集首次写入成功后允许开启；关闭计算不停止采集，关闭采集停止计算。

采集入口现在以 `<缓存名>.writer.lock` 系统文件锁避免同库多进程写入，不删除锁文件；退出时操作系统释放锁。`--stop-on-stdin` 使 stdin 收到 stop 或 EOF 时正常退出，`--ready-file` 在首次行情提交成功后写入进程 PID，默认手工运行不传这两个参数。循环中检查 15:05/跨日，退出会执行快照队列收尾。网页关闭管道即可停止；不能手删 SQLite WAL。采集字段/公式/股票池不改变。回归：`.venv\Scripts\python.exe -m pytest 工具/test_realtime_writer_lifecycle.py 实盘环境/test_intraday_signal_web.py -q`，测试数据与进程均隔离。

- Daily OHLCV / universe CSV / pinyin search → `获得股票日频数据.py`
- QMT turnover fields → `获得股票日频换手率.py`
- QMT PE/PB/ROE/revenue/market cap valuation → `qmt公司数据获取.py`
- Adj factors / segments / daily table / date semantics → `qmt获得股票日频复权因子.py`
- Minute range / signal pool / year cap → `获得股票分钟级数据.py`
- 上证/深证基准指数日 K → `获得指数日频数据.py`
- 同花顺板块指数、元数据和成分 → `获得同花顺板块和成分股.py`
- Factor part merge / paths → `增量信号保存.py`
- Read-only checks / SQL on parquet → `各类数据检查.ipynb`

## 可复制提示词（中文，粘贴给 Cursor / 其他助手）

把方括号里的内容换成你的具体需求即可。

**通用（先读再改）**

> 请先阅读 `工具/AGENTS.md` 和我要改的文件【路径】。只做最小必要修改，保持现有 argparse、分区目录结构和增量语义；不要改 Insight 登录流程除非我明确说。任务：【描述】。

**日频 OHLC `获得股票日频数据.py`**

> 打开 `工具/获得股票日频数据.py`。在「股票池仍只从 API 拉取」的前提下完成：【例如改 `--base-dir` 默认值、listing 日期区间、日 K 结束日、批大小、错误重试、universe 导出】。改完说明我该如何运行一条示例命令。

**QMT 换手率 `获得股票日频换手率.py`**

> 打开 `工具/获得股票日频换手率.py`。数据根目录默认 `D:\database\qmt_turnover_data`。换手率由本地 `stock_basic_data_daily.volume` 与 `qmt_company_data/table=Capital.circulating_capital` 计算得到。任务：【改字段、起始日、merged 重建】。不要再恢复 Insight `get_daily_basic` 逻辑。

**估值 `qmt公司数据获取.py`**

> 打开 `工具/qmt公司数据获取.py`。公司数据根目录为 `D:\database\qmt_company_data`，估值输出为其中 `table=factor_fundamental_valuation` 子目录；估值表保留约定列（见 AGENTS.md 表格），交易日存为 `time`。任务：【描述】。不要写入 `avg_vol_per_deal` / `avg_value_per_deal` 除非我明确要求。

**复权因子 `qmt获得股票日频复权因子.py`**

> 打开 `工具/qmt获得股票日频复权因子.py`。说明当前增量与「末段延长到 `--adj-end`」的行为，然后帮我：【例如用 `--codes` 跑单票、全量 `--no-incremental`、仅转换 `--convert-only`、仅保存原始事件 `--raw-only`、改日期区间】。不要悄悄改事件或分段合并语义。

**分钟线 `获得股票分钟级数据.py`**

> 打开 `工具/获得股票分钟级数据.py`。股票池来自 QMT 沪深A股，年份按当前增量窗口规划，串行 1 票×1 年，默认 `--max-year` 为当前年。任务：【改 `BASE_DIR`、结束年、请求间隔、merged 重建】。说明对本地 parquet 的影响。

**指数日频 `获得指数日频数据.py`**

> 打开 `工具/获得指数日频数据.py`。任务：【改默认指数列表、日期区间、`--base-dir`、增量逻辑】。

**因子合并 `增量信号保存.py`**

> 打开 `工具/增量信号保存.py`。我的因子根目录是【路径】，分区是 `factor=*/year=*/month=*`，需要处理【全部 | 指定 factor/year/month】。确认 `time + htsc_code` 合并时旧值优先是否符合预期；给出对应命令行；若需改合并规则请先列出影响再改。

**Notebook `各类数据检查.ipynb`**

> 打开 `工具/各类数据检查.ipynb`。在不大改单元结构下完成：【例如改 `BASE_PATH` / `TEMP_DATA_BASE_PATH`（liquidity）/ 加 DuckDB 检查、导出样本 CSV】。路径与对应写入脚本的分区一致。

**排错 / 运行失败**

> 我运行【脚本名 + 参数】时报错如下：【粘贴 traceback】。请结合 `工具/AGENTS.md` 里该脚本的职责与约束，定位是路径、登录、接口还是数据格式问题，给出最小修复或排查步骤。

## Output

- Prefer minimal diffs; match existing style and argparse patterns.
- Do not add secrets or commit `.env`; if unsure about data paths, state assumption in reply.
- After path renames under `D:\database\`, grep whole repo for old folder names before claiming done.

## 合并入口验收契约

`全量数据更新_合并入口.py` 支持 `--dry-run` 预览、`--check-only` 只读验收和 `--target-date YYYY-MM-DD` 固定验收交易日。后者只控制验收，不向子脚本透传下载范围；粉丝阶段需要使用 `--stock-fans-args="--target-date YYYY-MM-DD"` 固定下载目标。未指定目标日期时仍按股票日线水位对齐，不能据此宣称“今天已更新”。

验收只认正式 `merged.parquet`，不以未合并批次冒充完成。指定目标日会读取对应月/日分区，验证目标日实际存在、代码数量、空主键和重复键；不代替股票池覆盖和数值质量专项检查。只读验收仅扫描选中阶段及股票日线基准，不启动子进程。子阶段失败退出码为 1，落盘验收失败为 2，`--continue-on-error` 保留最终失败状态。子进程统一继承 UTF-8 和无缓冲日志环境。

当前粉丝脚本实际输出 4 个粉丝字段及 `history_rank` 共 5 个字段；趋势脚本输出 7 个字段，二者去重后为 11 个外部因子。粉丝入口按单个 `--target-date` 落盘，历史缺日需逐真实交易日执行。分钟脚本当前 `DEFAULT_MAX_YEAR = datetime.now().year`，下方历史操作记录中的 2025 年上限不再是当前默认值。

验证入口：`.venv\Scripts\python.exe -m pytest 工具/test_data_update_entry.py -q`。

`--report-dir D:\database\_update_logs` 可选保存 UTF-8 JSON 清单：每轮一个唯一 `run_*.json`，按阶段原子替换，并更新 `latest.json`。记录执行前的 running、阶段结束、未执行及中断状态，执行结果与验收结果分开保存；未指定该参数、dry-run 或 check-only 不写报告。`checks_passed` 只表示入口已有的水位/主键检查，不能代替专项验收。报告不记录命令参数或异常正文；只有启动失败自动分类为 launch_error，其他非零退出保留 unknown，需结合子脚本清单判断。尚无自动 resume、跨进程写锁或代码级重试。

“基础数据更新”应显式选择 `--only stock_daily,index_daily,ths_level1_index_daily,etf_daily,qmt_company,qmt_adj,stock_mins,turnover`。入口原有默认全阶段顺序保留，直接无参数运行仍包含粉丝；粉丝、技术因子和模型信号不能因“基础数据”请求而自动扩展执行。技能/代码审查中的示例命令不等于生产下载请求。

当前数据源补充（2026-09-14 核对代码）：股票日 K、普通指数、ETF、分钟均为 QMT；分钟股票池来自 QMT 沪深A股、默认最大年为当前年。公司脚本默认下载 Income/Balance/CashFlow/PershareIndex/Capital 后派生日频估值，`--base-dir` 应传父目录 `D:\database\qmt_company_data`，不要传已经带 table 分区的子目录。普通指数若有失败，在合并已成功分区后返回非零退出码。

## 增量更新运行记录

2026-08-24 已运行全量数据增量入口：

```powershell
C:\Users\Administrator\Desktop\python_venv\.venv\Scripts\python.exe 工具\全量数据更新_合并入口.py --python-exe C:\Users\Administrator\Desktop\python_venv\.venv\Scripts\python.exe --continue-on-error
```

本次股票日线、普通指数、同花顺板块日线、ETF、QMT 估值、QMT 复权、分钟线、换手率和股票粉丝特征均完成，主数据日期对齐到 `2026-08-24`。同花顺板块日线 513 个请求全部成功；粉丝特征本次 5/5 因子有数据。

股票日线有 31 只股票没有 `2026-08-24` 源端行情：
`000004.SZ`、`000016.SZ`、`000980.SZ`、`001338.SZ`、`002155.SZ`、`002808.SZ`、`002898.SZ`、`300029.SZ`、`300119.SZ`、`300334.SZ`、`300445.SZ`、`300549.SZ`、`300862.SZ`、`301117.SZ`、`302132.SZ`、`600193.SH`、`600421.SH`、`600599.SH`、`600608.SH`、`600636.SH`、`600696.SH`、`600984.SH`、`601138.SH`、`603032.SH`、`603418.SH`、`603860.SH`、`605056.SH`、`605081.SH`、`688231.SH`、`688646.SH`、`689009.SH`。

其中 `600984.SH` 已使用最多 5 次重试单独补拉，仍为空；这类代码应标记为停牌或源端无记录，不能用虚假 OHLCV 补齐。入口后续若增强自动补齐，应保留失败代码清单、按代码复跑，并将“接口错误”和“源端无数据”分开统计；完整性检查应按代码核验目标日期，不能只看全局最大日期。
