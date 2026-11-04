# 可视化目录说明

本目录是本地量化看板、回测结果页、组合图表页和相关 HTTP API 的入口目录。

日常使用时，优先通过批处理脚本启动服务：

```powershell
可视化\start_all.bat
```

启动后默认访问：

```text
http://127.0.0.1:8086/量化因子/index.html
```

如果只启动 Web 静态服务或 API 服务，可分别使用：

```powershell
可视化\start_web_server.bat
可视化\start_api_server.bat
```

---

## 一句话

真正页面现在放在各自文件夹里的 `index.html`；目录根部的若干 `.html` 文件主要是兼容旧链接的跳转壳。

例如：

```text
量化因子.html  ->  量化因子/index.html
形态面.html    ->  形态面/index.html
舆情面.html    ->  舆情面/index.html
基本面.html    ->  基本面/index.html
实盘面.html    ->  实盘面/index.html
结果展示.html  ->  结果展示/index.html
result.html    ->  组合结果/index.html
index.html     ->  组合图表/index.html
```

这些根部 `.html` 文件不要轻易删除，因为浏览器收藏、旧文档、外部脚本或历史链接可能还在访问它们。

---

## 推荐入口

回测进度（2026-09-30）：全部12个网页模型的主策略与基准均接入读取加速。弹窗新增执行耗时、
本阶段耗时、排队耗时、主策略/基准当前回测日期、已完成交易日数及可展开的分阶段耗时。
日期每秒节流上报；读取/预载阶段没有虚构的回测日期。Optuna逐trial透传日期及阶段。
完成任务在汇总文件旁新增 `runtime_<run_tag>.json`，任务接口 `saved_paths.runtime` 提供路径。
计时字段由 `/api/backtest/jobs?id=...` 返回；终态计时冻结，历史记录不补造。
部署需重启空闲的API进程并刷新页面，三个引用页面已更新共享JS缓存版本。
因子必填校验按目录的 `uses_frontend_buy_sell_rules` 执行：RL与10%快照模型不再被错误要求
填写其实际不使用的买卖因子；需要因子的ZXW/THS/可配置模型继续保留既有校验。

回测面板模型列表（2026-09-30）完整保留 `/api/backtest/models` 返回的全部模型及原排序，不限定为三项。其中旧版20260617（卖出信号清仓）、现有新版（仅盈利阈值卖出，前端卖出因子不参与交易）、20%盈利门槛阶梯减仓＋E/P动态融资均保留；这三项的区分名称及新版说明集中在 `shared/chart_board_backtest.js` 的 `BACKTEST_MODEL_DISPLAY_OVERRIDES`，仅覆盖展示文案，不筛除其他模型。仅本地模型仍展示并标注。必须明确选中支持网页回测的模型才可提交，防止空选项落入后端默认策略。这三项均禁止参数遍历，其他模型沿用各自能力；新版的卖出因子只用于保存配置。

Windows 启动器保存格式：`可视化/*.bat` 使用 **UTF-8 无 BOM + CRLF 换行**；中文输出由入口的 `chcp 65001` 设置。不要将 `start_web_server.bat` 保存为纯 LF：已在本机复现命令被截断成 `p0"`、`WEB_PORT`、`ecutionPolicy` 等并伴随中文乱码。根目录 `.gitattributes` 和 `.editorconfig` 已限定该目录批处理文件的换行格式；不批量改动其他文件。修改启动器后，应使用实际 `cmd` 验证解析及服务启动，不能只验证 Python 入口。

盘中信号页面已支持“全市场 / 自定义股票池”（2026-09-29）：代码检查、名称预览、下一轮生效、配置持久化及原记录保留。此控件真正限制后台计算范围，原 `search` 信号筛选仍只影响展示。主站新增同源 `POST /api/intraday-signals/stocks/preview` 与 `/stocks/selection` 转发；部署此功能需同时更新主站 `web_server.py` 和 `实盘环境/实时因子/盘中信号网页服务.py`，不能只替换 HTML。操作和接口契约见 `实盘环境/README.md` 的“计算股票范围”。

| 页面 | 推荐访问路径 | 说明 |
|------|--------------|------|
| 量化因子主看板 | `/量化因子/index.html` | K 线、因子副图、自选股、回测入口等主页面 |
| 量化模型 | `/量化模型/index.html` | 暗色模型页面；当前展示包含亏损股的全市场 E/P 单条曲线 |
| 形态面 | `/形态面/index.html` | 形态相关视图 |
| 舆情面 | `/舆情面/index.html` | 舆情相关视图 |
| 基本面 | `/基本面/index.html` | 基本面/公司数据相关视图 |
| 实盘面 | `/实盘面/index.html` | 实盘或实时观察页面 |
| 盘中信号 | `/盘中信号/index.html` | 主站内实时信号页，本机控制、远程只读；同源 API 由 `web_server.py` 转发 |
| 市场研究 | `/市场研究/index.html` | 沪、深、科创、全 A 集中度与 RSI 比值 |
| 板块轮动 | `/板块轮动/index.html` | 同花顺板块收益曲线、排序、搜索和成分查看 |
| 模型有效性 | `/模型有效性/index.html` | 个股风格模型高低分组合表现、持仓和交易 |
| 多维度分析 | `/多维度分析/index.html` | 板块研究正式报告读取与全展开视图 |
| 知识图谱 | `/知识图谱/index.html` | Neo4j 卡片式实体关系、搜索、筛选与一跳展开 |
| 量化因子有效性检验 | `/量化因子有效性检验/dashboard.html` | 因子收益检验、异步任务和历史记录 |
| 结果展示 | `/结果展示/index.html` | 回测历史列表、结果跳转、删除等 |
| 组合结果 | `/组合结果/index.html` | 组合回测结果外壳，内部嵌入组合图表 |
| 组合图表 | `/组合图表/index.html` | 组合曲线图表内嵌页，一般不直接作为主入口打开 |

平时打开主站建议使用：

```text
http://127.0.0.1:8086/量化因子/index.html
```

不建议把下面这种旧路径作为新文档或新代码里的入口：

```text
http://127.0.0.1:8086/量化因子.html
```

旧路径仍会跳转，只是为了兼容。

---

## 目录职责

### `量化因子/`

量化主看板页面。

典型内容：

- `index.html`：主入口 HTML。
- `board_quant.js`：量化因子页面自己的逻辑。

常见功能包括：

- 日 K / 分钟 K 展示。
- 因子副图。
- 自选股。
- 回测任务入口。
- 与 `shared/chart_board_core.js`、`shared/chart_board_backtest.js` 配合工作。

### `形态面/`

形态分析视图。

典型内容：

- `index.html`
- `board_morph.js`

这个页面复用公共图表和导航能力，但放置形态相关的页面逻辑。

### `舆情面/`

舆情信息视图。

典型内容：

- `index.html`
- `sentiment.css`
- 舆情页面自己的 JS 文件。

舆情/信息类页面通常会复用 `shared/chart_board_info_core.js`。

### `基本面/`

基本面视图。

典型内容：

- `index.html`
- `board_fundamental.js`
- `fundamental.css`

用于展示公司基本面、财务、估值等信息。后端数据通常来自 `api_server.py` 转发的本地数据服务。

### `实盘面/`

实盘或实时观察页面。

典型内容：

- `index.html`
- `live_board.js`
- `live_board.css`

用于和实时行情、实时因子、实盘状态类模块对接。这个页面与历史回测页面职责不同，修改前要确认数据来源和刷新逻辑。

### 独立研究与检验页面

- `盘中信号/index.html`：实时三因子观察页，由主站 `web_server.py` 提供 HTML，`/api/intraday-signals/*` 同源转发到 `实盘环境/实时因子/盘中信号网页服务.py` 的本机 8091 服务，不接入现有 8000 API。先开行情采集，首次写入成功后才能开信号计算；关计算保留采集，关采集同时停计算。当天每只股票一行、多信号合并；每日 log 同日去重。数据与停止语义见 [`实盘环境/README.md`](../实盘环境/README.md)。不要通过普通静态服务或直接打开文件来控制任务。
- 盘中信号页的“查看日期”使用月历，只高亮并允许点击已有信号的交易日，其余日期灰暗禁用；历史日期从 `signal_hits.sqlite` 读取并以只读方式展示，切回今天后继续实时轮询。主站代理必须保留 status 请求的 `day` 查询参数。

- `市场研究/`：四类 A 股市场集中度和 RSI 比值，详见 [`市场研究/README.md`](市场研究/README.md)。
- `量化模型/`：从本地 `outputs/market_earnings_yield_current/market_pe_daily.parquet` 加载包含亏损股的全市场 E/P 曲线，仅展示这一条曲线；`/api/market/research/ep` 返回曲线点、数据时效状态和覆盖率。重新生成数据可运行 `.venv\Scripts\python.exe 工具\生成市场PE曲线.py --output-dir outputs\market_earnings_yield_current --data-only`。蓝色曲线默认展示全部历史，周期依次为全部、5年、3年、1年；纵轴以 1% 为刻度单位显示 3、4、5 等整数。脚注上方的历史分位工具支持设置上尾/下尾百分位和独立回溯年数，按区间内每日有效 E/P（含亏损股）用线性插值计算经验分位数；默认 P90/P10、5年，参数保存在当前浏览器。计算值写入现有“上尾区/下尾区”共用横线，可继续手动输入或拖动，不另建线；计算区间以最新数据日期为终点，不随图表显示周期变化。手动横线按百分数输入（5 = 5%），精确到 0.01 个百分点，清空即移除并保存；已有旧版比值设置兼容保留。横线参与纵轴自动缩放，拖动期间固定纵轴以避免跳动。最新交易日 E/P 低于两条线的较小值或高于较大值时，左侧模型名称和指示灯闪红，输入或拖动后立即更新。边界值不触发，横线重合时仅等于该值不触发，未设置完整时不触发区间提醒；不受所选图表周期影响。红色提醒采用 700ms 周期的 ease-in-out 明暗渐变。数据异常仍保留红灯提示，顶部状态仅表示数据状态。
- `板块轮动/`：同花顺 881/882/885/886 指数与成分，详见 [`板块轮动/README.md`](板块轮动/README.md)。
- `模型有效性/`：风格模型组合账本，详见 [`模型有效性/README.md`](模型有效性/README.md)。
- `多维度分析/`：板块研究报告页，详见 [`多维度分析/README.md`](多维度分析/README.md)。
- `量化因子有效性检验/`：因子检验任务和记录，详见 [`量化因子有效性检验/README.md`](量化因子有效性检验/README.md)。

### `结果展示/`

RL v5 回放支持摘要字段 `板块持仓周期` 和 `年度回测指标`：详情内显示板块从开仓至完全清仓的事件，
按板块代码/持仓中/已清仓/未满月清仓筛选；可下载UTF-8 BOM CSV。原始逐笔成交、逐日持仓、动作及核验
文件列在 `审计文件`。旧策略无此字段时不显示新面板。数据由 `backtrader/models/rl_sector_allocator_v5/holding_records.py`
和 `frontend_export.py` 生成，不改变旧策略规则。

回测结果列表页。

典型内容：

- `index.html`

用于展示已有回测任务、查看结果、跳转到组合结果页等。它不是 K 线主看板，但会和回测任务服务、结果文件列表相关。

历史列表直接枚举 `D:\database\total_record\summary_*.json`，没有额外的历史登记库。回测任务返回完成状态前会清除历史路径缓存；量化因子页收到完成状态后，通过 `BACKTEST_HISTORY_UPDATED` 存储事件通知已打开的结果页。结果页也会在重新获得焦点或恢复可见时刷新，合并重复刷新请求并保留已加载的详情。

量化因子页在回测完成后选择返回的 `run_tag` 并刷新交易标记。若所选订单文件不存在，会进一步检查对应摘要；仅在摘要也不存在时清除旧选择及 URL 中的旧 `run_tag`，避免删除历史后反复请求旧订单。摘要存在但订单缺失时仍报告文件错误。

API 地址须与量化因子页保持一致：优先 URL 参数及本地设置，HTTPS 使用同域 API，普通 HTTP 默认使用同主机的 8000 端口。同日同名的普通回测沿用原有合并规则，新记录可能增加组内条数，而不是新增一个合并组。

合并组的平均收益和平均夏普包含有效零值；仅缺失、空白、非数值或非有限值被排除并标注异常。新回测摘要保存未舍入的夏普，页面统一显示两位小数；历史摘要沿用已保存数值参与平均，不回写历史数据。

### `组合结果/`

组合回测结果外壳页。

典型内容：

- `index.html`
- `result_print_light.css`
- `result_print_light.js`

这个页面通常会创建 iframe，把 `组合图表/index.html` 嵌进去，用来展示组合回测曲线和打印主题。

一般访问：

```text
http://127.0.0.1:8086/组合结果/index.html
```

### `组合图表/`

组合图表内嵌页。

典型内容：

- `index.html`

这是给 `组合结果/index.html` 的 iframe 使用的图表页面。直接打开时可能会提示从量化因子或组合结果页进入。

修改组合曲线、`.YKRS` 组合曲线展示、组合图表内嵌逻辑时，需要同时检查：

- `组合结果/index.html`
- `组合图表/index.html`
- `shared/chart_board_core.js`
- `shared/backtest_run_context.js`

### `shared/`

多页面共享资源目录。

典型内容：

- `chart_board_core.js`：K 线看板公共核心逻辑。
- `chart_board_backtest.js`：回测任务 UI 和参数遍历逻辑。
- `chart_board_info_core.js`：舆情/基本面等信息页面的公共逻辑。
- `chart_board.css`：公共样式。
- `edge_float_nav.js`、`edge_float_hud.js`、`edge_float.css`：侧边悬浮导航相关逻辑和样式。
- `lightweight-charts.standalone.production.js`：图表库文件。
- `backtest_run_context.js`：回测运行上下文在 URL、页面间的传递逻辑。

原则：

- 多个页面都要用的逻辑放 `shared/`。
- 只有某个页面用的逻辑放对应页面目录。
- 不要为了省事把所有页面的独有逻辑都塞进 `shared/`，否则后面会越来越难维护。

---

## 根目录 HTML 文件为什么还在

根目录下这些 HTML 文件：

```text
index.html
result.html
量化因子.html
形态面.html
舆情面.html
基本面.html
实盘面.html
市场研究.html
板块轮动.html
模型有效性.html
结果展示.html
```

主要是旧入口兼容文件。它们通常只有两层跳转逻辑：

1. `<meta http-equiv="refresh">` 用于无 JS 场景跳转。
2. `location.replace(...)` 用于保留 query string 和 hash。

例如访问：

```text
http://127.0.0.1:8086/量化因子.html?code=000001.SZ
```

会跳转到：

```text
http://127.0.0.1:8086/量化因子/index.html?code=000001.SZ
```

这样老链接仍然能用，同时不会在浏览器历史里额外留一层旧页面。

---

## 新增页面时的建议结构

如果以后新增一个页面，比如 `龙虎榜`，推荐使用：

```text
可视化/
  龙虎榜/
    index.html
    board_lhb.js
    lhb.css
```

如果需要兼容旧入口，可以额外加：

```text
可视化/龙虎榜.html
```

内容只做跳转：

```html
<!doctype html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8">
    <meta http-equiv="refresh" content="0; url=龙虎榜/index.html">
    <script>
        location.replace("龙虎榜/index.html" + location.search + location.hash);
    </script>
</head>
<body>
    页面已移动到 <a href="龙虎榜/index.html">龙虎榜/index.html</a>
</body>
</html>
```

是否需要加旧入口跳转文件，取决于这个页面是否已经被外部引用、收藏或写进文档。

---

## 后端服务文件

### `api_server.py`

HTTP API 入口，提供前端页面需要的数据接口。

常见职责：

- K 线数据。
- 因子数据。
- 股票搜索。
- 回测模型列表。
- 回测任务触发。
- 基本面/公司数据接口转发。
- 市场研究、板块指数、成分和风格模型接口。
- 因子有效性检验异步任务与记录接口。

修改前端请求路径时，通常要同步看这里。

### `market_data_service.py`

读取本地 parquet 行情、因子、分钟线等数据的服务层。

常见数据源：

- `D:\database\stock_basic_data_daily`
- `D:\database\stock_basic_data_mins`
- `D:\database\signal_daily`

如果前端 K 线、因子副图、左拖历史加载异常，通常需要同时看：

- `api_server.py`
- `market_data_service.py`
- `shared/chart_board_core.js`

### `backtest_job_service.py`

网页触发回测任务的服务层。

与前端回测面板、回测模型注册、结果展示页有关。

### `fundamental_data_service.py`

基本面数据服务。

通常与 `基本面/index.html`、`基本面/board_fundamental.js`、`api_server.py` 一起看。

### `daily_adjustment_service.py`

日频复权/调整相关服务。

如果页面显示前复权、后复权或价格调整相关逻辑异常，需要检查这里和对应数据路径。

日 K 双击分钟弹窗（2026-10-08）：`/api/market/bars` 的日线响应在复权前保留
`raw_close`（原始收盘价），覆盖历史分区和当日临时行情补充路径；分钟响应不增加字段。
主图仍使用复权后的 OHLC，弹窗使用未复权分钟价格和上一根日线的 `raw_close` 计算涨跌幅。
已有上一根缓存时不增加请求；缺失时并行补查此前最近一根不复权日线，先查最近 32 天，
无记录再逐步向前扩展至数据起点。按代码和日期合并、缓存补查请求 5 分钟，最多 128 项，
失败请求不缓存，自动刷新可重试；已确定的有效昨收在当前弹窗内复用。
无有效昨收时保留价格曲线、隐藏百分比轴并提示不可用，不以首分钟价替代。
口径与原“不复权”模式一致；除权除息日没有改为交易所除权参考价口径。
部署需刷新页面；重启 API 后启用日线 `raw_close` 的免补查路径，旧 API 仍可通过补查兼容。
验证：`python -m pytest 可视化/test_minute_raw_close.py 可视化/test_daily_adjustment_service.py 可视化/test_ths_sector_minute_chart.py -q`
及 `node --test 可视化/test_minute_raw_close.cjs`（Python 使用项目 `.venv/Scripts/python.exe`）。

### 独立研究服务

- `market_research_service.py`：市场集中度和 RSI 比值。
- `style_monitor_service.py`：风格模型组合曲线、摘要、持仓和交易查询。
- `style_monitor_job_service.py`：风格组合账本更新任务。
- `sector_research_service.py`：板块研究实体、报告和看板数据。
- `量化因子有效性检验/factor_validation_service.py`：因子检验计算、异步任务与记录。

---

## 页面之间的关系

主页面导航大致如下：

```text
量化因子/index.html
  -> 量化模型/index.html
  -> 形态面/index.html
  -> 舆情面/index.html
  -> 基本面/index.html
  -> 市场研究/index.html
  -> 板块轮动/index.html
  -> 模型有效性/index.html
  -> 多维度分析/index.html
  -> 量化因子有效性检验/dashboard.html

量化因子/index.html
  -> 发起回测
  -> 结果展示/index.html
  -> 组合结果/index.html
  -> iframe: 组合图表/index.html
```

组合图表页不是普通主页面，它更像是一个嵌入组件。修改时要注意 iframe 场景下的 URL 参数、打印样式和跨页面状态。

---

## 修改建议

### 修改 K 线、因子副图、左拖历史

优先检查：

```text
量化因子/index.html
shared/chart_board_core.js
market_data_service.py
api_server.py
```

如果是形态、舆情、基本面页面上的 K 线或信息区，也要检查对应页面目录里的 JS。

### 修改回测按钮、模型列表、参数遍历

优先检查：

```text
shared/chart_board_backtest.js
backtest_job_service.py
api_server.py
../backtrader/model_registry.py
```

回测模型是否能在网页上出现，通常和 `backtrader/model_registry.py` 以及 `GET /api/backtest/models` 有关。

### 修改结果展示或组合结果页

优先检查：

```text
结果展示/index.html
组合结果/index.html
组合图表/index.html
shared/backtest_run_context.js
shared/chart_board_core.js
```

### 修改基本面页面

优先检查：

```text
基本面/index.html
基本面/board_fundamental.js
基本面/fundamental.css
fundamental_data_service.py
api_server.py
```

---

## 不要轻易做的事

1. 不要直接删除根目录 `.html` 跳转文件。
   - 它们是旧入口兼容层。
   - 删除前应全仓库搜索引用，并确认浏览器收藏、脚本、文档不再使用。

2. 不要把页面目录里的 `index.html` 当成重复文件删除。
   - 这些才是正式页面。

3. 不要把所有 JS 都合并进一个大文件。
   - 公共逻辑放 `shared/`。
   - 页面独有逻辑放页面自己的目录。

4. 不要无确认改 API 端口。
   - 前端通常默认 Web 端口 `8086`、API 端口 `8000`。
   - 改端口要同步批处理脚本和前端 API base 推导逻辑。

5. 不要随意改 `D:\database` 数据路径。
   - 路径改动需要全仓库搜索引用。
   - Notebook 字符串也要检查。

---

## 常用命令

从项目根目录运行：

```powershell
cd C:\Users\Administrator\Desktop\python_venv
可视化\start_all.bat
```

只启动 Web：

```powershell
可视化\start_web_server.bat
```

只启动 API：

```powershell
可视化\start_api_server.bat
```

直接用项目虚拟环境运行 API：

```powershell
.\.venv\Scripts\python.exe 可视化\api_server.py
```

---

## 给 Agent 的快速路由

| 任务 | 先看哪些文件 |
|------|--------------|
| 页面入口/导航/旧链接跳转 | 根目录 `.html`、各页面 `index.html`、`shared/edge_float_nav.js` |
| K 线主看板 | `量化因子/index.html`、`shared/chart_board_core.js` |
| 回测面板 | `shared/chart_board_backtest.js`、`backtest_job_service.py`、`api_server.py` |
| 回测结果列表 | `结果展示/index.html` |
| 组合结果/组合曲线 | `组合结果/index.html`、`组合图表/index.html`、`shared/backtest_run_context.js` |
| 基本面视图 | `基本面/index.html`、`基本面/board_fundamental.js`、`fundamental_data_service.py` |
| 舆情视图 | `舆情面/index.html`、`shared/chart_board_info_core.js` |
| 实盘视图 | `实盘面/index.html`、`实盘面/live_board.js` |
| 市场研究 | `市场研究/`、`market_research_service.py`、`api_server.py` |
| 板块轮动 | `板块轮动/`、`market_data_service.py`、`api_server.py` |
| 模型有效性 | `模型有效性/`、`style_monitor_service.py`、`style_monitor_job_service.py` |
| 多维度分析 | `多维度分析/index.html`、`sector_research_service.py` |
| 因子有效性检验 | `量化因子有效性检验/`、其 `factor_validation_service.py`、`api_server.py` |
| API 路由 | `api_server.py` |
| Parquet 行情/因子读取 | `market_data_service.py` |

---

## 判断某个 HTML 是否有用

可以按这个顺序判断：

1. 如果它在页面目录中，路径类似 `量化因子/index.html`，通常是正式页面。
2. 如果它在 `可视化/` 根目录，路径类似 `量化因子.html`，通常是旧入口跳转壳。
3. 如果它被 `rg` 搜到有引用，不能直接删。
4. 如果它只是跳转壳，也不代表没用；它可能保护旧链接。
5. 真要清理前，先全仓库搜索文件名。

示例：

```powershell
rg -n "量化因子\.html|量化因子/index\.html" C:\Users\Administrator\Desktop\python_venv
```

---

## 当前推荐维护原则

保留现在的结构：

```text
可视化/
  shared/
  量化因子/
  形态面/
  舆情面/
  基本面/
  实盘面/
  量化模型/
  市场研究/
  板块轮动/
  模型有效性/
  多维度分析/
  量化因子有效性检验/
  结果展示/
  组合结果/
  组合图表/
  量化因子.html
  形态面.html
  舆情面.html
  基本面.html
  实盘面.html
  市场研究.html
  板块轮动.html
  模型有效性.html
  结果展示.html
  result.html
  index.html
```

新增功能时：

- 新页面建新目录。
- 页面独有代码放页面目录。
- 公共能力放 `shared/`。
- 旧入口跳转文件只在需要兼容时添加。
- 新文档、新链接尽量指向目录下的 `index.html`。

盘中信号主站页面：`http://127.0.0.1:8086/盘中信号/index.html`，支持六种洪底及原三信号共九项勾选切换，不含洪抄底总分；新增不同信号时同股合并标签并更新排序。运行、接口和盘前准备见 [`实盘环境/README.md`](../实盘环境/README.md)。

记录列表右上角原 `search` 股票代码/名称输入框已替换为“信号筛选”多选下拉框（保留 `id="search"`）：点击展开，多项按任意命中（OR）筛选股票，点击外部或按 Escape 收起；保留该股票的全部已出现标签和原排序。默认全选，清空则不显示股票，可一键全选恢复。筛选偏好保存在当前浏览器，轮询和刷新页面后保留；仅影响展示，不调用检测配置接口、不改变采集、计算或每日日志。

跨页悬浮导航：共享 `shared/edge_float_nav.js` 菜单和盘中信号页的独立菜单均提供“量化模型”入口，跳转到 `/量化模型/index.html`。新页面复用悬浮球导航，可返回其他页面；暗色霓虹玻璃面板内当前提供包含亏损股的全市场 E/P 单条曲线，数据/API 口径见上文。悬浮球支持悬停/点击展开、拖动贴边、记住位置和 Escape 收起；盘中信号页的样式、动画及交互从现有 `shared/edge_float_*` 复制到页面后独立适配，不依赖 8086 加载资源。导航只切换页面，不操作行情或计算开关。


### 盘中信号主站接入（2026-09-24）

- `start_web_server.bat` 使用 `web_server.py --port %WEB_PORT% --bind 0.0.0.0`，不再用普通 `http.server`。保留其他静态文件路由，新增 `/api/intraday-signals/status` 和对应控制转发；只允许固定路由，JSON 请求上限 4096 字节、上游超时 10 秒。
- 服务启动时复用本机 8091 后台，未运行时隐藏启动；后台初次启动采集、计算均关闭，重启主站不会关停已运行任务。旧 8091 页面兼容跳转到默认 8086 主站入口。
- 页面黑色背景、面板、表格和按钮色板参考因子检验 `factor_validation.css`；行高仍紧凑。悬浮球动画保持原样；弹出菜单直接复制因子检验页使用的 `shared/edge_float.css` 蓝色渐变、边框、悬停及光效；不使用黑色或白色覆盖。
- 盘中计算采用进程内历史输入及因子末值缓存：启动计算后保留 OHLC 历史矩阵，后续轮次只刷新 `TODAY` 行；按股票缓存已选信号所需的末值，仅 OHLC 变化的股票重新计算因子包，切换信号时复用仍有效的结果。完整因子矩阵只在缺缓存股票上临时计算，不长期保留；关闭计算时清理输入、因子末值和辅助统计缓存。
- 本机 `127.0.0.1`/`localhost` 同源访问可控制；外部访问只读，可实时刷新和信号筛选。主站同时校验连接来源、Host 和 Origin，不能靠转发头获取控制权限。
- 局域网访问 `http://<服务器IP>:8086/盘中信号/index.html`。后续映射主站或反向代理时，将 HTML 和 `/api/intraday-signals/*` 同时转发到 8086，保留原 Host；页面无浏览器端固定 IP/API 端口依赖。8091 仍仅监听回环地址，不需要外部映射。尚未部署公网域名映射。
- 验收：`.venv/Scripts/python.exe -m pytest 可视化/test_web_server.py -q`；浏览器检查同源刷新、旧入口跳转、主站导航、局域网只读权限、暗色样式和窄屏布局。生产验收只读；开关转发在隔离后台测试。
