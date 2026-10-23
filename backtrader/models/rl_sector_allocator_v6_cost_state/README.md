# RLv6 持仓成本状态与输入组权重

本目录独立复制v5执行链路，新增状态/尺度/权重。不是已放弃的v6留尾仓原型。
不覆盖旧模型、不使用“盈利20%才卖”等旧规则、不强制延迟、不靠残仓制造满月持仓。

## 输入与权重

每板块35个原市场/概率特征，加19个持仓状态，末列仍是valid；90板块加21个市场/账户输入，
总计4881维。新增含费清算净收益、板块累计已实现净收益、持仓周期已实现收益、单位化持仓收益、
单位化收益峰值和回撤、上次买卖价格距离/间隔/有效标记、剩余可加板块额度。

`input_weights.json`提供balanced、pnl_cost_2x、pnl_cost_4x三组。market/probability/position/pnl/cost/risk/time
独立设置。固定经济尺度在`feature_config.py`，按“先尺度化、裁剪，再乘组权重”进入编码器。
组权重存于模型buffer及normalization/training_config，加载检查一致性，推理不能另套权重。

放大输入不保证提高重要性，网络可以学习抵消，过大会导致Tanh饱和。必须比较同schema同种子同预算
的均衡组和增强组，并检查真实行为及局部响应；不能直接把旧v5的3711维模型喂入4881维新状态。

## 成本与防回归

- BT实际成交价已经包含滑点。剩余成本包含按比例分摊的买入手续费，不重复加滑点。
- 部分卖出按卖出前成本比例分摊成本，卖出手续费扣在已实现收益；剩余浮盈与已实现利润不重复。
- 板块已实现净收益采用买入费用随卖出份额分摊的成本口径。原账户级realized_pnl_ratio保留BT旧约定：
  买入手续费发生时即计入账户损益，账户unrealized为未含剩余买入费的浮盈。因此两层已实现数不可直接相加，
  两层各自的“已实现+未实现”均与NAV闭合；新增cost_book校验使用含费成本口径。
- 净清算收益用当前价×(1−卖出滑点)×(1−卖出佣金)−剩余含费成本。此项是预计清算价值，
  当日交易账本不因此发生虚构卖单；它也不是保证可成交的报价。
- 单位化持仓收益以市场价格变化串联，新增投入/取出份额不制造收益，交易摩擦记入净值；
  因此加仓摊低均价不会重写历史峰值或抹掉回撤。逐日为收盘路径，不冒充盘中极值。
- 完整清仓后重开重置周期状态，但保留该板块episode累计已实现损益。episode重置全部清零。
- 每个观测核对独立成本账本份额与BT一致，初始资金+累计已实现+剩余未实现与总净值闭合。
- next_open先收到真实开盘成交再按当日收盘标记；close的原成交在下一推进确认，须沿用原快照时序。
- valid不能随权重放大；风险和实际仓位使用原账本，不能误用尺度化后的仓位执行交易。
- 回测导出中未卖出的持仓没有平均卖价，pandas会将缺值转换为NaN；转成JSON前必须明确转为null，
  并在写出大文件前检查摘要可序列化。不能允许NaN导致整条结果页记录保存失败。
- 从旧版复制辅助CLI后必须检查写入目录：v6的基线和压力检查分别写baselines_v6_cost_state、
  checks_v6_cost_state，禁止沿用v5输出目录覆盖旧研究。读取冻结v5数据或模型作对照不在此限。

## 训练与验证

协议在`research_protocol.json`：2017–2021训练，2022只用于选择检查点/权重，后期均属已查看复核。
PPO seed29与LSTM-PPO seed11，双成交方式，3权重×8192步，顺序运行逐项自检。每算法暂一个种子，
不能把初筛称为稳健结论。平均仓位80%与回撤30%仍为选择目标，非每日硬风控；执行约束保持v5。

生产`.venv`中PyTorch 2.11.0+cu128连最小CPU反向传播也发生Windows access violation；
关闭MKLDNN/多线程、换Python3.10.11仍失败。隔离目录`D:/database/sector_rl/research_runtime_py31011`
使用Python3.10.11和独立PyTorch2.8.0+cpu通过反向传播、PPO/LSTM训练/加载/续训测试，未改生产依赖。
该运行时借用原环境其他site-packages，模型元数据保存实际依赖版本。重建请按元数据安装匹配依赖，
不能仅复制Python.exe后宣称独立可移植环境。

命令示例（项目根运行）：

```powershell
$env:PYTHONIOENCODING='utf-8'
D:/database/sector_rl/research_runtime_py31011/python.exe -m pytest backtrader/models/rl_sector_allocator_v6_cost_state -q
D:/database/sector_rl/research_runtime_py31011/python.exe -u backtrader/models/rl_sector_allocator_v6_cost_state/run_training_series.py
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy; sys.path.append('backtrader'); runpy.run_module('models.rl_sector_allocator_v6_cost_state.review',run_name='__main__')"
```

## 保存及复用

训练包位于`D:/database/sector_rl/training_v6_cost_state/<algorithm>/<mode>/<profile>/seed_<seed>`，
保存selected/final/checkpoint模型、优化器、RNG、schema、标准化/组权重、源码快照、依赖、训练日期与验证账本。
评估在`D:/database/sector_rl/evaluation_v6_cost_state`，含逐笔交易、含费成本、逐日持仓、独立审计、CSV和选择记录。
2022选择的四模型会将2024–2026.08连续回放保存至现有结果页；不是自动替换生产回测模型。

`model.PolicyBundle`可加载并用`suggest`推理；`observation`要求完整固定顺序市场、持仓、账户状态。
持仓状态须由真实成交维护，不能将未知成本/已实现收益一律填0伪造实盘状态。
LSTM连续账户必须保存和传回hidden/cell，首日显式episode_start。

## 2019–2022重复学习研究

新增独立训练入口`repeat_training.py`，按8192/32768/65536/131072步持续训练，2023选检查点。
完整方案、输出位置及检查点加载导致随机流重置的防回归说明，见[REPEAT_LEARNING.md](REPEAT_LEARNING.md)。
本实验不覆盖上述2017–2021权重实验的模型、协议或回测记录。
