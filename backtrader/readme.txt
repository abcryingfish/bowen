backtrader 目录说明
==================

本目录为 ZXW 相关日线回测与可视化后台对接代码。

给维护者
--------
- 多模型注册表：model_registry.py（adopt_model id、web_runnable、右栏 description_html）。
- 网页任务入口：configurable_backtest.py（校验 payload 后调用注册表）。
- 新增模型流程：MODEL_AUTHORING.md。
- 前端模型列表：GET /api/backtest/models（可视化/api_server.py），index.html 启动时拉取。
- **sys.path**：向 `backtrader` 工程根目录应使用 **`append`**，勿对名为 `backtrader` 的文件夹 `insert(0, …)`，否则会注册成 namespace 包并遮蔽 pip 的 `backtrader` 库（`bt.feeds` 丢失）。`backtest_job_service` 与各 runner 已按此处理。

settings.py
-----------
2026-09-30：全部12个网页模型接入按列缓存读取。settings.FastPandasData保留原生PandasData
字段映射/缺列/日期语义，iter_code_frames一次分组并保持标的顺序；主策略和基准均使用加速。
RL v4/v5在evaluation.py独立回放适配层复制feed构建过程，不改冻结environment.py或绕过模型哈希。
网页任务显示排队/执行/分阶段耗时、主策略或基准当前日期和完成交易日数；每秒节流上报。
每次成功任务在summary同目录保存runtime_<run_tag>.json，saved_paths.runtime指向该文件。
旧记录不补造耗时。防回归：tests/test_backtest_read_acceleration.py；详细验收见
outputs/backtest_acceleration_20260930/。CLI的三参数progress回调保持兼容。

回测公共配置与工具：初始资金、手续费、D:\\database 下各类路径、组合/现金/买入持有曲线代码、
FactorPandasData（通用五列）、create_duckdb_view、create_cerebro、核心 **run_zxw_backtest** 等。
各模型 runner 应优先调用此处逻辑，避免重复常量。

model_registry.py
-----------------
`REGISTRY`：`adopt_model` -> `ModelEntry`（标题、HTML 说明、是否可走网页任务、是否消费前端买卖规则、`run` 函数）。
`list_models_public()`：供 API 与前端构建模型列表与右栏说明。

models/
-------
独立旧版：zxw_factor_check_profit_threshold_dual_assumption_legacy。
网页名 ZXW组合规则(双假设+卖出阈值+卖出信号清仓)（旧版20260617）。
历史卖出信号清仓、50%半仓/100%清仓、现金等额补仓规则；不融资，不覆盖现有模型。
代码恢复自97ccb89b，读取当前数据；详情及研究初始权重入口见该模型README.md。

2026-11-21已按用户要求保存两段原回测四月底接续资料：
D:/database/backtest_continuation_snapshots/legacy144550_20261121/。
2016段原编号20261022_110125截至2026-04-30；2019段原编号20260617_144550截至2026-04-29。
股数、均价、现金、市值及原曲线核验通过；原进程未结束委托等未序列化，不能直接当作完整内存恢复点。
续跑前读 ../docs/原144550两段回测接续快照.md；该目录是保留资料，不属于可清理的普通临时输出。

新增可融模型：zxw_factor_check_sell_signal_profit20_step_position_financing。
网页名 ZXW组合规则(20%盈利门槛+卖出信号阶梯减仓+可融)；个股普通买入2%按自有净资产。
组合按全市场E/P原始线性、原刻度每2个百分点取整控制100%—200%股票仓位，按市值比例加减仓；
加仓排除锁买、可突破2%；组合减仓和授信收缩优先，不受个股20%门槛限制且不新增锁买。
年利率6% ACT/365单利；当日E/P与同收盘CoC为理想化假设。另存E/P、调仓计划及真实成交账本，详见模型README。

**一模型一子目录**：`runner.py`（及可选 `strategy.py`）、`README.md`。
当前注册并支持网页任务：`zxw_factor_check_only`、`zxw_factor_check_profit_threshold_dual_assumption`、
`zxw_factor_check_base_threshold`、`zxw_init_10pct_snapshot`、`configurable_signal_rules`。
新增 `rl_sector_allocator`：固定90个881板块、已训练PPO/LSTM仓位模型，持续BT逐日交互。
参数在 models/rl_sector_allocator/run_config.json；日期不能超出验收数据快照；完整说明见该目录README.md。
仅已训练模型回放走网页，训练/续训用独立脚本；旧API进程须重启加载新列表。
独立修复研究版本 `rl_sector_allocator_v5`：最小必要风险减仓、相对调仓门槛与费用闭合；
参数在 models/rl_sector_allocator_v5/run_config.json。旧v4存在已知交易行为问题，只保留追溯比较。
独立研究版 `rl_sector_allocator_v6_cost_state`：含费持仓成本、单位化持仓回撤、已实现净盈亏与输入组权重。
权重在该目录 input_weights.json；训练与推理须使用同一冻结配置，不得直接放大旧模型输入。
当前为离线研究/模型包接口，选定模型记录保存到现有结果页；尚未替换网页生产模型注册。
LSTM固定历史重复学习入口：该目录repeat_training.py；2019–2022训练、2023选检查点，详见REPEAT_LEARNING.md。
长训练触发费用预算迭代边界后，正式重复学习已迁到独立rl_sector_allocator_v7_repeat_learning，
修复执行后从头训练；平均仓位验收线按用户改为70%，详见该目录REPEAT_LEARNING.md。
`models/zxw_data_pipeline/` 为多模型共用的主力宽表管线模块，不单独作为 adopt_model 暴露。
`models/zxw_factor_check_common/` 为因子检验模型共用的初始化权重、命名与信号合并工具，不单独作为 adopt_model 暴露。
`models/zxw_legacy_mac_kdj_bottom/` 为 **10% MAC/KDJ 引擎实现**，供 `zxw_init_10pct_snapshot` 内部调用，**不再单独作为 adopt_model 暴露**。

ZXW回测_看结果（主力管线模块）
----------------------------
源码文件：**`models/zxw_data_pipeline/zxw_view_results_full.py`**（原根目录 `ZXW回测_看结果.py`，已迁入以避免与 `models` 重复）。

ZXW回测_看结果--原版（legacy 管线模块，仅供 10% 快照入口内部使用）
--------------------------------------------------
源码文件：**`models/zxw_legacy_mac_kdj_bottom/zxw_view_results_legacy.py`**（原根目录 `--原版.py`，已迁入）。网页 adopt_model 不再列出「原版 MAC/KDJ」独立项；需同款策略请选 **`zxw_init_10pct_snapshot`**。

（原 `ZXW回测_看结果.ipynb` 与 `4-28初始10%硬仓位控制/` 已删除：与 `.py` 或 `zxw_init_10pct_snapshot` 重复，且未被任务代码引用。）

configurable_backtest.py
------------------------
解析前端 JSON（codes、日期、`adopt_model`、买卖规则等），调用 **`model_registry.run_registered_model`**；本身不再内嵌大段策略代码。

网页侧 **4-28 实验命名** 请选用模型 id **`zxw_init_10pct_snapshot`**（与 legacy 同引擎，见 `models/zxw_init_10pct_snapshot/README.md`）。

关系简述
--------
`settings` 为执行与路径底座；`models/*/zxw_view_results_*.py` 为数据/策略实现；`models/*/runner` 为各产品化入口；`model_registry` 为单一注册与说明源；`configurable_backtest` 为 API 薄壳。

RLv11独立执行修复：models/rl_sector_allocator_v11_execution_repair/README.md。冻结v10已训练权重与2023选型，修复风险费用/最小普通订单门槛振荡；运行repair_replay逐模型审计与发布，未新增前端交易策略注册。
