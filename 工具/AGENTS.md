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
| `获得同花顺板块和成分股.py` | 同花顺年度日线接口 + 客户端名称表 | 881/882/885/886 指数 → `index_data_daily`，并写板块元数据、来源成分和可分析成分快照。 |
| `获得股票粉丝特征.py` | 东方财富股吧粉丝历史接口 | 本地股票池逐票抓取；只落新/老粉丝占比及其变化四项，按前端契约写入 `signal_daily/factor=*/year=*/month=*/merged.parquet`；`htsc_code + time` 去重。 |
| `获得股票历史趋势排名.py` | 东方财富股吧历史趋势接口 | `chart2wrap` 对应 `rank/history/year/{SH|SZ}{CODE}.js?type=0`；按股票池增量抓取，失败首轮后重试一次；默认以本地股票日线最新交易日作为完成目标，可用 `--target-date` 固定截止日、`--factor-ids` 只补指定字段。完成判断严格命中目标交易日，并同时检查当月 `merged.parquet` 与未合并 `part_*.parquet`，不能用未来日期记录代替目标日。 |
| `增量信号保存.py` | local `part_*.parquet` | Merge under `factor=*/year=*/month=*` → `merged.parquet`; dedupe `time + htsc_code`; **old value wins**. |
| `各类数据检查.ipynb` | DuckDB | Sanity checks over daily / liquidity / index / signal / adj paths. |

## Downstream consumers (do not break paths silently)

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
