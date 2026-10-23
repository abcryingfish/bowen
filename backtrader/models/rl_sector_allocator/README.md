# 881板块强化学习仓位模型

独立研究模型，仅交易冻结映射表中的90个881板块指数，支持小数份额。沿用用户确认的手续费、滑点、成交时间及方向性涨跌限制；买卖和目标仓位由策略决定，没有原ZXW策略的止盈门槛、阶梯减仓或补仓规则。

实施进度与验收见 `docs/板块RL逐项实施与验收.md`。首轮研究、冻结评估、MLflow可加载模型、注册回放与续训接口已完成；这不代表已具备实盘收益优势。

## 训练数据

- 当前快照：`D:/database/sector_rl/881_v3_exposure80`。
- 2017–2021训练，2022选择；更早数据只用于特征预热，不参与标准化拟合。
- 2023和2024–2025在选模冻结后评估。上游概率为最终模型历史重构，存在上游拟合偏差；不能把这些结果称作无偏盲测。
- 35项板块市场特征、6项持仓状态、5项板块市场基准、16项账户状态；90板块共3711维。账户最后两项是本episode累计平均仓位和观测天数/252。排列以模型包 `feature_schema.json` 为准。
- 无效板块通过掩码过滤。板块指数是研究交易代理，并非可直接成交的证券。

## 环境与动作

每个episode保持一个BT实例，Gym发出动作后BT推进一个交易日，再把成交后持仓、现金及估值交回Gym。禁止另写一个价格乘仓位的模拟器替代训练执行层。

v4使用91维连续动作：前90维提议每板块相对现有仓位最多±2个百分点的调整，末维提议总敞口最多±5个百分点的调整；投影到单板块、总仓位和普通变化幅度范围。零动作保持当前仓位，不每天重新构造组合。被动超限时风险层可突破普通变化幅度。v1/v2/v3保留为诊断，不能在v4执行语义下直接加载。

交易约束在 `config.py`，初始底仓80%、单板块10%、总仓位95%、每日买卖成交金额之和/调仓前净值≤20%。普通逐板块权重差0.5个百分点以内不调仓；明确的组合仓位变化和必要风险减仓例外，避免90板块分摊后全部被过滤。过滤后按最终订单、手续费和滑点复核敞口，不能只校验目标之和。价格变化或禁卖仍可能导致被动超限，账本如实记录。

买卖各0.03%手续费和0.5%不利滑点；允许滑点成交价超出当日OHLC，不允许BT偷偷把滑点夹回日内范围。>9.8%禁买但可卖，<−9.8%禁卖但可买，等于阈值允许。初始底仓按有效板块等权，通过BT分批建立；初始阶段仅豁免普通小额死区，其他成本与约束全部执行。建仓到目标误差0.2个百分点内或最多10日后交给RL，实际未达目标时不会补出虚假持仓。

`close` 使用完整当日特征及同日收盘成交，属于理想化时间假设。BT通过COC在下一次推进回报前一天的收盘成交，因此 `ledger.parquet` 是逐次决策快照；当天收盘成交的费用出现在下一条快照，`orders.parquet` 则保留经济成交日期。`next_open` 只用上一日决策，按本日开盘与上一收盘判断方向限制，不得读取本日收盘来判断是否可以开盘交易。

奖励 = 100 × [净对数收益 − 0.5 × 回撤加深 − 0.0005 × 实际换手 − 0.01 × 平均仓位不足势函数增量]。势函数为 `观测天数 × max(0, 0.8 − 平均仓位)^2`。均值包含初始空仓快照；恢复目标时可返还前期仓位惩罚。净值已扣真实交易摩擦，奖励不重复扣手续费/滑点。30%回撤与80%平均仓位是验证目标，不是收益保证或每日硬仓位限制。

期末不强制平仓，末日不新下单。每个episode从现金开始完成固定建仓，建仓的全部成本和净值纳入报告；RL在建仓后开始操作。LSTM记忆在接手时重置，验证为冷启动。持有不动对照采用相同建仓后不再下单，仓位随市场被动漂移；另有恒定目标权重和概率换仓基线。行为分类记录浮亏/下跌加仓和盈利减仓，但不把这些硬编码为交易规则。

## 模型与首轮预算

板块共用41→16→8的特征编码器，按固定代码顺序拼接账户/市场状态，再映射至128维。PPO接64维策略/价值网络；LSTM-PPO在编码后增加组合级64维LSTM。此处是组合级时间记忆，不是90个独立的板块LSTM。

每种算法、每种成交模式各3个随机种子（11/29/47），每次8192个RL控制的真实BT step，另包含各episode自动建仓的BT推进。初始动作均值接近0，倾向保持底仓；板块动作标准差exp(-1.5)，总敞口动作标准差0.3。首轮预算不代表已收敛，不通过查看后期回测修改本轮参数。保存4096与8192检查点，只用2022排序，先检查平均仓位≥80%且最大回撤≤30%；无合格者保留最佳未达标候选并明确标记。报告全部种子与基线，特别是同底仓持有不动对照。

训练包位于 `D:/database/sector_rl/training_v4/<algorithm>/<execution>/seed_<seed>`：

- `selected.zip`：2022选中的推理模型，包含SB3策略和优化器状态。
- `final.zip`：预算结束时模型，用于继续训练；不一定是验证最优模型。
- `training_config.json`：训练/环境/成本/版本/依赖/Git信息。
- `feature_schema.json`、`normalization.json`：特征顺序、代码映射和训练段标准化。
- `manifest.json`、`data_validation.json`：数据版本与验证结果。
- `code/`：本次运行源码快照，工作区有未提交文件时不能仅靠Git commit复现。
- `rng_state.pt`：PyTorch、NumPy、Python随机数状态。续训需另从新episode重置BT；不宣称可从交易日中间逐位恢复。
- `validation_<steps>/`：动作、成交、持仓、日账本和验证指标。

只加载可信的本地模型文件。模型、特征顺序、标准化和板块映射必须整包使用，不能跨版本混搭。

## 高仓位研究口径与结果

80%以上仓位是贴近用户实盘的约束，不是提高收益的手段。超过80%没有额外仓位奖励；初始80%、总上限95%、平均尽量≥80%的约定不变。主对照为固定85%目标等权；辅助对照为相同底仓持有不动。另只用2022匹配四个选中模型的平均仓位，固定该等权目标后评估2023和2024–2025。后期仓位仍会分化，不能把全部收益差解释为择时能力。

**后续逐笔审计补充：v4功能/账本通过，但交易行为不合格。** 四个收盘模型建仓后完全不交易；风险豁免可能把轻微超限放大成大量减仓，随后回补；选中开盘模型的后期卖出全部集中在2024-10-08隔夜跳涨再平衡。未证明RL学会主动止盈或稳定低吸高抛。详见 `D:/database/sector_rl/trade_review_v4/report.md` 和逐笔可搜索 `index.html`。冻结模型/回测保留用于追溯，修复必须另建执行版本。

修复另见 `../rl_sector_allocator_v5/README.md` 与 `docs/板块RL_v5修复评估.md`：原权重迁移与重训分别记录，不修改本v4冻结结果。不能根据后期复核结果把旧回测重新称为盲测。

结果目录 `D:/database/sector_rl/evaluation_v4`：`report.md`、`summary.csv`、`comparisons.json`、四张NAV/回撤/仓位图、全部种子逐日回放和订单审计。48组留出回放、17448日账本独立重建通过。

2024–2025次日开盘：2022已选PPO净总收益37.06%、最大回撤22.72%、平均仓位85.98%；固定85%目标等权为36.57%、23.73%、84.56%。LSTM为35.00%、22.06%、81.58%。2023四个选中模型都未超过固定85%对照收益，LSTM开盘平均仓位79.68%未达标。此轮不能证明稳定低吸高抛优势；收盘模式另含理想化成交假设。全部结果含成本、上游历史重构偏差，未推广生产。

## 可编辑回测参数

`run_config.json` 保存算法、成交方式、随机种子、模型包、快照和风险/成本参数。`seed=null` 使用2022冻结选择；默认PPO、next_open、seed29。切换成交方式时会选择该方式的冻结模型；指定bundle后覆盖执行参数会在结果 `config_changes` 留痕，不能称为原训练条件。参数只改变回放环境，不自动重训。

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -c "import sys,runpy; sys.path.append('backtrader'); runpy.run_module('models.rl_sector_allocator.runner',run_name='__main__')" --start 2024-01-01 --end 2025-12-31 --name RL回放
```

注册ID为 `rl_sector_allocator`。HTTP `/api/backtest/run` 保留既有字段，额外接受该模型专用 `model_parameters`（与run_config同结构，parameters逐项合并）；其他模型原调用链不变。网页现有输入框没有新增参数表单，修改JSON即可；旧API进程需要重新启动才能看到新增注册项。

组合输入必须是全部90板块（代码清单位于schema），模型不能套用单只板块或任意子集。当前快照截至2025-12-31，超范围请求明确报错，不能静默裁掉2026数据。后续数据可用同schema、同训练标准化的新验收快照；禁止悄悄重拟合均值方差。

回放产出 `D:/database/sector_rl/replays/<run_tag>`；前端曲线独立写入 `stock_portfolio_data_daily/run_tag=...`，摘要 `total_record/summary_...json`，持仓/订单 `bs_dialy`。没有调用旧策略交易规则，也没有修改生产行情或概率。零持仓行保留，使初始现金日仍能重建账户。日内逐单现金/份额准确；持仓明细的日收益贡献字段暂留null，完整组合收益以BT日账本为准。

## 加载、推理和继续训练

```python
import sys
sys.path.append('backtrader')
from models.rl_sector_allocator.model import PolicyBundle, continue_training

bundle = PolicyBundle('D:/database/sector_rl/training_v4/ppo/next_open/seed_29')
# 原始市场特征自动按训练参数标准化；position/account采用schema定义的相对单位。
# obs = bundle.observation(sector_frame, position_frame, market_dict, account_dict)
# suggestion, state = bundle.suggest(obs, date, state=state, episode_start=False,
#                                   save_to='D:/database/sector_rl/inferences/一个新目录')
# 新账户/新episode必须episode_start=True；LSTM随后每次传入上次返回的state。

# 独立研究分支：新目录、新episode，保留优化器；步数必须为512的正整数倍。
# continue_training(bundle.folder, 'D:/database/sector_rl/my_continuation', steps=8192, seed=71)
```

`PolicyBundle`核验模型hash、标准化hash、schema/hash、90代码顺序、输入空间和关键执行源码。修改环境/动作核心后旧模型拒绝加载，必须重新版本化及验收。`suggest`输出目标仓位和账户估计，并可保存每次观测/动作/LSTM输入输出记忆及完整schema元数据；实际订单仍由BT按约束计算。`confidence=null`：RL连续动作不是经过校准的成功概率。`risk_level`是仓位/回撤约束使用率，不是亏损概率。

本地续训从 `final.zip` 而非选中的中期检查点开始，使用新seed重置随机流与新BT episode，保留优化器动量；不声称从中途交易日逐位恢复。只在原训练区间继续，2022验证，独立MLflow run及Logged Model。自动验收做了PPO/LSTM各512步续训，位于 `integration_v4/continue_*`，仅为接口测试，不替换冻结研究模型。

## MLflow中实际加载模型

实验27，父run `7c28db80f0e945d493b5c2636b75cd9f`，含12个种子子run、Logged Models、超参数、优化曲线、2022/2023/2024–2025指标、账本和代码/数据版本。父run汇总附件在Artifacts/research；模型位于各子run的Logged Models，不只是一行记录。

```python
import mlflow
import numpy as np
mlflow.set_tracking_uri('sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db')
model = mlflow.pyfunc.load_model('models:/m-5e9685c55e9b41219d6236f36bd489b4')  # PPO next_open seed29
# obs为按保存schema构造的3711维float32观测，不能直接输入原始价格表。
# x = dict(observation=obs[None, :], hidden=np.zeros((1,1,64),np.float32),
#          cell=np.zeros((1,1,64),np.float32), episode_start=np.array([True]))
# y = model.predict(x)
# 下一步携带y['hidden']、y['cell']并episode_start=False。
```

MLflow接口返回91维原始动作以及显式记忆；目标仓位投影见本地 `PolicyBundle.suggest` 和BT环境。批次每行是独立账户；新episode必须重置。12个模型均验证了重载及两步记忆传递，另在脱离项目导入路径的新进程中验证了可加载性。以后不能退回“只有run记录、未保存可加载模型”的归档方式。

## 执行

从项目根运行，使用项目虚拟环境。工程 `backtrader/` 加到sys.path末尾，不能遮蔽第三方backtrader包。

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -m pytest backtrader/models/rl_sector_allocator -q
.venv/Scripts/python.exe -c "import sys; sys.path.append('backtrader'); from models.rl_sector_allocator.training import train; train('ppo')"
# 普通PPO完整验收后，才运行LSTM阶段：
.venv/Scripts/python.exe -c "import sys; sys.path.append('backtrader'); from models.rl_sector_allocator.training import train; train('lstm_ppo')"
```

已完成的同版本训练会跳过；遇到不完整目录不会静默覆盖，先检查日志与检查点。历史研究目录和生产概率文件不自动改写。
