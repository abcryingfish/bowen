# LSTM-PPO固定历史重复学习

> 此入口的长训练因普通减仓/费用风险预卖迭代震荡而自动中止，未产生完整结果。
> 已转至独立`../rl_sector_allocator_v7_repeat_learning`修复后从头训练，用户验收仓位改为70%。
> 不再继续执行本文件下方旧命令。下方保留中断研究协议供追溯。

用户确认的研究：2019–2022反复训练，2023验证选择，之后冻结参数复核2024–2026年8月。
当前仅LSTM-PPO，seed11，依次执行next_open、close，输入和执行仍沿用v6，不覆盖旧模型。

## 实验协议

- 从新参数初始化，避免旧权重隐含2017–2018训练经历。市场标准化单独沿用冻结的2017–2021统计量，
  不在这轮同时调整输入尺度，也不利用2023以后的统计量。
- next_open固定pnl_cost_2x，close固定pnl_cost_4x，均为上轮已确定的配置；不根据新后期结果换权重。
- 一轮完整2019–2022区间、两轮随机252步连续窗口循环。日期顺序不打乱；episode边界重置账户和LSTM记忆，
  保留策略参数与优化器。日频同日收盘仍是原研究成交假设，不声称真实盘前即可取得最终收盘特征。
- 同一条训练路径依次保存8192、32768、65536、131072步，逐项验证后继续。
- 只以2023选择：先平均仓位≥80%、回撤≤30%，再扣成本收益；均不合格时按超限程度排序并标记未达标。
- 2024–2025、2026前8月独立起点回放，以及2024年初至2026年8月连续回放，仅在选择冻结后执行。
- 8192步也在本轮相同日期/窗口训练，作为增加预算的直接对照。原v5作为另一独立模型参考。
- 后期数据已查看，概率为历史重构，每模式只有一个种子；结果不作为盲测或直接升级实盘的依据。

## 执行与保存

使用隔离解释器，生产PyTorch环境未修改：

```powershell
$env:PYTHONIOENCODING='utf-8'
D:/database/sector_rl/research_runtime_py31011/python.exe -m pytest backtrader/models/rl_sector_allocator_v6_cost_state/test_repeat_training.py -q
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v6_cost_state.repeat_training',run_name='__main__')"
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v6_cost_state.repeat_review',run_name='__main__')"
D:/database/sector_rl/research_runtime_py31011/python.exe -u -c "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v6_cost_state.repeat_archive',run_name='__main__')"
```

训练输出：`D:/database/sector_rl/training_v6_repeat_2019_2022`。
报告、评估与CSV：`D:/database/sector_rl/evaluation_v6_repeat_2019_2022`。
每个训练检查点导出独立模型包，完整保存参数/优化器、RNG、输入schema、权重、标准化、费用和源码。
模型包可以重新加载推理。续训从新的训练episode恢复，账户与hidden/cell重置；没有保存BT的中途账户，
因此不能声称恢复到完全相同的中途训练轨迹。标准化、特征顺序和板块顺序必须使用包内版本。

结果页搜索“LSTM循环学习”，8条连续回放分别对应两种成交模式×四个训练预算；是否2023选定另行标记。
MLflow实验名为“881板块RL_LSTM_2019至2022重复学习”，含实际可加载模型，不只建立空run。

## 防回归

1. SB3的`load()`会重设全局随机种子。训练中的检查点重载验证必须保存/恢复Python、NumPy、PyTorch RNG，
   避免验证本身改变后续探索序列。`test_checkpoint_load_does_not_reset_training_random_stream`验证真实load行为。
2. 不能用2022同时训练和选模型；本实验配置、MLflow标签和结果选择全部使用2023。
3. 随机窗口只能随机起点，窗口内部日期严格递增，且终点不得越过2022；每轮初始资金和历史记忆重置。
4. 各检查点必须沿同一训练路径递增步数，不可重新从头训练后仍称为“继续学习”。验证使用独立环境和独立记忆。
5. episode初始建仓、正常调仓和风险减仓沿用原账本规则；学习预算实验不能顺便改动费用、奖励、成交或仓位约束。
6. 所有研究输出写本实验独立目录，不能覆盖上轮v6或v5记录。更改协议需要新研究目录。
