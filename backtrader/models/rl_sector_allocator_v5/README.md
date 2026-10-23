# 881板块RL v5：执行修复与同预算重训

## 2026-09-21 持仓记录核验

`holding_review.py --model <algorithm>_<execution>_seed<seed>` 顺序检查已完成的四个长区间回放，
每个模型完成独立核账、动作/成交核验后才发布至现有结果页。结果名称以 **RL持仓核验** 开头。
记录存于 `D:/database/sector_rl/long_range_2019_2026_08_v5/holding_review`，
前端沿用 `total_record/summary_<run_tag>.json`、`bs_dialy` 和组合曲线分区。
`frontend_export.py` 以后导出的v5回放也会包含板块事件与年度表；不改模型的核心源码hash。

必须遵守以下报告口径，防止重复出现统计错误：

- 板块事件从空仓后的首次买入到完全清仓；中途买入/部分减仓不结束、不重置。FIFO匹配片段不是板块事件。
- 用户的“一个月”按 `entry_date + DateOffset(months=1)` 判定；报告同时列自然日与交易日。
  当前满月只是审计条件，原v5无此硬约束，不能描述成已训练或已强制满足。
- 未平仓事件没有清仓日期，另填估值日期；毛盈亏为卖出现金+期末市值−累计买入金额。
  市值只标记一次；扣已发生手续费；滑点已包含在成交价中，不能再扣。未来卖出成本不预扣。
- 事件的已实现/未实现盈亏按平均成本拆分，买入费用按已卖份额分配，两者相加必须等于总事件净盈亏。
  全部事件净盈亏必须与最终NAV−初始资金闭合，累计买入额收益率不能称资金年化回报。
- 只有份额≤1e-8且价值≤1e-4元的数值残量才按清仓处理；有经济价值的小尾仓不能冒充清仓，
  也不能靠强制留尾仓到满月宣称RL学会长期持仓。
- 连续年度收益从上年最后净值开始计算，不能从本年首日净值开始而漏记跨年首日收益。
  年度回报连乘必须与全期回报一致，账户不逐年重置。
- close 的BT账本为决策前快照，本日收盘订单下一推进才确认；按 `order.date < snapshot.date` 对账。
  next_open 使用 `<=`；逐日持仓起始日须用真实成交日，不能用订单回调日。
- 执行核验通过不等于交易有效；风控卖出、普通策略卖出、零动作仍发生的交易必须分开。
  风控小单虽符合小数交易/比例手续费假设，不代表RL主动低吸高抛。
- 2019–2021为训练期回放，2022参与选模；全期收益不能当独立样本外结果。
  长区间4个模型最大回撤均超过30%，未满足用户的风险目标。

此次初步v6留尾仓方案未验收、未采用；代码归档至项目 `temp/rl_v6_min_hold_unaccepted_prototype`，
一次试运行保存在 `D:/database/sector_rl/min_hold_2019_2026_08_v6`；其未验收摘要与早期重复导出摘要
移至长区间目录的 `prior_export_debug`，不混入正式结果页。不能从该归档启动旧的训练/归档脚本。

新增测试：`test_holding_records.py` 验证部分减仓、开放周期估值、清仓再开仓、超卖拒绝、跨年收益。
本次26项记录/执行/加载相关测试通过；全套中的既有训练测试在本机torch反向传播发生Windows
原生access violation，两次复现（含限定2线程），未宣称全套通过。该问题未改动冻结权重；
未来正式重训前须先解决。详见 `temp/rl_holding_full_tests.log`。

本目录独立复制v4并修复执行语义。原 `rl_sector_allocator` 的权重与回测保留用于追溯；不能把旧模型直接套入新执行器并称为原模型结果。实施记录见 `docs/板块RL_v5修复评估.md`。

## 固定研究契约

后续成本输入审查在 `holding_review/decision_explanation/report.md`：四模型7416次历史动作恢复一致。
原v5已经输入gross floating_pnl及账户已实现/未实现收益，不能再次声称完全没有成本/盈亏信息。
2026-09-21用户授权新增含费成本状态和输入组权重，独立实现于相邻目录
`rl_sector_allocator_v6_cost_state`；v5核心hash/权重/交易保留不变。新模型维度和标准化不同，
不能直接替换v5输入或用事后局部干预收益冒充重新训练后的结果。

### 事后调仓效果与延迟成交研究（2026-09-21）

`adjustment_effect_review.py --model <name>` 按四个冻结模型逐个分析已有交易；
`finalize_adjustment_effect_review.py` 核验单笔与整批现金/市值效果闭合后汇总，并将研究文件路径
附加至原结果页记录。输出在长区间目录 `holding_review/adjustment_effect/`，原交易/指标不改。
`adjustment_delay_review.py --model <name>` 另比较固定原信号和份额延后1/3/5交易日成交。
模块运行仍使用 `sys.path.append('backtrader')`，不得遮蔽第三方包。

后续维护必须保留以下口径，避免把研究偏差当成模型能力：

1. 加仓与保留现金比较，减仓与继续持有比较；按实际成交日（非简单决策日期）起算5/20/60交易日。
   次日开盘成交必须包括成交当天开盘至收盘的路径。报告中的局部回撤不是全期最大回撤。
2. `policy_size` 与 `risk_size` 分开。不能将初始建仓、强制风控卖出、单边市场上涨归因于RL主动调仓。
3. 滑点已包含在成交价，手续费按普通成交份额分摊。期末双方按市值估值，不能只对一边虚构清仓费；
   额外一边摩擦仅作压力情形，不冒充已执行订单或实际往返收益。
4. 观察期不足保持删失，不缩短窗口，也不能读取报告截止日之后的行情。重叠事件收益不能相加为策略收益。
   按交易日聚合并做时间块重采样；少于20个活跃日期不报置信区间，区间也不是多重比较校正后的证明。
5. 整批反事实从相同必要风控后的账户出发，之后冻结两边持仓；这不是RL闭环回放。卖出减回撤还要与
   同金额按可卖持仓比例减仓比较，加仓赚钱还要看同期等权市场，避免混淆降敞口/市场上涨和模型优势。
6. 延迟比较必须保持**共同终点**和原份额，重算延迟价格的成本；不能给延迟组多几天上涨窗口。
   固定延迟不是等到事后最优价格。逐笔价格改善不代表账户能成交，必须保留现金、涨跌幅、仓位上限、
   换手等不可行标记和有效样本覆盖率；当前延迟研究未重算完整目标投影/相对死区/后续RL反馈，不能直接部署。
7. 样本包含训练段和已查看时段，概率为历史重构；2024后研究继承早期仓位，不标为独立样本外证明。

本轮新增8项成本、卖出机会成本、路径回撤、区块抽样、延迟共同终点及成交可行性测试；
共34项非训练测试通过。未重跑已知存在本机torch原生崩溃的训练测试，未重训或修改冻结核心文件。

- 90个881板块指数代理、小数份额；持续Backtrader实例与Gym逐日握手。
- 2017–2021训练、2022选择。2023和2024–2025已在旧研究查看过，本轮仅为修复后复核。
- 上游六列概率为三周期波谷看涨/波峰看跌的历史重构，`evaluation_eligible=false`。
- 初始底仓80%、平均仓位尽量≥80%、总仓位上限95%、单板块10%、日买卖成交额之和/NAV≤20%。高仓位是实盘约束，不能作为alpha。
- 买卖单边手续费0.03%、不利滑点0.5%。涨幅>9.8%禁买可卖，跌幅<−9.8%禁卖可买；等于阈值可交易。
- `close`为完整日频特征同收盘成交的理想化假设；`next_open`使用前日目标、次日开盘价及相对前收的涨跌幅。
- 30%回撤与80%平均仓位是验证筛选条件，不是每日硬限制或未来保证。不使用旧ZXW盈利卖出、阶梯减仓或补仓规则。

## 修复与防回归

1. 风险卖出只计算恢复上限的最低必要参考金额，优先占用换手；禁卖或换手不足须记录未解决超限。不能因为一点总仓位超限就放行所有小卖单。
2. 普通目标差门槛为 `max(deadband, relative_deadband * max(current_weight, target_weight))`，默认0.0001与0.05。普通最终成交额还须≥NAV×0.0001；1000万元时为1000元。必要风险减仓可低于普通最低额。
3. 过滤和缩放后重新闭合买卖、现金、敞口与费用，不能过滤小买单却保留所有小卖单而过度降仓。
4. 单板块风险求根的浮点残差不能散布为其他板块的假风险卖单。单板块上限必须计入本批普通交易费用对NAV的收缩；不能预留全天最大换手费用而过卖。总敞口由普通订单预算闭合，费用不可重复预卖。
5. 小数清仓最终数量以BT真实持仓封顶，避免金额/价格舍入多卖1e-18份。不要通过放宽负仓阈值掩盖问题。
6. 订单保存 `risk_size`（非负）、`policy_size`（带符号），带符号实际数量等于 `policy_size-risk_size`。必要风控和普通调仓可能同笔卖出；普通卖出也不等于RL主动看跌，next_open还会受到隔夜价格漂移影响。

后续修改 `environment.py`、`execution.py`、`policy.py` 或 `config.py` 后，旧训练包会因核心源码hash不符拒绝加载。必须重新版本化和验收，不能跳过hash验证。新报告/接口文件可以独立更新。

针对性检查：最小风险卖出、两类仓位上限、过滤后配对买卖、方向限制、600组随机订单、300组集中仓位配对交易、500组小数清仓，以及双成交方式真实BT压力核账。历史失败目录保留，不覆盖已记录失败证据。

## 模型与数据

快照 `D:/database/sector_rl/881_v3_exposure80`；3711维输入，90×41板块/持仓特征、5市场特征、16账户特征。91维连续动作提议现有仓位上的调整，前90维最大±2个百分点，末维总敞口最大±5个百分点；投影风险约束。零动作保持现有仓位。

每个episode从现金经BT建立80%底仓，费用全部入账，建仓后才交给RL。LSTM在新episode重置。收盘模式BT通过下一次推进确认前一收盘成交，逐日快照和订单的经济成交日期不同；审计必须按各自时序重建，不能简单同日期合并。

奖励保持v4：100×[净对数收益−0.5×回撤加深−0.0005×换手−0.01×平均仓位不足势函数增量]。净值已扣摩擦，不能再扣一遍手续费/滑点。平均仓位含初始空仓快照。

PPO与LSTM-PPO各2模式×3种子11/29/47，各8192步；保存4096/8192检查点。2022选择顺序：平均仓位≥80%且DD≤30%合格优先，然后超限幅度、净收益、回撤。未达标候选明确标记；8192步是比较预算，不代表收敛。

## 产物

- `D:/database/sector_rl/training_v5/<algorithm>/<mode>/seed_<seed>`：selected.zip、final.zip、优化器、随机数状态、完整训练配置、schema/代码映射、标准化、数据hash、源码快照、Git版本和MLflow记录。
- `D:/database/sector_rl/evaluation_v5`：训练前协议、冻结选择、全部迁移/重训/基线结果、report.md、index.html、summary.csv、comparisons.json、MLflow映射。
- `D:/database/sector_rl/trade_review_v5/index.html`：全部检查点/评估的逐笔页面；包括金额、现金/成本/PnL、规则时序、动作投影、零动作对照、短期反向交易标记。
- `D:/database/sector_rl/checks_v5`：真实BT双模式压力验收与原异常的同账户复现。

评估按原v4、同一旧权重迁移v5、重训v5比较；另提供同执行的85%等权和80%初始持有基线。初始持有基线不再调仓，仓位会随市场漂移。只看收益不能判定改进，还需仓位、成本、回撤及跨年稳定性。

## 推理、可配置回放和续训

`run_config.json`可修改算法、成交方式、种子、模型包和风险/成本参数。`seed=null`读取该算法/模式的2022冻结选择；覆盖配置会记录 `config_changes`，不会自动重训。完整90板块和固定特征順序是必须条件，不能按前端任意子集执行。日期超出快照须明确报错。

```python
import sys
sys.path.append('backtrader')
from models.rl_sector_allocator_v5.model import PolicyBundle, continue_training
from models.rl_sector_allocator_v5.training import ROOT
from models.rl_sector_allocator_v5.experiment import read

seed = read(ROOT/'ppo/frozen_selection.json')['next_open']['seed']
bundle = PolicyBundle(ROOT/'ppo/next_open'/f'seed_{seed}')
# obs = bundle.observation(sector_frame, position_frame, market_dict, account_dict)
# output, state = bundle.suggest(obs, date, state=state, episode_start=False,
#                                save_to='D:/database/sector_rl/inferences/一个新目录')
# 新账户episode_start=True；LSTM持续推理传入上次返回的state。
# continue_training(bundle.folder, 'D:/database/sector_rl/一个新续训目录', steps=8192)
```

每次推理可保存观测、动作、LSTM状态、schema、标准化、模型版本和训练截止日。`confidence=null`，连续动作不是成功概率。`risk_level`是约束使用率；订单数量仍由执行层计算。

续训从final.zip保留优化器、在原训练段开启新episode；新目录和独立MLflow run，不覆盖已冻结选择。步数为512的正整数倍。MLflow pyfunc输入是规范化observations及显式hidden/cell/episode_start，输出动作与新状态；每批每行是独立账户。

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -m pytest backtrader/models/rl_sector_allocator_v5 -q
.venv/Scripts/python.exe -c "import sys,runpy; sys.path.append('backtrader'); runpy.run_module('models.rl_sector_allocator_v5.runner',run_name='__main__')" --start 2024-01-01 --end 2025-12-31 --name RL_v5回放
```

注册ID `rl_sector_allocator_v5`；网页仅回放已训练模型，训练/续训走独立脚本。旧API进程需重启加载注册项，不自动停止未知后台任务。研究结果不自动推广实盘。

## 本轮验收结果

已完成26项测试、12次训练、84组评估和96组逐笔审计（288831笔/30036日），执行问题0。MLflow实验28，父run `df809e9e3d584237adea6c10e6a8f27c`；12个Logged Models均经独立新进程加载。注册回放、覆盖参数、前端导出、推理元数据与PPO/LSTM各512步续训验收通过。

PPO next_open按2022选择seed29/4096步，加载URI `models:/m-3ba4f8dc9c224355a44dbbb1eea5a666`。2024–2025收益41.34%、回撤22.15%、平均仓位84.50%，相同执行85%等权基线37.35%、23.65%、84.41%；2023仍落后基线，不能称稳定优势。模型与结果保留研究用途，原v4不替换。
