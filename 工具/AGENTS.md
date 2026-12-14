## 2026-12-07 日更行业和板块成分每日备份

- 同花顺日更提取到一级 881/882/885/886、二级 884 的板块清单及成分后，按北京时间实际抓取日期写入 `D:/database/sector_information/snapshot_archive/date=YYYY-MM-DD/ths.zip`。ZIP 包含两级板块清单及成分股长表，CSV 为 UTF-8 BOM。ZIP 完整写出后原子发布，成分映射缺失占位及来源字段随原始数据保留。
- ETF 日更刷新 QMT 分类时，按实际抓取日期写入 `D:/database/ETF_sector_members/snapshot_archive/date=YYYY-MM-DD/`，内含 `etf_universe.parquet` 和 `etf_sector_members.parquet`，整套写完再发布目录。
- 抓取得到的分类在行情下载前归档。每个来源每天保留首次成功发布的备份，同日重跑沿用这份备份，按日期长期留存。既有同花顺一级 Parquet 快照仍可从 `constituent_snapshots_raw` 及 `constituent_snapshots_eligible` 查找。申万二级研究导入目前为独立入口。

## 2026-12-02 逐证券增量索引

八个基础入口通过当前工作区正式脚本读取逐证券、逐独立表的末次已存时间索引，各表位于自身 _meta/security_watermark_v1_*.duckdb。按每只证券的日线次日、分钟下一分钟或原财务/复权口径续取。查询时核对 merged 分区清单；仅首次建库或源分区新增、替换时读取相应分区内容，删除分区后重新汇总其余摘要。入口正常结束后同步已使用的索引，中断重试时先与实际落盘分区同步。索引异常须定位受影响表，不可当成无历史请求全量。保留复权成功查询游标、筹码单次缓存续算和各因子真实历史窗口；输出及覆盖仍独立验收。收尾记录索引命中的表及读取的变化分区数。

## 2026-11-28 复权增量请求按实际生效日过滤

用户已批准`qmt获得股票日频复权因子.py`的最小日期过滤修复。`normalize_qmt_divid_frame`输出的raw `event_date`沿用既有UTC存储日期；请求区间过滤须使用与转换层一致的实际生效日（当前口径为`event_date + 1 day`），不能直接将raw日期与北京时间请求日期比较，否则会误删当日事件。原始存储格式、公式、逐证券追加及旧值保护不变。9股真实事件和日期边界候选验收见`outputs/daily_20261127/adjustment_filter_candidate_verification.json`。

本轮9股26日已漏事件及受影响种子另获定向修复授权；这不是以后自动回写历史的通用授权。27日四层已核对，旧因子值和NULL保持；修复记录、原冻结副本及种子证据在同目录。正常后续日更使用修正后的正式入口，不复用旧下载器。

## 2026-11-26晚 自由流通股本大小冲突使用最新源值

用户确认后续所有同类`freeFloatCapital > circulating_capital`源端冲突，不再置空；从2026-11-27新交易日起，`获得股票日频换手率.py::calculate_turnover_frame`使用截至该日已可得的QMT最新有限正数源值，按原公式计算自由流通市值及下游因子，并打印`free_float_capital_exceeds_circulating ... policy=use_latest_source_future_only`告警，包含证券、交易日、源生效日和两项股本值。既有有效日期排序、换手率分母和总/流通市值不改，不引用未来披露，不截断源值。

常规入口仍逐证券只追加未存日期，merged旧值/NULL优先；11月26日及以前保持原清洗语义，301656.SZ本轮已存NULL不回填。仅此大小冲突已获持续授权，无需每只股票重复询问；缺失、非正、非数、无穷等其他异常不在此放行范围。raw Capital保留真实来源，Parquet输出schema不增加列；告警随正常日更日志保存。44项回归含生效日期、未来披露、旧NULL及追加保护，见`outputs/free_float_source_policy_20261126/`。本次未重跑基础生产或改写已存历史。

## 2026-11-26 证券清单独立刷新与每日接入

用户允许先获取证券列表、每天刷新，暂不获取详细行情/财报。新增`更新证券清单.py`，只调用QMT分类刷新、分类代码列表和本地合约名称元数据；同花顺板块名称沿用客户端`stockname_48_0.txt`的GB18030解析，记录文件修改时间和SHA，不下载板块K线或逐板块成分。

统一入口增加`security_master`阶段。正常选择任一基础阶段时自动置于首步，旧定时任务的8阶段`--only`参数也会先刷新清单；只试列表用`.venv/Scripts/python.exe 工具/全量数据更新_合并入口.py --only security_master`。仅检查用相同选择加`--check-only`，仅展示后续日更命令用`--dry-run`，均不启动行情下载。明确历史修复可`--skip security_master`，普通日更不要跳过。

- 数据位于`D:/database/security_master/date=YYYY-MM-DD/run=<id>/securities.parquet`及UTF-8 BOM的`securities.csv`；快照读回通过后原子切换`latest.json`指针，旧快照保留。manifest含日期、分类型数量、文件SHA、清单差异、来源及批准配置SHA；按获取自然日验收，不冒称该日行情已完成。
- 行字段：`htsc_code/name/security_type/exchange/source_categories/is_current/factor_approved/factor_request_eligible/base_download_eligible/first_seen_at/last_seen_at/observed_at/source`。类型为stock、etf、index、ths_sector；`is_current`仅表示本轮来源有此代码，不是上市/停牌状态判断。
- `factor_approved`只映射现有`factor_production_scope.json`，不会新增批准股票或字段；`factor_request_eligible`另要求当前来源命中。保留历史批准股票的原资格，未命中当前来源时不直接删除或宣称退市。新证券仅登记分类，未批准的不初始化因子。`base_download_eligible`记录原默认下载范围：沪深股票、原ETF并集、2个默认指数及同花顺板块；北交所/更多普通指数仅入清单，不据此扩大下载。
- 初次创建不把全部代码标为“新上市”；后续added/absent只表示较上一版的来源集合变化。名称缺失保留NULL及`missing_name_codes`，不造名称、不影响已确认的代码/类型；失败或坏分类不覆盖上一版完整快照。
- 本次读取QMT及同花顺客户端得到8584个来源代码（沪深5225、北交所393、ETF1843、普通指数610、同花顺513），另保留15个批准历史股票，共8599行。原因子批准股票仍5240，当前可请求交集5225；35个ETF及15个历史股票没有名称，明确留缺。真实结果以`outputs/security_master_20261126/publication_verified.json`及本轮manifest为准。

本轮完成清单及每天刷新入口，未切换正式因子/粉丝/趋势排名的消费者，未修复那些入口原有的白名单缺失回退；不能把清单资格字段冒称为所有因子范围防护已自动化。未运行详细数据下载、因子或盘前。回归为`test_security_master.py`及`test_data_update_entry.py`。

## 2026-11-26 基础数据日更只追加、逐证券续取

用户接受漏掉旧报告期迟到披露或历史更正，要求仍获取最新数据、起点逐证券确定。正常日更不回拉重叠历史、不覆盖旧值或旧NULL、不补证券已存末日之前的内部缺口；旧股本修订自动回放等下方历史约定不再适用于日常更新。无历史证券仍用各入口原有初始起点，基础下载股票池不变，股票因子白名单不扩大。

- 股票/指数/ETF/同花顺日K：从各证券已存末日的下一自然日请求至固定目标日，按起点分组；分钟线从各证券末次时刻的下一分钟继续。已最新证券跳过，停牌不造行。
- 财报/Capital及QMT日频因子：按“证券＋table”独立规划；报告表用report_date，日频表用time。请求以表和起点分组，`--overlap-days`必须为0。报告期较旧的迟到披露/修订可能漏掉，这是用户已接受的取舍。
- 换手率/本地估值：在日K读取SQL中按各证券已存末日排除旧日期，只计算新日期；必要的本地股本/财报历史仍只读使用，公式不变。
- 正常merged合并保持旧行优先，包括旧NULL。接收端排除请求区间外数据；同花顺接口按年响应，只筛选并落盘所需新日期，不能宣称远端只返回新行。
- 复权按证券结合raw末次事件、已加工日表及成功查询游标续取；合法空事件响应只推进查询游标，不伪造事件/倍率。游标在`D:/database/stock_adj_daily_raw/_meta/incremental_checked_until.json`，schema为`{"schema_version":1,"checked_until":{"证券代码":"YYYY-MM-DD"}}`，原子保存。失败证券不推进查询、分段或日表水位，成功证券保存后以非零退出报告剩余失败。
- 复权raw旧事件与两种日表的旧值/NULL保持；分段保留旧倍率，仅成功查询证券的末段延伸并接上新事件。计算仍读取本地事件/分段上下文，不是所有加工都零历史读取。
- 有历史文件却无法读水位时停止相应下载，不能当作首次全量获取。`--no-incremental`、复权`--convert-only`、换手率`--replace-existing-partitions`等显式历史模式不用于普通日更；需要修复历史时另行限定范围。

实现涉及上述8个基础脚本。离线回归入口`test_append_only_incremental.py`覆盖逐证券/逐表起点、旧NULL、源响应越界、失败重试和复权空事件；连同既有相关回归131项通过，两个日更技能校验通过，回执见项目`outputs/basic_append_only_20261126/verification.json`及`junit.xml`。本次未执行生产下载、因子或盘前；V2原有未来确认、模型及热缓存提交规则未改。

## 2026-11-20 修正输入与V6缓存正式迁移（历史记录，服从顶部最新规则）

用户已明确授权将V6计算所用隔离修正输入迁入正式库，并在新缓存验收后删除旧版本。本次400个基础分区已三方合并，保留19日新增记录；AMA 7513标的、筹码5240股及板块513代码的日更缓存到18日，与已发布因子衔接。盘前主SQLite与洪底窗口5240股已按修正历史完整重建为V6，截止19日、20日使用，逐股价格及筹码续算验收通过。旧日更缓存和本次回滚副本已清理，两份实际V5历史盘前输入转为历史证据，不再参与运行状态选择。新库来源用input_sources及migration_provenance记录，不沿用旧的preserve_verified_live_seed标记。

详见`outputs/v6_input_cache_migration_20261120/迁移验收报告.md`（相对项目根）及逐项receipt。此次不推进正式因子/V2/模型到19日，不改变已有NULL例外、真实覆盖率或2026-04-30及以前因子冻结规则。后续修正历史输入时，必须同步核验受影响递归缓存及来源指纹，不能只发布新因子而继续沿用不同输入的旧状态。缓存重建并不等于当日实际盘中证据；实盘启用继续使用正式QMT认证流程。

迁移验收发现盘前compute_prior_states_wide的市场空日期矩阵仍可能影响前四日依赖；已改为调用既有V6 evaluate_close_price_scenarios，逐股压紧真实K线，不改公式或阈值。47项针对性测试通过，真实批量计算耗时未变慢；本次候选前四日依赖已重新计算。旧非法复权回退测试已按既有D17改为保留未知，生产复权实现未改变。

## 2026-11-19 最终发布状态（覆盖下方较早阶段记录）

本次880因子分段库已正式落盘并验收：2026-04-30及以前恢复切库前完整旧库后冻结；2026-05-01～11-18发布V6技术链路及其他已确认规则结果。用户已授权同类必要字段缺失、历史不足、定义条件不满足等直接保留NULL，不再逐类询问；保留定位和真实覆盖率，接受NULL不代表原因全部查明。

完整证据与后续输入衔接说明见`outputs/v6_full_library_boundary_20261119/落库完成报告.md`及同目录`publication_final_verified.json`。正式基础输入未被隔离修正覆盖，盘前/筹码/AMA状态和运行服务未替换；因子数据水位与缓存水位分开核验。后续不得因最新文件已落库而直接认定旧缓存适配新历史输入。下方“尚未发布/待确认/正在补算”仅为此前阶段留痕，不再表示本次当前状态。

# Agent instructions — `工具/` (QMT/xtquant、同花顺与本地 Parquet)

## 2026-11-20 同花顺财务分区日期精度兼容

`获得同花顺板块和成分股.py::load_fundamental_features` 读取的历史估值分区可能同时含 ns/us 时间戳；最新分区的 schema 不能直接强制套用全部旧分区。三个被转换为日历日期的时间字段在扫描 schema 中明确用 us，并允许 ns 向下兼容读取；不改变日期、财务数值、截止日或评分规则，也不重写源分区。回归 `test_ths_fundamental_datetime_units.py` 覆盖两种分区精度顺序、同比计算和未来公告排除，2项通过。此次同花顺日线42项HTTP失败经两轮定向重取补齐；研究快照恢复结果及完整日更是否完成，以 `../outputs/daily_20261120/` 的最终验收为准。

> 全仓库目录地图见 [`../AGENTS.md`](../AGENTS.md)。

## Scope

- Working directory context: `python_venv/工具/` (this folder).
- Default Python (Windows): `c:\Users\Administrator\Desktop\python_venv\.venv\Scripts\python.exe`
- Default data roots: under `D:\database\...` unless CLI `--base-dir` overrides.
- Current daily market-data routes use `xtquant` with the connected QMT client; THS sector data has its own source path. Before edits, confirm the script's actual source, `BASE_DIR` / `--base-dir`, and stock universe source (API vs CSV vs notebook `BASE_PATH`).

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

### 收盘信号定向修复

`修复盘后收盘信号.py --date YYYY-MM-DD --output-dir <隔离目录>` 只重算九项实盘信号
及正式 MAC bundle。用当日盘前版本和本地 OHLCV 重算，读取盘中收盘快照仅作核验。
默认不发布；`--publish` 先验证全部候选分区、主键、目标日覆盖和非目标数据未变化，
再备份并逐文件原子替换。发生发布异常回滚已写分区。报告和备份均在 output-dir。
它不更新全局水位/manifest，也不改动全局筹码、AMA、盘前状态。没有可核验的真实
收盘快照或尚有差异时禁止发布，不能把盘中较早时刻的分量当作收盘值。

- Hive-style: `{base_dir}/year=YYYY/month=MM/{timestamp}_year_YYYY_month_MM.parquet`
- After run: rebuild `merged.parquet` per touched month; key **`htsc_code` + `time`**. Normal base-data updates retain existing rows, including NULL; keep-last deduplication applies only within newly fetched rows, not to overwriting stored dates.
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
公告核验例外（2026-11-19用户批准）：`复权公告修正.json`登记000796.SZ/2023-12-20及002647.SZ/2025-03-13，技术价格单次倍率分别为4.08/3.93、5.96/5.25。raw原始事件不覆盖；转换副本按“股票＋正式生效日”应用核验值，再生成其余三层。核验时应比较“raw经已批准修正后的值”与segments，不能把raw与加工层的这两处差异误报为损坏。供应商值如既非登记旧值、亦非公告值（按该来源已保存精度比较），停止对应转换并核查新修订；不能静默压过新来源冲突。配置缺失/损坏不允许悄悄恢复旧倍率。

现金分红精度补充（2026-11-19用户批准）：000882.SZ/2020-07-17与2021-07-16仅这两次普通现金事件，分别按2.04/(2.04-0.005)、1.73/(1.73-0.003)计算技术价格倍率，保留中间小数。配置使用`reference_kind=cash_dividend_theoretical_unrounded`与`calculated_reference_price`，明确它是按公告现金推算的理论价，不伪称公告直接报价；金额使用Decimal做减法和比值，存储仍Float64。raw保留，下载转换和盘中核验分别实现相同规则，不引入共用业务模块。现金/送股/转增/配股/股改条款与已批准事件不符或缺失时停止对应股票核验，即使dr仍为1也不能掩盖新冲突。其余股票和事件不应用这一现金规则。

普通增量、`--convert-only`和历史raw重建均经过该转换规则，后续下载不会撤销已批准修正。其余事件不变；不能将总股本转增量当成原股东获配数量。2026-04-30及以前因子不回写、已核验筹码状态仍按D13先隔离比较后确认替换。当前生产加工层截至2026-11-18已定向修正；来源和备份见`../outputs/d31_announcement_fix_20261119/`。定向回归：`工具/test_announcement_adjustment_corrections.py`；盘中本地核验及QMT认证分别读取同一公告记录，见`实盘环境/test_announcement_adjustment_binding.py`。

正常日更保留同一 `(htsc_code, begin_date)` 的既有倍率，新事件只接到已覆盖区间之后，并相应延伸旧末段至新事件前一天；无新事件则延伸成功查询证券的末段到目标日。仅明确授权的历史转换修复（如`--convert-only`）沿用新raw转换结果覆盖同事件倍率/结束日期的旧修复语义，并同步两种每日表示。两种模式都检查分段无重叠；日常不得借修复模式回改历史。回归测试：`.venv\Scripts\python.exe -m pytest 工具/test_qmt_adjustment_factors.py 工具/test_append_only_incremental.py -q`。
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
- Live market: 当前股票/指数/ETF/分钟主链路为 `xtquant` + 本机已连接的 QMT；同花顺板块数据由对应工具入口单独更新。`数据测试/` 中的旧联调脚本属于历史实验入口。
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

> 请先阅读 `工具/AGENTS.md` 和我要改的文件【路径】。只做最小必要修改，保持现有 argparse、分区目录结构和增量语义；不要擅自更换脚本当前使用的数据源或认证入口。任务：【描述】。

**日频 OHLC `获得股票日频数据.py`**

> 打开 `工具/获得股票日频数据.py`。在「股票池仍只从 API 拉取」的前提下完成：【例如改 `--base-dir` 默认值、listing 日期区间、日 K 结束日、批大小、错误重试、universe 导出】。改完说明我该如何运行一条示例命令。

**QMT 换手率 `获得股票日频换手率.py`**

> 打开 `工具/获得股票日频换手率.py`。数据根目录默认 `D:\database\qmt_turnover_data`。换手率由本地 `stock_basic_data_daily.volume` 与 `qmt_company_data/table=Capital.circulating_capital` 计算得到。任务：【改字段、起始日、merged 重建】。保持当前 QMT Capital 与本地日 K 的计算链路。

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

## 历史因子定向修复

2026-11-15本轮最终报告：`outputs/history_factor_repair_20261115/历史因子修复验收报告.md`；
只读复核脚本：`temp/finalize_history_repair_20261115.py snapshots` / `validate`。
正式库20,551个不同月分区已验收，22,628个旧分区版本备份全部保留，用户未授权删除。
`发布批次与回滚顺序.csv`按实际发布顺序排列；其中收盘11日先于9、10日发布，不能按交易日
大小推断回滚顺序。完整回滚按清单逆序并逐层核对哈希，后来已有生产写入时停止整分区回滚。

`核验并修复历史因子.py` 只消费已经核验的逐行差异，不自行将所有重算差异判为错误。
差异Parquet必须包含 `factor, htsc_code, time, old_value, new_value, reason, evidence`；
确需新增缺失主键时还须显式标记 `old_present=False` 且旧值为空。

- 默认仅准备候选；`--publish` 才发布。先按主键核对旧值和存储类型，再逐分区
  证明未修改行精确不变，并读回验证Arrow schema与metadata。
- 全部受影响旧分区先完整备份到正式因子库之外，并校验SHA256，再原子替换正式分区。
  本轮备份根为 `D:\database\signal_daily_repair_backups`，用户验收前不得删除。
  同一分区分阶段修复的备份构成回滚链，回滚必须按发布顺序逆序操作。
- 清单记录原件、候选、备份哈希和替换数量；恢复依据实际文件哈希，不能只看状态字段。
  每50个替换保存进度，避免每个分区都重写整份大型清单；最终仍逐文件验收。
- 已有输出目录恢复时检查全部差异源哈希及文件集合；补丁变化或增加时使用新的输出
  目录重新准备，不能复用旧manifest后静默漏处理新增补丁。
- 不修改全量watermark、manifest、筹码/AMA全局种子、盘前主SQLite；不训练或刷新模型。
  历史无真实盘中快照时必须有用户授权，记录“历史原始输入重构、缺真实快照复验”。
- 验证：`.venv/Scripts/python.exe -m pytest 工具/test_history_factor_repair.py -q`。
  本轮差异、候选及发布清单位于 `outputs/history_factor_repair_20261115/`。

## 每日数据异常主动核查（2026-11-18用户确认）

日常更新先读 [`../docs/每日数据更新异常核查与修复规范.md`](../docs/每日数据更新异常核查与修复规范.md)。发现本地缺K线、派生缺行、正成交量零价格、股本时点倒退或字段矛盾时，主动对照原始缓存、官方公告/成交证据，并按需定向再获取。事实明确且不改变业务口径的修复可隔离验证、备份后逐键发布；证据冲突或涉及业务口径/受保护状态则携带具体样本交用户决定。2026-11-19用户补充：更新正常时个别股票整日无K线，按D30默认未交易口径逐股跳过，不要求每条先查停牌；已知源端有行情而本地漏存、字段冲突仍需核查。不能仅凭最大日期或退出0验收；上游补齐要传递实际受影响日期给下游补算。

本规范不代表现有脚本已自动实现这些检查。2026-04-30及以前因子不回写；历史修订影响已核验筹码状态时按D13先候选比较、用户确认后替换。D16已确认：输入缺口核实补齐后，从缺口前最后可信状态隔离重放至当前并核验；无可信状态则用历史原始数据内部预热，仍遵守D13替换审批和历史因子保护，不直接重置生产状态。下面历史运行记录只描述当时批次，不能覆盖上述现行规则。

D17补充（2026-11-18用户确认，优先于上述一般自行修复条款）：发现本应生成结果或必要输入为空时，保留NULL和股票/日期/字段/因子/文件主键位置、原因证据，真实0保留；必须主动告知用户并询问处置，不能仅记日志或自认为原因明确就修复、忽略。允许先定向重取/只读核查/隔离候选，正式处置遵循用户对该问题及范围的决定；同类可汇总，既有明确授权持续有效。等待时保留待确认清单，不把未知当0，不将整批标为全量验收通过。详见上述日更规范D17节；规则已落文档不代表目标对话收到或生产脚本已实现自动询问。

D20补充（2026-11-18已确认）：按本次指定范围逐因子、逐目标日计算有效标的数/应有标的数，每个因子达到90%（含）才算该因子数据覆盖达标，不能跨因子平均。真实0有效，NULL/缺行/非法值不算有效；200股测试不拿全市场作分母，适用范围按D18/D19核定，不因漏项缩小范围。各因子各日期分别达标后可完成本次任务，缺项仍标位置/原因并按D17询问；用户确认无法处理的例外可以关闭待办，但不得提高真实覆盖率或把未达标写成达标。子集不能冒充全市场完成或推进无关水位，详见日更规范D20节；本次只更新文档。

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

## D27外部人气排名以最新结果为准（2026-11-18已确认）

用户认为这些外部人气/排名因子目前只需大致参考，允许前后变化；同股票、同日期的新旧值冲突采用最新获取的结果，不逐笔交用户确认。适用于本次讨论的趋势排名和粉丝入口所维护的11个去重外部字段，不扩展到其他技术因子或已核验筹码状态。2026-04-30及以前因子仍禁止新增、回写；之后的已存外部结果可被后续正常获取结果覆盖。

两个入口原有keep-last已符合最新优先，现增加写入截止日保护；粉丝旧part合并入口也保护旧月份，先去重保留最后输入再排序，避免同键排序打乱取最新的次序。未知值仍保留NULL并遵守D17，真实0保留；用户接受数值变化不等于接受损坏或获取失败被补0。无需为正常数值变动增加逐条审批或完整快照体系，保留现有审计资料与运行日志即可。

“获取时点不同”是可能原因，本次缺两次API原始响应，没有把它写成已经查明的事实；已按用户决定不再将此差异作为阻断日更的待办。只修正代码并在临时目录验证，未发起下载、重算生产存量或替换状态。35项测试通过，含10项本次覆盖/截止日回归和25项更新入口回归。证据见`../outputs/d27_external_latest_20261118/D27处理与验收.md`及`D27_decisions.json`。

## D29 TTM来源按公告事件处理（2026-11-18用户确认）

`qmt公司数据获取.py`的`_add_ttm_values`统一接受营收/利润字段映射并一次处理：逐股按公告事件建立当时已知的报告版本，非年报仍为本期累计＋上年年报－上年同期，年报仍直接取全年值。不得先取全输入最终版后倒灌；旧依赖更正须更新当前TTM，但当前报告期不倒退。不相关旧报告更新不替换当前报告，NULL不补0，真实0保留。

派生估值表新增`income_ttm_asof_date`（日期级依赖更新事件，nullable timestamp），按该日期ASOF；`income_report_date`与`income_announce_date`仍保留所选当前报告原始语义。原始Income记录不改写。板块端用报告公告日和该事件日较晚者决定可得下界，仅日期时下一实际交易日纳入；PB、ROE、股本和市值定义不变。旧表无新列仍可读取，但不能冒充已用新来源重算。精确时刻证据须覆盖整套TTM依赖。

本轮仅代码及隔离验收，未运行下载或生产估值/因子发布、未替换缓存。历史原始数据可只读预热，2026-04-30及以前已存因子不得回写。后续日更必须说明派生表是否已更新，不能把代码修复等同于存量已修复；板块v3/v4缓存须按v5规则隔离重建核验后再发布。56项回归通过，真实影响33股2364个股票日期，范围/限制及证据见`../outputs/d29_sector_report_versions_20261118/D29_TTM来源修复与隔离验收.md`。完整旧版本缺失不可补造，其他消费者和真实板块差异仍需单独核验。


## 2026-11-19 新增确认与隔离修复

- 停牌一律按空行；已核实002062.SZ的2021-05-24占位在计算轴排除，原始证据保留。对应新日期134天筹码空值已在隔离复算恢复。
- 165条零价、24条漏K线、36条关联换手率、189条估值已形成QMT缓存核验候选；19股8850项V6独立入口比较一致。
- 股本仅使用观察日已知且已生效的最新时点；旧时点晚披露不覆盖新时点，同期更正仍可更新。换手率和估值读取已修复，21项回归通过，另补同生效日冲突测试通过。全输入影响正隔离重算。
- 001389.SZ的2026-11-07自由流通股本大于流通股本；用户明确相关NULL保留待核查，其他因子继续。
- 盘后V6导入明确使用实盘模块，避免同名历史模块污染；回归测试进行中。
- 截至本记录仍未发布旧库恢复或新区因子，正式盘前/筹码/AMA状态未替换。
- 发现财务隔离路径替换未识别混合斜杠，实际写入主隔离候选而非financial_candidate。不同分支字段不重叠、生产目录未写入；已修正运行器未来路径匹配，验收以实际主隔离目录为准。


## 申万二级行业独立选股（2026-11-27）

`申万二级行业选股.py`只读用户给定分类 XLSX 与本地 QMT Income/CashFlow/Balance/估值表，输出逐行业选股、全量剔除明细、行业汇总 UTF-8 BOM CSV 及运行口径JSON。配置为`申万二级行业选股配置.json`，使用与项目成长因子相同的扣非源字段，但独立实现，不引用或修改生产因子。整体法行业PE包含亏损股，成分输入不完整时暂缓该行业；三年现金流默认前三个完整年度，负基数策略、PB/PS、门槛/比例及负债豁免有明确配置。说明见`申万二级行业选股说明.md`，回归`test_sw2_stock_screen.py`。不自动下载、补历史、扩因子范围或下单。
# 2026-11-28 复权查询按北京时间生效日过滤

`qmt获得股票日频复权因子.py::fetch_qmt_divid_factors` 将 QMT 毫秒事件转换并存储为 UTC 日历日期的 `event_date`；事件转换层再加一天作为北京时间 `begin_date`。对请求日期范围的过滤也必须使用 `event_date + 1 day`，不能拿原始 UTC 日期直接与北京时间请求日比较，否则会漏掉请求日当天生效的除权事件。修复仅改变请求响应过滤，不改变原始事件存储格式、历史查询起点或分段公式。边界测试见 `test_qmt_adjustment_effective_date_filter.py`；2026-11-26的9股及2026-11-27的17股真实QMT事件逐值匹配各自冻结证据，记录在`../outputs/daily_20261127/`。

