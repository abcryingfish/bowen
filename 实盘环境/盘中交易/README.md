# 盘中交易模块

> 自然语言指令 → DeepSeek 解析规则 → 规则引擎实时检验行情 → QQ 聊天式弹窗人工确认 → 可插拔执行器下单。

## 一句话

在浏览器里说一句「安记食品大涨超过10%的时候考虑买入5%仓位」，系统解析成结构化规则，
每 3 秒检验一次实时行情，条件满足时以聊天气泡弹出「建议买入」，你点确认后下单。

## 三种意图（DeepSeek 自动区分）

| 意图 | 你的输入示例 | 系统行为 |
|---|---|---|
| **trade 交易** | "安记食品涨幅超10%就买入5%" | 生成规则 → 预览 → 确认生效 |
| **clarify 澄清** | "平安银行"（缺方向/条件） | 弹窗追问「买入还是卖出？触发条件？」 |
| **discuss 讨论** | "贵州茅台现在怎么样，适合买吗" | 给出分析建议，可继续多轮讨论 |

讨论/澄清是多轮的：你补充或继续聊，DeepSeek 带着上下文继续，直到你给出完整交易指令。

## 执行方式（DS 解析成交易后弹窗选择）

| 执行方式 | 行为 |
|---|---|
| **审核执行（review，默认）** | 规则触发 → 弹窗提示 → 你点确认才下单 |
| **无条件执行（auto）** | 规则触发 → 自动直接下单，不弹窗 |

DS 解析出完整交易指令后，页面会弹窗让你选「无条件执行 / 审核执行」，选定后规则带
`execution_mode` 字段生效，规则列表里会标注。

## 调试 log

每次解析（输入 + DeepSeek 原始返回 + 结果）都会追加到：
**`D:\database\intraday_trade\ds_parse_log.jsonl`**（jsonl 格式，一行一条）

## 启动

```powershell
# 需要 DeepSeek 解析时先设 key（可选，手动加规则不需要）
$env:DEEPSEEK_API_KEY = "sk-..."

.venv\Scripts\python.exe 实盘环境\盘中交易\trade_service.py
```

浏览器打开 **http://127.0.0.1:8092/**（服务同时 serve 前端页面 + API + 轮询）。
或运行 `可视化\start_all.bat` 一次性启动 API(8000) + Web(8086) + GUI 真实交易(8093)。

### 8093 退出排查

`可视化/start_intraday_gui.bat` 启动 GUI 交易服务，交易时段只限制规则轮询，不会在收盘时关闭 HTTP 页面。
自 2026-10-27 起，通过此启动器运行时，标准输出、错误堆栈及可捕获的底层崩溃信息实时写入
`D:\database\intraday_trade\runtime_logs\gui_8093_启动时间_随机数.log`（UTF-8，每次启动独立一份；跨天运行沿用该文件）。
控制台显示日志路径；服务日志记录启动 PID、控制台中断和清理完成，启动器记录开始/退出时间及进程退出码。
可用环境变量 `TRADE_LOG_DIR` 指定日志目录；无法创建日志则提示并停止启动。未增加定时停止或自动重启，也不改变交易规则。

此功能从下一次使用启动器启动时生效，不能补回以前的退出原因。直接运行 `trade_service.py` 仍向终端输出。
若整个命令窗口被关闭、进程树被强制结束或断电，可能没有最后的退出记录；单凭缺少 `[EXIT]` 不能确定原因。
非零退出码也需结合堆栈与系统日志判断，不能直接认定为某一种故障。历史日志暂不自动清理。

## 文件

| 文件 | 作用 |
|---|---|
| `rule_schema.py` | 40 个 metric 白名单 + op/action 白名单 + 规则硬校验 + 标的解析（中文名/简称/拼音/代码） |
| `ds_parser.py` | DeepSeek 自然语言 → 规则 JSON（`response_format=json_object`） |
| `indicators.py` | 单票历史日线 + 当日行情 → 技术指标（均线/量比/MACD/KDJ/RSI/布林/唐奇安/MAC总） |
| `rule_engine.py` | 规则引擎：直接指标（`latest_quote`）+ 历史指标（`stock_basic_data_daily`）两路检验 |
| `trade_store.py` | SQLite 存储：rules / alerts / chat_events（`D:\database\intraday_trade\trade.db`） |
| `order_executor.py` | 可插拔下单执行器：SimulatedExecutor（模拟）/ QmtApiExecutor（真实）/ GuiAutoExecutor（预留） |
| `trade_service.py` | HTTP 服务（8092）+ 每 3 秒轮询 + 静态页面 |
| `signal_reader.py` | 只读本机当天 `signal_hits.sqlite` 信号；不读取跨日历史 |
| `test_*.py` | 5 个测试套件 |

前端：`可视化/盘中交易/index.html`（三栏：指令输入 / 规则列表 + 自选股池 / QQ 聊天流）。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/status` | 服务状态（轮询/规则数/待确认数/执行器） |
| POST | `/api/rule/parse` | 自然语言 → 规则（需 DeepSeek key） |
| POST | `/api/rule` | 保存规则（`{raw_text, rule}`） |
| GET | `/api/rules` | 列规则 |
| POST | `/api/rule/<id>/toggle` | 启停（`{status: enabled/paused}`） |
| DELETE | `/api/rule/<id>` | 删除规则 |
| GET | `/api/alerts` | 触发待确认项（`?status=pending`） |
| POST | `/api/alert/<id>/resolve` | 确认/忽略（`{status: confirmed/ignored}`，确认触发下单） |
| GET | `/api/chat` | 聊天流（system/user/order 气泡） |
| POST | `/api/quotes` | 自选股实时价（`{codes:[...]}`） |
| GET | `/api/positions` | 当前持仓（本地维护，模拟/真实成交后更新） |
| GET | `/api/trades` | 成交记录（含模拟标记） |
| GET | `/api/signals/summary` | 本机当天信号概览（总数、按类型统计及全部当日明细，最新优先） |
| GET | `/api/signals?code=&days=` | 某股票本机当天的信号；`days` 仅为兼容旧请求，不读取跨日数据 |

## 规则 JSON 契约（DS 输出 / 手动加规则）

```json
{
  "stock": "安记食品",            // 中文名/简称/拼音/代码，后端解析成 stock_code
  "logic": "and",                 // and / or
  "conditions": [                 // 支持嵌套
    {"metric": "change_pct", "op": "gt", "value": 10}
  ],
  "action": "buy",                // buy/sell/add/reduce/clear
  "position_pct": 5,              // 或 amount(元) / shares(股)，三选一
  "valid_days": 1                 // 1=盘中一次，N=N天有效
}
```

## 指标白名单（43 个）

**已实现（37）**：`price` `change_pct` `open_change_pct` `limit_up` `limit_down` `near_limit_up`
`amount` `volume_ratio` `turnover` `new_high_n` `new_low_n` `drop_from_high_pct` `rise_from_low_pct`
`price_above_ma` `price_below_ma` `ma_golden_cross` `ma_death_cross` `ma_bullish` `ma_bearish`
`macd_golden_cross` `macd_death_cross` `macd_bottom_divergence` `macd_top_divergence` `mac_total`
`kdj_j` `kdj_oversold` `kdj_overbought` `rsi` `rsi_oversold` `rsi_overbought` `boll_break_upper`
`boll_break_lower` `donchian_break_up` `donchian_break_down` `time_after` `time_before`
`position_pnl_pct`

**未实现（6，需额外数据源/复杂逻辑）**：`bottom_fishing_score` `top_escape_score`
`hong_bottom_score` `chip_concentration` `chip_peak` `excess_return_vs_index`
（未实现指标返回 None → 不触发，不误报）

## 关键约束

- **只新增，不碰现有文件**：行情缓存、历史日线均只读；未改任何 `工具/`、`ZXW因子/`、`可视化/`（除新增 `可视化/盘中交易/`）。
- **人工确认不可绕过**：任何规则触发都进待确认队列，点确认才下单。
- **默认模拟执行器**：`get_executor("simulated")`，切真实下单改 `"qmt"` 并设 `QMT_USERDATA_DIR`/`QMT_ACCOUNT_ID`。
- **当日去重**：同一规则对同一股票当天只触发一次。
- **交易时段限制**：只在 A 股连续竞价时段（9:30-11:30, 13:00-15:00）触发信号/执行交易，非交易时段不触发。测试/演示可设 `TRADE_TEST_MODE=1` 忽略。
- **含未来信息的安全红线**：本模块只用「历史日线 + 当日实时价」，不引入任何事后标签。

## 待办

1. ~~DeepSeek key → 补 M1 实测 + 页面「解析指令」~~ ✅ 已实测通过（key 已持久化环境变量）。
2. QMT 环境 → 真实下单实测（QmtApiExecutor 已写好）。
3. GUI 自动操控 → GuiAutoExecutor 预留，等明确需求（广发证券前端可视化自动化）。
4. 未实现的 6 个复杂指标（抄底总分/逃顶总分/洪抄底/筹码集中度/筹码峰/相对大盘）。
5. ~~信号接入~~ ✅ 已接入（signal_reader.py 读取当天 signal_hits.sqlite + 历史 每日信号log，前端左栏展示）。
6. 语音输入（当前打字，后续接语音转文字）。
