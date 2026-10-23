"""训练阶段验收后冻结全部候选，顺序评估留出历史，不再选模。"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
import torch
from .training import ROOT,model_class
from .data import DEST,sha,write_json
from .config import Config
from .environment import Panel
from .evaluation import evaluate,FixedExposure
from .audit import audit_execution
from .attribution import versus_hold

OUT=Path('D:/database/sector_rl/evaluation_v4')
PERIODS={'2023':['2023-01-01','2023-12-31'],'2024_2025':['2024-01-01','2025-12-31']}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def freeze():
    OUT.mkdir(parents=True,exist_ok=True)
    models=[]
    for algorithm in ('ppo','lstm_ppo'):
        assert read(ROOT/algorithm/'stage_validation.json')['passed']
        selected=read(ROOT/algorithm/'frozen_selection.json')
        for row in read(ROOT/algorithm/'summary.json'):
            folder=ROOT/algorithm/row['execution']/f"seed_{row['seed']}"
            assert sha(folder/'selected.zip')==row['selected_sha256']
            models.append(dict(algorithm=algorithm,execution=row['execution'],seed=row['seed'],
                folder=str(folder),sha256=row['selected_sha256'],steps=row['selected_steps'],
                selected_on_2022=row['seed']==selected[row['execution']]['seed'],validation=row['validation']))
    result=dict(models=models,selection_period='2022',evaluation_periods=PERIODS,
        purpose='80%以上仓位是实盘约束，不是提高收益的手段',
        matched_protocol='仅用2022平均仓位，8轮二分匹配固定等权目标；不使用收益选目标；留出期不再校准',
        historical_reconstruction=True,evaluation_eligible=False)
    path=OUT/'frozen_protocol.json'
    if path.exists():assert read(path)==result,'冻结协议变化，不能覆写已评估研究'
    else:write_json(path,result)
    return models


def match_exposure(panel,row):
    key=f"{row['algorithm']}_{row['execution']}";folder=OUT/'matched_validation'/key
    path=folder/'calibration.json'
    if path.exists():return read(path)
    cfg=Config(execution=row['execution']);target=row['validation']['mean_exposure']
    low=.80;high=cfg.max_exposure;trials=[]
    for i in range(8):
        weight=(low+high)/2
        trial=folder/f'trial_{i}'
        result=evaluate(panel,cfg,'2022-01-01','2022-12-31',FixedExposure(weight),trial)
        audit_execution(trial,panel,cfg)
        trials.append(dict(target_weight=weight,metrics=result))
        if result['mean_exposure']<target:low=weight
        else:high=weight
    eligible=[r for r in trials if r['metrics']['mean_exposure']>=.8]
    best=min(eligible or trials,key=lambda r:abs(r['metrics']['mean_exposure']-target))
    result=dict(key=key,calibration_period='2022',model_mean_exposure=target,**best,trials=trials)
    write_json(path,result)
    print(dict(matched=key,target=best['target_weight'],model_exposure=target,
        baseline_exposure=best['metrics']['mean_exposure']),flush=True)
    return result


def run():
    torch.set_num_threads(2)
    models=freeze();panel=Panel(DEST);rows=[];audited=0
    # 所有匹配目标在查看任何后期回报前冻结。
    matches={f"{r['algorithm']}_{r['execution']}":match_exposure(panel,r) for r in models if r['selected_on_2022']}
    write_json(OUT/'matched_frozen.json',matches)
    jobs=[]
    for mode in ('close','next_open'):
        for name in ('hold_initial','equal_weight','fixed_85','probability'):
            jobs.append(dict(kind='baseline',name=name,execution=mode,policy=name))
    for key,match in matches.items():
        mode=next(r['execution'] for r in models if f"{r['algorithm']}_{r['execution']}"==key)
        jobs.append(dict(kind='matched',name=key,execution=mode,policy=FixedExposure(match['target_weight'])))
    for row in models:
        policy=model_class(row['algorithm']).load(Path(row['folder'])/'selected.zip',device='cpu')
        jobs.append(dict(kind='model',name=f"{row['algorithm']}_seed{row['seed']}",execution=row['execution'],
            policy=policy,selected_on_2022=row['selected_on_2022'],algorithm=row['algorithm'],seed=row['seed']))
    for job in jobs:
        cfg=Config(execution=job['execution'])
        for label,(start,end) in PERIODS.items():
            folder=OUT/job['execution']/job['name']/label
            if not (folder/'audit.json').exists():
                result=evaluate(panel,cfg,start,end,job['policy'],folder)
                check=audit_execution(folder,panel,cfg);write_json(folder/'audit.json',check)
            else:
                result=read(folder/'metrics.json');check=audit_execution(folder,panel,cfg)
            audited+=check['days']
            row={k:v for k,v in job.items() if k!='policy'}
            row.update(period=label,folder=str(folder),**result);rows.append(row)
            print({k:row[k] for k in ('kind','name','execution','period','total_return','max_drawdown','mean_exposure')},flush=True)
    comparisons=[]
    for row in rows:
        if row['kind']!='model':continue
        controls=[r for r in rows if r['execution']==row['execution'] and r['period']==row['period'] and
            (r['name'] in ('hold_initial','fixed_85') or (r['kind']=='matched' and row['selected_on_2022'] and r['name']==f"{row['algorithm']}_{row['execution']}"))]
        for control in controls:
            comparisons.append(dict(name=row['name'],execution=row['execution'],period=row['period'],
                baseline=control['name'],**versus_hold(row,control)))
    write_json(OUT/'summary.json',rows);write_json(OUT/'comparisons.json',comparisons)
    pd.DataFrame(rows).to_csv(OUT/'summary.csv',index=False,encoding='utf-8-sig')
    make_report(rows,comparisons,matches)
    write_json(OUT/'stage_validation.json',dict(passed=True,models=12,replays=len(rows),audited_days=audited,
        selection_frozen=True,matched_only_on_2022=True,mlflow_pending=True))


def make_report(rows,comparisons,matches):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    text=['# 881板块 RL 冻结历史评估','',
        '80%以上仓位是贴近实盘的约束；本轮不因后期结果调整模型。训练2017–2021，2022选检查点/种子。',
        '上游概率是历史重构、板块映射非逐时点：结果仅供研究，不能称为无偏盲测。收盘成交另含同收盘信息假设。',
        '初始建仓、0.5%单边滑点和0.03%手续费全部纳入净值。2023与2024–2025各自从现金真实建仓，非一条连续账户。','',
        '| 模式 | 区间 | 模型/对照 | 总收益 | 最大回撤 | 平均仓位 | 成本/初始本金 | 合格 |',
        '|---|---|---|---:|---:|---:|---:|---|']
    for mode in ('close','next_open'):
        for period in PERIODS:
            group=[r for r in rows if r['execution']==mode and r['period']==period and
                (r.get('selected_on_2022') or r['kind']=='matched' or r['name'] in ('fixed_85','hold_initial'))]
            fig,axes=plt.subplots(3,1,figsize=(12,10),sharex=True)
            for r in group:
                display=r['name']+('（匹配等权对照）' if r['kind']=='matched' else '')
                text.append(f"| {mode} | {period} | {display} | {r['total_return']:.2%} | {r['max_drawdown']:.2%} | {r['mean_exposure']:.2%} | {r['total_cost_to_initial']:.2%} | {'是' if r['risk_exposure_accepted'] else '否'} |")
                ledger=pd.read_parquet(Path(r['folder'])/'ledger.parquet');nav=ledger.nav/ledger.nav.iloc[0];dates=pd.to_datetime(ledger.date)
                label=r['name']+(' matched' if r['kind']=='matched' else '')
                axes[0].plot(dates,nav,label=label);axes[1].plot(dates,1-nav/nav.cummax());axes[2].plot(dates,ledger.exposure)
            axes[0].set_ylabel('Net NAV');axes[1].set_ylabel('Drawdown');axes[2].set_ylabel('Exposure')
            axes[0].legend(fontsize=8);axes[2].axhline(.8,color='grey',linestyle='--');axes[1].axhline(.3,color='grey',linestyle='--')
            fig.suptitle(f'{mode} {period} | Frozen on 2022 | Reconstructed probabilities')
            fig.tight_layout();fig.savefig(OUT/f'{mode}_{period}.png',dpi=150);plt.close(fig)
    text.extend(['','## 相对主要高仓位对照','',
        '以下只列2022已选定模型，百分点差为模型减去固定85%目标等权；回撤改善为对照回撤减模型回撤。',
        '| 模型 | 模式 | 区间 | 收益差（百分点） | 回撤改善（百分点） | 仓位差（百分点） |',
        '|---|---|---|---:|---:|---:|'])
    for row in rows:
        if not row.get('selected_on_2022'):continue
        diff=next(c for c in comparisons if c['name']==row['name'] and c['execution']==row['execution'] and c['period']==row['period'] and c['baseline']=='fixed_85')
        text.append(f"| {row['name']} | {row['execution']} | {row['period']} | {100*diff['excess_total_return']:.2f} | {100*diff['drawdown_reduction']:.2f} | {100*diff['exposure_difference']:.2f} |")
    text.extend(['','2023年四个选中策略都未超过固定85%目标等权收益；2024–2025次日开盘PPO只有小幅改善，LSTM没有收益优势。',
        '同日收盘结果更好，但包含理想化成交假设，且模型后期仓位更高。不能据此声称学会了稳定的低吸高抛；当前保持研究候选，不替换生产策略。',
        '', '## 全部种子的稳定性','',
        '| 算法 | 模式 | 区间 | 收益范围 | 合格数 |','|---|---|---|---|---|'])
    for algorithm in ('ppo','lstm_ppo'):
        for mode in ('close','next_open'):
            for period in PERIODS:
                group=[r for r in rows if r.get('algorithm')==algorithm and r['execution']==mode and r['period']==period]
                values=[r['total_return'] for r in group]
                text.append(f"| {algorithm} | {mode} | {period} | {min(values):.2%} ~ {max(values):.2%} | {sum(r['risk_exposure_accepted'] for r in group)}/3 |")
    text.extend(['','## 对照与解释','',
        '主要对照为85%固定目标等权。另仅按2022平均仓位匹配每个选中模型的固定等权目标，冻结到后期；后期仓位仍可能不同，不能把收益差视为纯择时收益。',
        '下跌加仓/浮盈减仓是成交行为分类，类别可重叠；风险约束触发的卖出也可能被分类为浮盈减仓，不等于RL学会止盈。',
        '8192个RL步是首轮预算，不代表收敛。部分seed接近不交易；所有种子保留，不按后期结果替换。','',
        '完整种子表：summary.csv；逐日账户/动作/成交/持仓及行为分类在各运行目录。',
        '精确对照差：comparisons.json；模型哈希与冻结协议：frozen_protocol.json；仓位校准：matched_frozen.json。'])
    (OUT/'report.md').write_text('\n'.join(text)+'\n',encoding='utf-8')


if __name__=='__main__':run()
