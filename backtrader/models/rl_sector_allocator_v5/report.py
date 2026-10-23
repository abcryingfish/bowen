"""执行修复、相同旧权重迁移、同预算重训的三层比较，不重新选模。"""
import html
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from .experiment import OUT,BASE,read
from .data import write_json


def display_name(row):
    return f"{row['name']} / {row['execution']}"


def pct(x):return f'{100*x:.2f}%'


def run():
    rows=read(OUT/'summary.json');models=read(OUT/'frozen_selection.json')
    audit_root=BASE/'trade_review_v5';scope=read(audit_root/'scope.json')
    assert scope['issue_count']==0
    old_rows=read(BASE/'evaluation_v4/summary.json')
    old_models=read(BASE/'evaluation_v4/frozen_protocol.json')['models']
    old={}
    for row in old_rows:
        if row['kind']=='model':old[(row['name'],row['execution'],row['period'])]=row
    for model in old_models:
        name=f"{model['algorithm']}_seed{model['seed']}"
        old[(name,model['execution'],'2022')]=dict(name=name,execution=model['execution'],period='2022',**model['validation'])
    comparisons=[]
    for r in rows:
        if r['kind']!='retrained_v5':continue
        key=(r['name'],r['execution'],r['period'])
        transferred=next(x for x in rows if x['kind']=='transferred_v4' and (x['name'],x['execution'],x['period'])==key)
        original=old[key]
        baseline=next(x for x in rows if x['kind']=='baseline' and x['name']=='fixed_85' and x['execution']==r['execution'] and x['period']==r['period'])
        comparisons.append(dict(name=r['name'],execution=r['execution'],period=r['period'],selected_on_2022=r['selected_on_2022'],
            original_return=original['total_return'],transferred_return=transferred['total_return'],retrained_return=r['total_return'],
            execution_change=transferred['total_return']-original['total_return'],retraining_change=r['total_return']-transferred['total_return'],
            baseline_return=baseline['total_return'],excess_to_fixed85=r['total_return']-baseline['total_return'],
            exposure_difference=r['mean_exposure']-baseline['mean_exposure'],drawdown_reduction=baseline['max_drawdown']-r['max_drawdown'],
            incremental_cost=r['total_cost_to_initial']-baseline['total_cost_to_initial']))
    write_json(OUT/'comparisons.json',comparisons)
    flat=[{k:v for k,v in r.items() if not isinstance(v,(dict,list))} for r in rows]
    pd.DataFrame(flat).to_csv(OUT/'summary.csv',index=False,encoding='utf-8-sig')
    reviews=read(audit_root/'summary.json')
    chosen=[r for r in rows if r['kind']=='retrained_v5' and r['selected_on_2022']]
    recent=[r for r in chosen if r['period']=='2024_2025']
    inactive=[r['key'] for r in reviews if r['kind']=='retrained_v5' and r['selected_checkpoint'] and r['policy_orders']==0]
    conclusion=dict(execution_passed=True,models=12,evaluation_runs=len(rows),trade_review=scope,
        selected_recent_qualified=sum(r['risk_exposure_accepted'] for r in recent),
        selected_recent_outperform_fixed85=sum(c['excess_to_fixed85']>0 for c in comparisons if c['selected_on_2022'] and c['period']=='2024_2025'),
        inactive_selected_replays=inactive,production_promoted=False,evaluation_eligible=False,
        later_period_previously_seen=True,
        interpretation='执行正确与收益有效分开；收益差仍含仓位/集中度差异。短期反向交易仅标记，不自动判为错误。')
    write_json(OUT/'conclusion.json',conclusion)
    lines=['# 881板块RL v5：修复后评估','',
        f"已完成12次同预算重训、{len(rows)}组评估；独立逐笔审计{scope['runs']}组、{scope['orders']:,}笔、{scope['days']:,}日，执行问题{scope['issue_count']}项。",'',
        '修复内容：最小必要风险减仓、按板块规模设置普通调仓门槛、过滤后买卖预算闭合、小数清仓舍入、风险残差与普通成交费用闭合。原v4保持冻结，v5独立保存。',
        '2017–2021训练、2022选择；每算法×成交方式×种子11/29/47，8192步，4096/8192两个检查点。严格先验收PPO再训练LSTM。初始80%、平均尽量80%以上、总95%、单板块10%、日换手20%、单边滑点0.5%和手续费0.03%保持不变。',
        '**2023、2024–2025已查看过，是修复后复核，不是新盲测。上游概率仍为历史重构，不能宣称无偏实盘优势。收盘成交为日频理想化假设。**','',
        '本轮值得优先继续研究PPO次日开盘：2024–2025净收益41.34%、回撤22.15%、平均仓位84.50%，相同执行的85%等权基线为37.35%、23.65%、84.41%。仓位差很小，收益高约3.99个百分点、回撤低约1.50个百分点；但2023净收益2.24%低于基线2.83%，2022也落后。因此是有研究价值的改善线索，未形成稳定优势证据。',
        'PPO收盘虽收益42.07%，平均仓位87.88%高于基线84.42%，且收盘成交包含理想化假设，不能把全部收益差解释为模型能力。LSTM收盘在2022平均仓位79.9937%，严格未达标；后期达标不能改变其选模资格。','',
        '## 2022选定模型的2024–2025复核','',
        '| 模型/模式 | 净总收益 | 最大回撤 | 平均仓位 | 总成本/初始资金 | 普通调仓卖出笔数 | 双约束合格 |',
        '|---|---:|---:|---:|---:|---:|---|']
    for r in recent:
        lines.append(f"| {display_name(r)} | {pct(r['total_return'])} | {pct(r['max_drawdown'])} | {pct(r['mean_exposure'])} | {pct(r['total_cost_to_initial'])} | {r['behavior']['ordinary_sell']} | {'是' if r['risk_exposure_accepted'] else '否'} |")
    for r in rows:
        if r['kind']=='baseline' and r['name']=='fixed_85' and r['period']=='2024_2025':
            lines.append(f"| 等权85% / {r['execution']} | {pct(r['total_return'])} | {pct(r['max_drawdown'])} | {pct(r['mean_exposure'])} | {pct(r['total_cost_to_initial'])} | — | {'是' if r['risk_exposure_accepted'] else '否'} |")
    lines+=['','## 同一种子的三层对照','',
        '以下只展示按2022选定的v5种子；原模型→迁移的差异反映执行修复，迁移→重训还包含重新学习的影响，不能称为严格因果分解。全部种子、全部区间见comparisons.json与summary.csv。','',
        '| 种子/模式 | 原v4收益 | 同一旧权重+v5执行 | 重训v5收益 | 对85%基线收益差 | 平均仓位差 |',
        '|---|---:|---:|---:|---:|---:|']
    for c in comparisons:
        if c['selected_on_2022'] and c['period']=='2024_2025':
            lines.append(f"| {display_name(c)} | {pct(c['original_return'])} | {pct(c['transferred_return'])} | {pct(c['retrained_return'])} | {100*c['excess_to_fixed85']:+.2f}个百分点 | {100*c['exposure_difference']:+.2f}个百分点 |")
    lines+=['','## 跨年份约束与行为','',
        '| 模型/模式 | 区间 | 净收益 | 最大回撤 | 平均仓位 | 普通卖出 | 风险卖出 | 负总敞口动作天数 |',
        '|---|---|---:|---:|---:|---:|---:|---:|']
    for r in chosen:
        b=r['behavior'];lines.append(f"| {display_name(r)} | {r['period']} | {pct(r['total_return'])} | {pct(r['max_drawdown'])} | {pct(r['mean_exposure'])} | {b['ordinary_sell']} | {b['risk_sell']} | {b['negative_exposure_actions']} |")
    lines+=['','| 2024–2025行为 | 下跌日买入金额占比 | 浮亏时买入金额占比 | 普通卖出中盈利持仓金额占比 | 五日内反向成交笔数 | 这些反向成交的摩擦费用 |',
        '|---|---:|---:|---:|---:|---:|']
    for r in recent:
        rev=next(v for v in reviews if v['key']==f"retrained_v5_{r['name']}_{r['execution']}_2024_2025")
        values=[rev[k] for k in ('buy_on_down_notional_share','buy_underwater_notional_share','ordinary_sell_profitable_share')]
        lines.append(f"| {display_name(r)} | "+' | '.join('—' if v is None else pct(v) for v in values)+f" | {rev['reverse_5d']} | {rev['reverse_5d_friction']:.2f}元 |")
    lines+=['','反向成交费用只统计反向这一笔的费用，不是完整往返费用，也不能直接认定为无效成本。',
        '不能仅因出现买卖就声称学会低吸高抛。下一开盘的普通卖出仍可能来自隔夜价格变化；逐笔页提供决策时涨跌、浮盈亏、风险份额、普通份额、零动作对照和5交易日内反向交易标记。必要风险卖单允许低于普通最低成交额。',
        f"2024–2025四个选中组合中，双约束合格{conclusion['selected_recent_qualified']}/4，收益超过同模式85%等权基线{conclusion['selected_recent_outperform_fixed85']}/4。没有自动替换生产模型。",
        '本轮8192步为固定比较预算，未宣称训练收敛。新增交易要承担单边0.53%左右的摩擦，收益改善必须覆盖这个成本。',
        '后续研究优先检查训练稳定性与平均仓位不足、交易成本与短期反向交易；更长训练/奖励系数/门槛调整须预先制定新协议，并使用新的时间验证。不能在已看的2024–2025反复择优后宣称可靠提升。',
        '', '## 防回归与文件','',
        '- protocol.json保存训练前冻结的核心代码哈希和规则；training_v5保存完整模型/优化器/schema/标准化/代码版本。',
        '- 最初清仓舍入和随后风险残差修复都保留中断目录与日志；修复后重跑测试/真实BT压力/16组迁移诊断，再从相同预算重训。',
        '- 原异常2024-07-31：旧执行卖出约310486元；同一账户和目标修复后成交卖出2198.26元，敞口95.0000%。',
        '- 逐笔页面：../trade_review_v5/index.html。审计全部模型检查点与迁移/基线回放，不包括未落盘的训练探索episode。',
        '- max_drawdown≤30%和mean_exposure≥80%为选模条件，不是未来保证；未达标明确保留为不合格候选。']
    (OUT/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    plt.rcParams.update({'font.family':'Microsoft YaHei','axes.unicode_minus':False})
    for mode in ('close','next_open'):
        fig,axes=plt.subplots(3,1,figsize=(12,9),sharex=True)
        plotted=[r for r in recent if r['execution']==mode]+[r for r in rows if r['kind']=='baseline' and r['execution']==mode and r['period']=='2024_2025']
        for r in plotted:
            ledger=pd.read_parquet(Path(r['folder'])/'ledger.parquet');dates=pd.to_datetime(ledger.date);nav=ledger.nav/ledger.nav.iloc[0]
            label=r['name'];axes[0].plot(dates,nav,label=label);axes[1].plot(dates,100*(1-nav/nav.cummax()));axes[2].plot(dates,100*ledger.exposure)
        axes[0].set_title(f'{mode} 2024–2025 修复后复核（已经查看过的区间）');axes[0].set_ylabel('净值');axes[0].legend()
        axes[1].set_ylabel('回撤 %');axes[2].set_ylabel('仓位 %');axes[2].axhline(80,color='gray',ls='--')
        for ax in axes:ax.grid(alpha=.2)
        fig.tight_layout();fig.savefig(OUT/f'{mode}.png',dpi=130);plt.close(fig)
    table=pd.DataFrame([dict(模型=r['name'],版本=r['kind'],成交=r['execution'],区间=r['period'],收益=pct(r['total_return']),回撤=pct(r['max_drawdown']),仓位=pct(r['mean_exposure']),成本=pct(r['total_cost_to_initial']),合格=r['risk_exposure_accepted']) for r in rows])
    text='<!doctype html><html lang="zh"><meta charset="utf-8"><title>RL v5修复评估</title><style>body{font:15px system-ui;margin:30px;max-width:1300px}table{border-collapse:collapse}td,th{padding:8px;border:1px solid #ddd}img{width:100%}</style><h1>RL v5 修复与评估</h1><p>原v4 → 同权重修复执行 → 同预算重训。2024–2025已查看过；历史重构概率；未推广生产。</p><p><a href="report.md">完整报告</a> · <a href="../trade_review_v5/index.html">逐笔审计与行为检查</a></p>'
    text+='<img src="close.png"><img src="next_open.png">'+table.to_html(index=False,escape=True)+'</html>'
    (OUT/'index.html').write_text(text,encoding='utf-8')
    audit_table=pd.DataFrame([dict(运行=r['key'],成交=r['orders'],建仓后成交=r['policy_orders'],普通卖出=r['ordinary_sell_count'],风险卖出=r['risk_sell_count'],五日内反向=r['reverse_5d'],执行错误=r['issue_count'],逐笔=f'<a href="{html.escape(r["key"])}/trades.html">打开</a>') for r in reviews])
    (audit_root/'index.html').write_text('<!doctype html><html lang="zh"><meta charset="utf-8"><title>RL v5逐笔审计</title><style>body{font:14px system-ui;margin:24px}td,th{padding:6px;border:1px solid #ddd}table{border-collapse:collapse}</style><h1>RL v5 逐笔审计</h1><p>5日内反向交易是行为提示，不代表执行错误；风险卖出与普通卖出可以出现在同一笔。</p>'+audit_table.to_html(index=False,escape=False)+'</html>',encoding='utf-8')
    print(conclusion,flush=True)


if __name__=='__main__':run()
