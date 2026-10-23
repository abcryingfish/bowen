# 板块 Optuna 预测能力研究

用户明确授权调参后使用本入口；每日信号 Skill 不调用。独立入口
`ZXW因子/板块峰谷机器学习/sector_optuna_prediction_research.py` 从原方法重训代码复制，
不修改原训练器或日更业务逻辑，不自动晋升模型。

## 本轮研究范围

冻结来源为原方法重训 `D:/database/sector_peak_valley_ml/retraining/20260917_155739`，
父 Run `6380b24c826c4d0a9db9059ca08a1617`。全部输入在使用前校验原快照哈希，
包括保留无除权事件股票后的修复输入。新输出位于 `D:/database/sector_peak_valley_ml/optuna_research/<时间戳>`。

- 调参组：成分广度 `constituent_breadth`、龙头扩散 `leader_diffusion`、市场状态 `market_state_conditioned`。
- 18 个 LGBM study（3 组 × 6 目标），每个 24 次试验，包含原参数作为 trial 0。
- 技术大组、顶层组合各 6 个 Ridge study，每个 32 次试验，包含 alpha=1000 作为 trial 0。
- 共 30 个 study、816 次试验；不剪枝，不 early stopping，全部使用完整窗口和完整当日截面。
- 其余 120 个 LGBM 保留既有模型与真实 OOF，记录来源子 Run；不把复用模型冒充本次训练。
- 参数锁定后，重训 18 个受影响 LGBM、12 个 Ridge 和 3 个概率模型；形成完整 153 模型候选包。
- 概率层仍用原 PolynomialFeatures + LogisticRegression 参数，仅根据新的顶层 OOF 重拟合。

## 搜索参数

| 模型 | 参数 | 搜索范围 | 原参数 |
|---|---|---|---|
| LGBM | n_estimators | 120 / 180 / 300 | 180 |
| LGBM | learning_rate | 0.02–0.08，对数采样 | 0.04 |
| LGBM | num_leaves | 15 / 31 / 63 | 31 |
| LGBM | max_depth | 5 / 7 / 9 | 7 |
| LGBM | min_child_samples | 100–800，对数整数采样 | 200 |
| LGBM | reg_lambda | 0.1–20，对数采样 | 1.5 |
| LGBM | colsample_bytree | 0.65–1.0 | 0.85 |
| Ridge | alpha | 1–100000，对数采样 | 1000 |

其余保持原值：huber 目标、subsample=0.85、subsample_freq=1、reg_alpha=0.1、max_bin=127、
确定性设置、特征顺序和固定目标组选取策略。随机种子按原组序号/目标/年份公式固定，
不把 seed 当成可优化参数。Optuna 使用 TPESampler(seed=20260917, n_startup_trials=8)。

参数数量有意控制：本轮检验模型复杂度、学习速度、正则化和抽取特征比例；
不是全 138 个 LGBM 大规模逐个搜索，也不改目标或加入新特征。

## 时间隔离与选参规则

| 层 | 选参验证数据 | 选参必须完成的时间 | 固定参数后生成的 OOF |
|---|---|---|---|
| 受影响 LGBM | 2017、2018 两个年度窗口 | 2019 年开始前 | 2019–2022 |
| 技术 Ridge | 2019 年 6–7 月、8 月起的两个窗口 | 2020 年开始前 | 2020–2022 |
| 顶层 Ridge | 2020 年 6–7 月、8 月起的两个窗口 | 2021 年开始前 | 2021–2022 |

每个窗口的训练截止均在验证开始前隔离 43/45/60 个交易日。
选参验证尾部也必须在下一层第一次 OOF 年份开始前完成未来标签确认，因此 8 月起窗口并不延伸到年末。
对所有目标都必须根据真实交易日历截断，不能仅按公历月份或目标非空判断成熟。

技术 Ridge 在 2019 年只做选参，不为该年生成或补填技术大组 OOF；顶层 Ridge 在 2020 年只选参，
不为该年生成最终组合 OOF。该约束保证下一层不会接收到通过它自己的标签选过参数的输入。

搜索目标为：

`两个窗口的每日截面 Rank IC 均值 - 0.15 × 两窗口 IC 标准差（ddof=0）`。

按预先锁定规则，只有综合目标超过原参数 **0.001**，且任何单窗口 IC 不比原参数低超过 **0.005**，
才接受调参结果；从合格试验中取目标最高者。没有合格试验就保留原参数。
阈值是本轮保守筛选规则，不是统计显著性判定。不得看到 2023 年后结果再修改阈值或挑选目标。

2017–2018 年离当前较远，是本轮为保留原层级 OOF 而采用的严格时序方案。
若后续需要近年选参，应另建嵌套滚动验证与训练年份安排，不能将近年选出的参数反向作用于更早 OOF，
然后宣称这些 OOF 仍未见过未来标签。

## 评价与局限

- 原参数同方法重训为主要对照；原生产模型为额外对照。全部使用相同修复输入和成熟标签。
- 参数全部锁定后，评价 2021–2022 顶层 OOF、2023 年起的历史测试，各目标/年份分别报告。
- 2021–2022 OOF 报告尾部也截到 2023 年前已成熟的日期。
- 指标：每日截面 Rank IC、有效天数、MAE、RMSE；概率层 log loss、Brier、accuracy。
- 六目标均值先在同一交易日合并，再计算配对差异；以 60 个连续交易日块做 2000 次
  circular block bootstrap，报告 IC 差的描述性 95% 区间，不将跨股票的每一行视为独立样本。
- 60 日块仍是一种相关性处理假设，不等于严格证明收益或前瞻优势。
- 成分快照仍为 2026-08-14 回填历史，具有时点偏差；既有特征审计/固定组选取的历史研究影响仍存在。
- 2023 年后已被前次研究看过，不是新的盲测。研究结论只能说固定历史输入上的相对表现。
- 本轮 IC 针对峰谷强度变化目标，不是未来收益率 IC，不能直接解释为策略盈利提升。

## MLflow 与运行

实验 `sector_peak_valley_optuna_prediction_v1`，Tracking 使用现有本地 SQLite。
一个父 Run 对应本次完整研究；30 个搜索子 Run 和 33 个真实新训练模型子 Run。
搜索子 Run 记录每次试验目标/分折 IC（step=trial number）和完整 trials JSON；
父 Run 保存 Optuna SQLite，可读取 study 的参数、状态、时间和逐折记录。
完整候选模型包及 120 个复用模型的来源 Run 一并记录；新模型均做 MLflow 保存后重载校验。

```powershell
$env:PYTHONIOENCODING='utf-8'
$env:OMP_NUM_THREADS='4'
$env:OPENBLAS_NUM_THREADS='4'
$env:MKL_NUM_THREADS='4'
$env:MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR='false'
.venv\Scripts\python.exe -u ZXW因子\板块峰谷机器学习\sector_optuna_prediction_research.py --workers 3 --threads 4 --trials 24
```

```powershell
.venv\Scripts\python.exe -m pytest ZXW因子\板块峰谷机器学习\test_sector_optuna_prediction_research.py -q
```

完成须核验所有试验完成、63 个 MLflow 子 Run 完成、33 个新模型重载一致、
生产模型前后哈希不变、完整候选推理与日更实现一致。若验证/测试改善不稳定，保留研究结果，不自动发布。
