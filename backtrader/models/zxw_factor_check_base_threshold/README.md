# ZXW Factor Check Base Threshold

在 `zxw_factor_check_profit_threshold_dual_assumption` 基础上新增买入端基本面过滤。

- 继承原模型：双假设、卖出阈值、首日回溯建仓、现金补仓规则不变。
- 买入过滤：前端合成 `strong_buy_signal` 后，仅保留同时满足 `0 < PE < 50`、`PB < 6`、`ROE > 10`、`营业收入同比 > 10` 的信号。
- 数据来源：`PE/PB` 使用 QMT 派生表 `D:\database\qmt_company_data\table=factor_fundamental_valuation`。
- `ROE/营业收入同比` 使用 QMT 原始年报（Q4）表：
  - `D:\database\qmt_company_data\table=PershareIndex`
  - `D:\database\qmt_company_data\table=Income`
- 字段映射：`PE` 使用 `pe_ttm`，`PB` 使用 `pb`。单期ROE优先 Q4 `equity_roe`，为空时依次回退到 `net_roe`、`du_return_on_equity`；筛选优先使用最近5份已知年报ROE的均值（至少3个有效值），均值不可得才回退单期值，保持原定义。`营业收入同比` 用当时已知的本期与上一年Q4年报 `revenue`，分母取上一年收入绝对值；零分母或缺失结果为未知。
- 匹配方式：`PE/PB` 按信号日之前或当天最近日频估值匹配。`ROE/营业收入同比` 按公告事件维护各报告期的已知版本，先限制可得版本，再使用最新年报期；旧年报后续更正可以更新当前指标依赖，不能让当前报告期倒退。

## D33 财报版本修复（2026-11-19）

- 收入与ROE分别保留版本，各自在可得日期进入计算；不会把后来披露的ROE挂到更早收入公告日。
- 内部指标事件新增 `indicator_asof_date`，表示整组派生指标的可得日期；`announce_date`保留当前年报的来源日期（收入优先，缺收入时取ROE）。日频匹配及回测终点过滤使用 `indicator_asof_date`，不能以原公告日提前使用后来修订的依赖。
- 兼容没有新增列的旧式手工指标输入；存在新增列但日期未知时不回退到更早日期。未知维持R01三值逻辑，真实0保留。
- 本轮只修日期级财报版本选择。公告日内具体可得时刻、只有日期时是否延至下一交易日，及PE/PB派生来源均未在本轮改变或完成核验；不得宣称模型已完全消除所有前视风险。
- 候选先隔离核验后复制到本模型。105项针对性测试通过，两日共10,389条股票日期与独立参考计算完全一致，136个原始来源文件哈希未变。
- 旧因子、旧回测记录和生产缓存没有回写，也没有启动生产回测或日更。完整证据见 `outputs/d33_fundamental_filter_asof_20261119/D33修复与隔离验收.md`。
