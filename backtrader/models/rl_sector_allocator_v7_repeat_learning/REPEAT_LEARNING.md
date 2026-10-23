# LSTM-PPO固定历史重复学习

用户确认的研究：2019–2022反复训练，2023验证选择，之后冻结参数复核2024–2026年8月。
当前仅LSTM-PPO，seed11，依次执行next_open、close，输入和执行仍沿用v6输入及奖励，修复执行费用闭合边界，不覆盖旧模型。

## 实验协议

- 从新参数初始化，避免旧权重隐含2017–2018训练经历。市场标准化单独沿用冻结的2017–2021统计量，
  不在这轮同时调整输入尺度，也不利用2023以后的统计量。
- next_open固定pnl_cost_2x，close固定pnl_cost_4x，均为上轮已确定的配置；不根据新后期结果换权重。
- 一轮完整2019–2022区间、两轮随机252步连续窗口循环。日期顺序不打乱；episode边界重置账户和LSTM记忆，
  保留策略参数与优化器。日频同日收盘仍是原研究成交假设，不声称真实盘前即可取得最终收盘特征。
- 同一条训练路径依次保存8192、32768、65536、131072步，逐项验证后继续。
- 只以2023选择：先平均仓位≥70%、回撤≤30%，再扣成本收益；均不合格时按超限程度排序并标记未达标。
- 2024–2025、2026前8月独立起点回放，以及2024年初至2026年8月连续回放，仅在选择冻结后执行。
- 8192步也在本轮相同日期/窗口训练，作为增加预算的直接对照。原v5作为另一独立模型参考。
- 后期数据已查看，概率为历史重构，每模式只有一个种子；结果不作为盲测或直接升级实盘的依据。

## 执行与保存

使用隔离解释器，生产PyTorch环境未修改：

```powershell
$env:PYTHONIOENCODING='utf-8'
D:/database/sector_rl/research_runtime_py31011/python.exe -m pytest backtrader/models/rl_sector_allocator_v7_repeat_learning/test_repeat_training.py -q
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v7_repeat_learning.repeat_training',run_name='__main__')"
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v7_repeat_learning.repeat_review',run_name='__main__')"
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v7_repeat_learning.repeat_archive',run_name='__main__')"
```

训练输出：`D:/database/sector_rl/training_v7_repeat_2019_2022`。
报告、评估与CSV：`D:/database/sector_rl/evaluation_v7_repeat_2019_2022`。
每个训练检查点导出独立模型包，完整保存参数/优化器、RNG、输入schema、权重、标准化、费用和源码。
模型包可以重新加载推理。续训从新的训练episode恢复，账户与hidden/cell重置；没有保存BT的中途账户，
因此不能声称恢复到完全相同的中途训练轨迹。标准化、特征顺序和板块顺序必须使用包内版本。

结果页搜索“LSTM循环学习”，8条连续回放分别对应两种成交模式×四个训练预算；是否2023选定另行标记。
MLflow实验名为“881板块RL_v7_LSTM_2019至2022重复学习”，含实际可加载模型，不只建立空run。

## 防回归

1. SB3的`load()`会重设全局随机种子。训练中的检查点重载验证必须保存/恢复Python、NumPy、PyTorch RNG，
   避免验证本身改变后续探索序列。`test_checkpoint_load_does_not_reset_training_random_stream`验证真实load行为。
2. 不能用2022同时训练和选模型；本实验配置、MLflow标签和结果选择全部使用2023。
3. 随机窗口只能随机起点，窗口内部日期严格递增，且终点不得越过2022；每轮初始资金和历史记忆重置。
4. 各检查点必须沿同一训练路径递增步数，不可重新从头训练后仍称为“继续学习”。验证使用独立环境和独立记忆。
5. episode初始建仓、正常调仓和风险减仓沿用原账本规则；学习预算实验不能顺便改动费用、奖励、成交或仓位约束。
6. 所有研究输出写本实验独立目录，不能覆盖上轮v6或v5记录。更改协议需要新研究目录。

## 本轮执行修复

原费用固定点计算没有扣除已经计划执行的普通卖出，板块恰在仓位上限且减仓恰到门槛时，
预卖费用使普通卖出不达门槛，费用又消失，导致64轮迭代来回震荡。
v7计算单板块风险减仓时，用同批最终普通卖出抵扣普通费用引起的额外上限收缩，
抵扣上限为max_weight×普通费用，不能抵扣账户已经存在的超限。联合验收费用和普通卖出均收敛。
保留现金、份额、换手、涨跌方向与仓位检查，不放宽安全断言；全局初始超限仍走原必要风险卖出。
回归例：1000万NAV、一个板块100万仓位，目标从10%降至9.5%，同时另一板块加0.5%。
普通减仓已覆盖费用导致的仓位上限收缩，不应产生额外风险预卖而阻断正常轮动。

原v6重复训练约4万步因该错误自动中止，记录在training_v6_repeat_2019_2022/aborted.json。
本轮所有检查点均从头采用修复后执行版本，不把中断前后不同执行结果拼接为一条训练曲线。
用户放宽的是平均仓位验收线70%，初始80%和奖励目标80%保留；不是每日70%硬性底仓。
真实失败账户保存于fee_failure_fixture.json；回归测试验证不能将已有风险卖出抵扣掉。
最终修复通过24项测试、10000个门槛边界场景，以及3000个真实失败账户目标扰动场景。
