# 板块生产模型重训与 MLflow 记录

本入口用于用户明确授权的模型研发任务。日常信号 Skill 不调用训练入口。

## 入口与范围

```powershell
$env:PYTHONIOENCODING='utf-8'
$env:OMP_NUM_THREADS='4'
$env:OPENBLAS_NUM_THREADS='4'
$env:MKL_NUM_THREADS='4'
.venv\Scripts\python.exe -u ZXW因子\板块峰谷机器学习\sector_production_retrain_mlflow.py --workers 3 --threads 4
```

使用项目 Python；不要强制 `PYTHONUTF8=1`，本机部分安装包 `.pth` 含系统编码文本。
训练代码独立复制原生产训练方法，不导入日更入口，不改日更业务逻辑。

- 18 个技术子组 × 6 目标：108 个 LGBM。
- 4 个长期核心组 × 6 目标：24 个 LGBM。
- 市场状态组 × 6 目标：6 个 LGBM。
- 技术大组及顶层组合各 6 个 Ridge：12 个 Ridge。
- 上游分数变化后，按原方法重拟合 3 个五状态概率模型，保持整条候选链路一致。

合计 153 个最终模型。第一层另有 552 次 OOF 拟合，Ridge 另有 30 次 OOF 拟合；
每个折模型独立保存。实验室 demo、短历史 hot 模型、未使用的共识校准器及风格组合账本不在此范围。

## 保留的训练方法

| 层 | 训练/验证规则 | 参数 |
|---|---|---|
| LGBM | 2016 年起；OOF 验证年度 2019–2022 | huber，180 棵树，学习率 0.04，31 叶，深度 7，叶最少 200 样本 |
| 技术 Ridge | 仅以前期 LGBM OOF 训练；OOF 验证年度 2020–2022 | alpha=1000；18 子组预测按每日截面平均百分位排名 |
| 顶层 Ridge | 仅以前期有效组 OOF 训练；OOF 验证年度 2021–2022 | alpha=1000；固定 5/6 组策略；每日截面平均百分位排名 |
| 五状态概率 | 2021–2022 年顶层 OOF 分数 | 二次 PolynomialFeatures + LogisticRegression(C=1,max_iter=1000,random_state=42) |

最终测试边界为 2023-01-01。超短、5 日、20 日目标分别隔离 43、45、60 个交易日，
对应最终训练截止 2022-11-02、2022-10-31、2022-10-10（以冻结数据交易日历核验）。
本入口不调参、不依据本次测试结果选组，也不把 2023 年后数据加入训练。

LGBM 其余固定参数：subsample=0.85、subsample_freq=1、colsample_bytree=0.85、
reg_alpha=0.10、reg_lambda=1.50、max_bin=127、deterministic=True、force_col_wise=True。
随机种子按原组序号、目标序号、验证年/折序号公式生成，逐折记录；无 early stopping。
具体默认参数一起写入 MLflow，不能仅记录手工传入的几个参数。

## MLflow 记录契约

- Tracking URI：`sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db`。
- UI：`http://127.0.0.1:5000`。
- 正式链路重训实验：`sector_peak_valley_production_retrain_v1`。
- 一个父 Run 表示整条链路的一次真实重训；153 个子 Run 对应最终模型。
- 子 Run 内 `oof_*` 指标按验证年度作为 step；不能把校准器的训练拟合指标称为额外 OOF。
- `model` 为 MLflow 原生模型，含 signature、输入样例及依赖；每个模型均重载验证预测一致。
- `native/` 保存原格式模型；`training/` 保存折模型、逐折元数据、特征清单/类型、重要性或系数。
- `upstream_runs.json` 关联上一层实际子 Run，避免混用旧 OOF、新模型或不同训练批次。

| 内容 | 必记字段/产物 |
|---|---|
| 身份 | 算法、阶段、组、目标、周期、父/子 Run ID、候选状态、模型 SHA256 |
| 参数 | 完整 get_params、每折 seed、线程数、Ridge alpha、Logistic C/迭代数、排名及缺失处理 |
| 数据 | 冻结输入文件及 SHA256、成分快照和哈希、源数据生成报告、复权口径、特征顺序和类型 |
| 切分 | 训练起止、样本/代码/交易日数、每折验证起止、purge、测试边界、成熟测试截止 |
| 版本 | Git HEAD、工作区 dirty 状态、实际源文件副本/哈希、Python 和依赖版本 |
| 指标 | 回归逐日截面 Rank IC、MAE、RMSE；概率 log loss、多分类 Brier、accuracy；分年度报告 |
| 验收 | 模型重载最大误差、子 Run 数量/状态、概率范围/行和、生产模型前后哈希 |
| 限制 | 成分快照回填历史、原选组人工来源未编码、历史测试期已被研究使用、禁止自动晋升 |

输入在 `D:/database/sector_peak_valley_ml/retraining/<时间戳>/inputs` 冻结，
MLflow artifacts 再保存一份不可变副本。数据量约 1 GB，每次实验会保留输入和结果；
原始本地路径仅作来源说明，不能用可被日更覆盖的路径代替实验数据快照。
多进程只计算和写独立组文件；主进程串行记录 MLflow，减少 SQLite 写入争用。

单个模型可以直接从对应子 Run 加载：

```python
import mlflow
from mlflow.tracking import MlflowClient

mlflow.set_tracking_uri("sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db")
run = MlflowClient().get_run("这里填子Run的ID")
model = mlflow.pyfunc.load_model(run.data.tags["model_uri"])
prediction = model.predict(features)
```

`features` 必须遵守该层的特征顺序与变换：LGBM 是原因子，Ridge 是上游分数的每日
截面排名，概率模型是 peak/valley/direction/level 四列。不能把原始因子直接传给 Ridge。
概率模型的 pyfunc 接口输出 `predict_proba`；输出列的类别顺序见其
`training/training_record.json` 中的 `classes`，不要假定与前端中文显示顺序相同。
训练参数、特征和模型均记录在 MLflow，整条推理仍需要按依赖顺序运行各层。

## 必须保留的防回归约束

1. 跨输入使用 `htsc_code + time` 一对一对齐，完整核验代码/日期集合；行数相同不代表顺序相同。
2. 无除权事件，以及首次事件生效前的缺少复权记录，正常保留原价（倍率 1）。
   不能用复权表内连接排除这些股票。有事件生效后的真实缺口仍报错；板块指数不复权。
3. 2019 年技术 Ridge OOF、2020 年及以前顶层 Ridge OOF 维持缺失。
   禁止用最终模型补填，再把它们用于训练下一层或宣称样本外效果。
4. 目标列、事后峰谷及未来确认字段不得成为输入特征。标签非空不等于已经成熟；
   评估按对应未来窗口排除尾部 43/45/60 个交易日。
5. 旧模型与候选模型必须在同一份修复后输入、同一主键集合和成熟目标上比较。
   不能直接拿旧输入生成的历史概率作为模型更新效果的基准。
6. 当前用户指定的成分快照回填全历史，具有成分时点偏差；逐层 OOF 解决训练标签穿越，
   不解决成分时点偏差。2023 年后也是已经使用过的历史测试期，不能标为全新盲测。
7. 校准器在顶层 OOF 上拟合，不能因此将它在相同数据的拟合结果称为校准层样本外评估。
8. 本入口只输出候选，不改 `models/` 中生产模型文件，不改 registry champion，
   不写正式概率历史分区。最终模型仍不能重构开发期历史并赋予实盘回测资格。
9. MLflow 记录成功不代表生产推理已切换。晋升需要单独评估和明确任务授权。

验证命令：

```powershell
.venv\Scripts\python.exe -m pytest ZXW因子\板块峰谷机器学习\test_sector_production_retrain_mlflow.py -q
```

训练完成以 `run_manifest.json` 的 `status=complete`、153 个 FINISHED 子 Run、
模型重载校验和生产模型哈希未变共同为准，不能只看到模型目录就宣称完成。
