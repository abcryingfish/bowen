# 新增或修改「回测模型」维护说明

## 读取加速与运行进度（2026-09-30）

所有网页模型的主策略与基准使用 `settings.FastPandasData`；逐股票宽表拆分使用
`iter_code_frames`，保留原代码顺序、排序及缺失值语义，不全局替换第三方类。
调用 `run_zxw_backtest(..., progress=progress)` 时须传入原始回调，不能用不透传
`with_details` 的包装函数丢弃结构化日期信息。普通三参数脚本回调继续可用。
`attach_backtest_progress` 只增加观察分析器和预载计数，不参与交易；初末交易日必报、
中间按一秒节流。RL网页回放在各自 `evaluation.py` 适配，不修改模型包校验的冻结执行源码；
训练及原生评估默认仍走原环境，网页显式传 `accelerate_feed=True`。

任务状态新增 `elapsed_seconds`（不含排队）、`queue_seconds`、`current_stage_seconds`、
`stage_timings`、`current_date`、`date_stage`、`processed_bars/total_bars`、
`loaded_feeds/total_feeds`。计时采用单调时钟，完成/失败/取消后冻结，按任务隔离。
阶段表示实际处理阶段，主策略与买入持有基准分别计时；百分比为阶段预算、不是剩余时间预测。
成功任务另存 `runtime_<run_tag>.json`，不改历史收益字段或补造旧任务耗时。
验收至少比较全部feed字段/日期、订单、逐日净值、持仓及融资账本；RL还须比较两种成交时点
的真实执行账本，并验证已训练模型仍通过原哈希校验。

前端 **POST** 回测请求体字段保持不变（`adopt_model`、`buy_rules`、`sell_rules` 等）。要增加或调整模型，**只改 `backtrader/` 下后端** 即可；改完后可选：刷新页面以重新拉取 `/api/backtest/models`。

##  checklist（交给 AI 执行时逐条打勾）

1. **目录**：在 `backtrader/models/<你的模型_id>/` 下放置 `README.md`（给人看的业务说明）。
2. **runner**：实现 `runner.py` 中的 `run(...)`，签名与现有模型一致：
   - 关键字参数：`codes`, `start_date`, `end_date`, `run_name`, `frontend_buy_rules`, `frontend_sell_rules`, `frontend_buy_operator`, `frontend_sell_operator`, `progress`（可为 `None`）。
   - 返回值：与 `run_configured_backtest` 相同顶层键：`run_tag`, `summary`, `saved_paths`, `curve_info`, `config`。
3. **注册**：编辑 [`model_registry.py`](model_registry.py)，在 `REGISTRY` 中增加一条 `ModelEntry`：
   - `id`：与前端 `adopt_model` 字符串**完全一致**（建议 ASCII，如 `my_strategy_v1`）。
   - `title`：短标题（出现在模型列表中）。
   - `description_html`：右栏说明，可用 HTML 段落（`<p>...</p>`）。
   - `web_runnable`：`True` 表示可走 `/api/backtest/run`；纯脚本/寻优写 `False`，且 `run=None`。
   - `uses_frontend_buy_sell_rules`：若模型**使用**前端因子规则合并为信号，填 `True`；否则 `False`（仍可把前端规则原样写入 `config` 备注「已接收未使用」）。
   - `run`：可调用对象，或 `None`（仅展示说明的离线项）。
4. **资金与路径**：初始资金、手续费、落盘路径等**优先**使用 [`settings.py`](settings.py) 中的 `run_zxw_backtest` / `create_cerebro`（或现有 ZXW 管线），避免在模型目录再复制一份 `INITIAL_CASH`。
5. **列表顺序**：在 `model_registry.list_models_public` 的 `order` 列表中加入新 `id`（如需固定排序）。
6. **自测**：在 `backtrader` 已加入 `PYTHONPATH` 且能 `import backtrader`（第三方库）的环境中，调用一次 `run_registered_model(...)` 或走网页回测 smoke test。
7. **前端离线兜底**：模型列表正常以 `/api/backtest/models` 为准。若启用或修改离线兜底，请同步 `可视化/shared/chart_board_core.js` 中的 `BACKTEST_MODEL_FALLBACK`（与 `list_models_public()` 返回的 `models` 条目字段一致）。

## 不要做的事

- 不要改计划外的 `可视化/shared/chart_board_backtest.js` **POST** 负载字段名（除非你有意做全链路迁移）。
- 不要把「仅线下」的长任务注册为 `web_runnable=True`，否则会拖死线程池或让用户误以为失败。

## 相关文件

### 可融 ZXW 模型的独立账户契约

`models/zxw_factor_check_sell_signal_profit20_step_position_financing` 是原20%盈利门槛阶梯减仓的独立复制版本。
个股普通买单2%按自有净资产计算；组合改用全市场E/P原始线性，原刻度每2个百分点半格向上取整，再乘2得到100%—200%目标。按已有未锁买持仓市值比例加仓，可超过单股2%；按全部持仓市值比例减仓，组合减仓优先于个股20%盈利门槛、不新增锁买。实际组合卖出同步缩放阶梯基数和累计已卖数量。授信收缩触发减仓，受阻记录缺口并重试。
账户收益和原生分析器必须使用 `FinancingBroker.getvalue()` 的自有净资产，不得把借款作为初始资金或收益。
6% ACT/365利息只对借款本金计提，未付息不复利，卖出净回款先还息再还本。
`saved_paths.financing_log` 指向既有结果目录下新增 `financing_log_<run_tag>.parquet`，字段与验证见该模型README；原有模型和结果schema保持兼容。
当日收盘E/P决定目标并使用CoC模拟同收盘成交，必须披露理想化假设；缺当日E/P失败，不前填。保存ep_schedule、ep_allocation_log及execution_ledger三个独立Parquet，规则版本ep_linear_grid2_close_v1。修改融资执行必须核验真实借款/还款/利息闭合、逐笔含费E/P上限、CoC成交日估值不使用下一日价格、比例调仓及锁买、受阻重试、尾日未成交和隔离导出测试。逐日计划与真实成交不可混为一谈。

### RL板块模型例外与输入契约

`models/rl_sector_allocator` 是持续BT实例与RL逐日握手的独立环境，不能复用旧ZXW策略规则或固定整手执行。模型要求完整90个881板块输入及固定schema，超出快照日期必须报错。仅该模型向runner传递 `model_parameters`；默认值读取该目录 `run_config.json`，覆盖内容写入结果。已训练模型推理回放可注册为web_runnable，训练/续训不得通过网页长任务入口执行。新注册项需要正在运行的API重启后生效。

高仓位是用户实盘约束：不可用抬高敞口包装模型收益提升；必须同时报告平均仓位、与高仓位基线的差异、成本与回撤。详见该模型README及 `docs/板块RL逐项实施与验收.md`。

`models/rl_sector_allocator_v5` 为独立执行修复研究版本，也接收 `model_parameters`。v4保留追溯并标注已知行为问题，不能静默覆盖其权重、配置或冻结结果。v5的普通调仓门槛按板块规模计算，必要风险减仓只允许最小金额；修改执行时必须验证过滤后买卖/现金/费用闭合、小数清仓、风险舍入残差和全部仓位上限。模型包校验包含 `execution.py` 源码hash；防回归案例见v5 README与 `docs/板块RL_v5修复评估.md`。

`models/rl_sector_allocator_v10_position_control` 是20板块、周期约束和调仓反事实奖励的独立研究版本，训练入口不注册为网页长任务。回测记录通过独立导出器写入现有结果展示契约；复用说明见该目录 `README.md`、`INPUT_CONTRACT.md`。新增最小开仓比例时必须测试“费用使既有持仓占NAV比例上升”与总目标的联动：不能把恰好2%的新仓压小后整单过滤，也不能为开仓突破总仓位上限。v9保留已知该缺陷的追溯记录；不得直接作为修复后的模型。三档动作的0/1/2只映射一次，反事实窗口成熟后惩罚必须归回原动作，并分别检查PPO/LSTM的GAE与重载一致性。

| 文件 | 作用 |
|------|------|
| [`model_registry.py`](model_registry.py) | 模型元数据 + `REGISTRY` + `list_models_public` |
| [`configurable_backtest.py`](configurable_backtest.py) | 解析 payload、校验日期与 codes、调用注册表 |
| [`settings.py`](settings.py) | 共用 `run_zxw_backtest`、路径常量 |
| [`models/`](models/) | 各模型 `runner.py` / `strategy.py` / `README.md` |


### 等权超额收益评价防回归

独立研究版本 `models/rl_sector_allocator_v8_excess_return` 使用独立BT等权初始建仓后持有的净收益作为基准。策略/基准必须同交易日、同起点、同成本和成交假设，超出快照终点直接报错，禁止静默截断后与更长区间比较。新增账户状态须同步schema、归一化、编码器权重和推理索引。固定与动作无关的基准相减不会自动改变理论最优策略；不得把改奖励口径宣传为已改善收益。研究与个股迁移规范见 `../docs/板块RL等权超额收益与个股迁移研究.md`。


### RLv11执行费用振荡防回归

v10的连续后期回放发现：风险卖出费用与普通最小订单过滤形成二周期，64轮甚至更多迭代也不闭合。修复位于独立models/rl_sector_allocator_v11_execution_repair，不改原模型权重和冻结选型。只在原路径不收敛时单调屏蔽振荡普通单，必要风控保持；记录budget_cycle_suppressed。必须用真实失败fixture及旧成功路径等值测试，禁止靠虚增成本、无条件接受最后迭代、忽略异常或静默覆盖原模型解决。修复后重新审计全部后期回测，保留源训练环境版本/hash与修复版本/hash。
