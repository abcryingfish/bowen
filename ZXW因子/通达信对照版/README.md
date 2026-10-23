# 通达信对照版（独立20股试验）

目标：按用户2026-10-12粘贴公式，一对一保留“五日内六级”及其依赖表达式，
输出统一使用“（通达信）-”前缀。不导入或替换旧 MAC/KDJ/抄底/均线/强底信号实现。
本轮不接生产主生成器、前端 catalog、每日调度或实盘，也不写 D:\database。
粘贴文本后面的逃顶、卖出因子、超跌反弹属于另外的信号，不在此次五日内六级依赖范围。

## 文件

- 原始公式.tdx：从用户附件精确截取到五日内六级，保留原表达式和中文注释。
- formula.py：受限语法解析、Python参考计算及C++源码生成。无需安装MyTT。
- native_runtime.hpp：独立C++向量计算；MSVC x64 /O2 /fp:precise 编译成DLL，Python通过ctypes调用。
- run_trial.py：读取同源后复权OHLC、已有COST和旧信号；20股全历史计算并比较。
- verify_trial.py：使用保存的输入复验当前Python/C++全部中间量和逐日截断性质。
- test_reference.py：基础函数、动态窗口、缺失值、新股、零成交、语法及时间边界测试。

这是真正的Python解析/生成C++并本地编译，不是将Numba称作C++。
Python参考版仅为审计基准；正式试算数值由C++输出。生成的.cpp/.dll和数据只留在试验目录。
未创建跨业务共享模块。

## COST口径

默认 --cost-mode saved：

1. 已保存的 COST(1/5/15/33/34/35/66/67/85/95/99) 直接来自 signal_daily，不重新估算或修改。
2. 其他未导出的分位数调用用户已有 _compute_chouma_cost_series 纯数组内核，保留minD=0.01、AC=1及换手输入口径。
   不调用有状态builder，不写筹码latest/cache。
3. 最终 A 只需要已有 COST(5/95)，B>0 等价于 C>=COST(33)*0.98。
   因此最终五日信号所需成本均为保存值；未导出的分位只影响筹码峰1/2/3档位和诊断中间量。
4. 同时记录纯内核全历史重放与保存 COST 的差异；不可将这两者的细小差异混称为“公式错误”。
5. 已保存COST缺失主键直接报错；保存的0/无效成本转缺失，在原式DRAWNULL/比较条件下不形成有效筹码信号。
   未导出分位补算的缺失换手沿用旧适配层fillna(0)，按股报告计数。

--cost-mode kernel 仅用于附加研究：所有分位重放现有内核；不能冒充保存COST主对照。

## 数据与时间

- 每股排序后在真实K线序列计算，不用市场日历空行推进五日窗口，不跨股连接。
- OHLC为现有比例后复权。adj_factor_daily逐日与segments累计xdy核对；
  首次事件前用1，事件生效后缺因子直接报错。本轮未改变原复权事件及生效规则。
- 读取每股现存全部历史，老股最早2010-01-04；BARSCOUNT从这段可用数据起算。
  这并非终端自上市历史保证，尤其历史大底/历史高低价/COST的起点仍需实机核对。
- 评估固定为2025-01-01～2026-10-09，充分历史预热；试验输入同时保留早期数据以检查新股门槛。
- 原式包含REFX，但依赖输出通过外层REF抵消；每股多截点复验保证本轮最终信号未使用截点之后的数据。
  原式未用到的中间变量可能仍含REFX，不能把所有诊断列都拿去当实盘特征。
- 本轮使用全历史及前缀重算，尚无独立生产增量状态缓存；不应只给最近250根就声称等价。
- 收盘数据生成的是收盘信号。即使终端公式相同，盘中曾触发而收盘消失的预警也不必一致。

## 函数语义（待终端样本最终确认）

参考MyTT的EMA/SMA、最近一次极值定位及总体STD；自行补齐动态周期。
LOWRANGE/TOPRANGE统计严格大于/小于当前值的连续历史根数，相等截止；
修正MyTT当前源码中“全部历史都符合比较时argmin返回0”的边界。
HHV/LLV/HHVBARS/LLVBARS/SUM/COUNT/EVERY的0周期表示全历史，不足周期使用已有历史；
MA/STD须满窗。REF越界为NaN，BARSLAST从未发生时返回已历根数；EMA/SMA首个有效值初始化。
DRAWNULL显式等式译为缺失判断，普通缺失值相等不返回真。条件中NaN不为真，除0输出缺失。
链式“K线底>0>0”按左结合保留，不误用Python的比较链。

上述为明确且可测试的对照口径，并非已经得到通达信逐项认证。
原式MAC分级保持1强4弱，不增加顶背离；K线底也保留原始刻度。
生产旧信号差异只能说明本地两套口径不同，不代表新版已经100%命中终端。

## 运行

在项目根使用：

    .venv\Scripts\python.exe -m pytest ZXW因子\通达信对照版\test_reference.py -q
    .venv\Scripts\python.exe ZXW因子\通达信对照版\run_trial.py --cost-mode saved --out temp\tdx_reference_20261013\saved_cost
    .venv\Scripts\python.exe ZXW因子\通达信对照版\verify_trial.py temp\tdx_reference_20261013\saved_cost
    .venv\Scripts\python.exe ZXW因子\通达信对照版\render_report.py temp\tdx_reference_20261013\saved_cost

依赖现有numpy/pandas/duckdb/pyarrow、现有COST内核和本机Visual Studio Build Tools。
试验数据和报告在 temp/tdx_reference_20261013/saved_cost/。
trial_report.json 包含全部20股样本、输入覆盖、成本来源、分条件差异及计时；
final_verification.json 记录最终源码哈希、当前DLL及最终验证。
signals_20stocks.parquet 是带前缀的新信号和旧信号同表；differences_2025_onward.parquet 是差异行。
每股另存原式所有中间变量及冻结输入，便于以后接通达信/同花顺实际导出值。

## 本轮修复

- Python NumPy成对求和与C++顺序求和，曾让真实股票一个临界均线比较不一致；
  独立参考版与C++统一显式float64求和顺序，平价窗口MA直接保留常数。
- DRAWNULL判断从通用NaN相等中分离，避免两个缺失普通表达式被错误判等。
- 空数组的参考版直接返回空结果，避免构造一根伪CROSS。

以上修复只作用于本目录新代码，旧业务代码、因子库、状态缓存及前端均保持原样。
