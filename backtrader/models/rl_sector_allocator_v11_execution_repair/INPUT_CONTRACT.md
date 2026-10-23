# v10 外部账户推理契约

使用 PolicyBundle.observation 构造输入，不要直接拼未经验证的数组。板块完整90个881代码及顺序与feature_schema.json完全一致；换成个股需要独立数据schema和重训。所有收益/仓位为小数比例，5%应输入0.05。

注意历史保留名称中的时间单位：

| position_frame字段 | 输入observation方法之前的单位 |
|---|---|
| holding_days | 持仓交易天数/252，开仓当日计1天 |
| days_since_trade | 距实际成交的交易天数/252 |
| days_since_buy、days_since_sell | 距最近实际买/卖的交易天数/252；不存在参考时0 |
| buy_wait_days、sell_wait_days | 距下次普通同向/反向许可的剩余交易天数，未经/252处理 |
| full_exit_wait_days | 距开仓日期加一个日历月的剩余自然天数 |
| valid、has_buy_reference、has_sell_reference | 0或1 |
| floating_pnl | 当前价/BT剩余平均持仓成本−1，未持仓0；该字段不含买入手续费 |
| net_liquidation_return | 按当前价扣假设卖出手续费/滑点的可清算盈亏/含买入费剩余成本；已在cost_state.py定义 |

其余成本/PnL字段严格按cost_state.py含费事件账本计算，不能用简单均价覆盖已实现盈亏或把增仓现金当作收益。ACCOUNT_SCALES及POSITION_SCALES还会在observation中再次做固定尺度缩放；调用者不要先除这些尺度造成重复归一化。

账户状态必须满足cash_ratio+exposure=1、所有板块权重之和=exposure。active_return/active_drawdown需要同时维护当期起始相同20板块的独立买入持有参考账户。持仓时间、净值峰值、累计均值、持仓单位化净值等须来自连续账本，不能每天归零。模型训练起止时间、标准化参数和有效性标记不能静默改变。

三档动作的模型原始输出0/1/2分别对应减/持/加。环境只做一次-1映射。最后一项是组合总仓位方向；组合投影可能使某个选择“持”的板块仍因总敞口调整而出现目标变化。PolicyBundle.suggest已做映射和风险目标处理，返回目标仓位；执行层仍决定可成交量、费用和冷却限制，目标不是成交承诺。

LSTM账户间独立传hidden/cell；首次推理episode_start=True，新账户重置，不同账户不可共用记忆。MLflow pyfunc接口显式返回记忆，批量输入账户顺序必须与返回记忆顺序保持一致。模型没有经过置信度校准，因此confidence为null，不输出伪造买卖概率。

每次推理保存观察数组、原始动作、schema/normalization/config哈希、输入与输出记忆、模型哈希、MLflow Run ID、日期。所有中文JSON/文档UTF-8，供Excel核对的CSV用UTF-8 BOM。

floor72模型是基于2023验证的执行配置变更，不是重新训练。training_config.json中的training_execution保留原训练配置，execution才是推理配置；不得把二者混淆或省略分布变化说明。
