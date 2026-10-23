"""冻结2023选择后，比较训练预算、后期表现、旧模型和实际持仓。"""
from datetime import datetime
from pathlib import Path
import shutil
import numpy as np
import pandas as pd
import torch
from .repeat_training import ROOT,OUT,STEPS,read,mark_acceptance
from .data import DEST,EVAL_DEST,write_json,sha
from .model import PolicyBundle
from .environment import Panel
from .evaluation import evaluate
from .checks import validate_replay
from .review_helpers import SensitivityPolicy,behavior
from .frontend_export import export

PERIODS={'train_2019_2022':('2019-01-01','2022-12-31'),
    '2024_2025':('2024-01-01','2025-12-31'),'2026_08':('2026-01-01','2026-08-31'),
    '2024_2026_continuous':('2024-01-01','2026-08-31')}


def make_bundle(row,checkpoint):
    source=Path(row['folder']);steps=checkpoint['steps'];dest=source/'bundles'/f'steps_{steps}'
    if dest.exists():
        assert sha(dest/'selected.zip')==checkpoint['sha256'];return dest
    dest.mkdir(parents=True)
    for name in ('feature_schema.json','normalization.json'):shutil.copy2(source/name,dest/name)
    meta=read(source/'training_config.json');meta.update(total_steps=steps,planned_max_steps=STEPS[-1],
        checkpoints=[s for s in STEPS if s<=steps],
        continuation_contract='Model and optimizer saved. Resume with a fresh training episode/account and reset LSTM memory; not an exact mid-episode continuation.')
    write_json(dest/'training_config.json',meta)
    shutil.copytree(source/'code',dest/'code')
    for name in ('selected.zip','final.zip'):shutil.copy2(source/f'checkpoint_{steps}.zip',dest/name)
    shutil.copy2(source/f'rng_{steps}.pt',dest/'rng_state.pt')
    done=dict(algorithm='lstm_ppo',mode=row['mode'],profile=row['profile'],seed=row['seed'],
        selected_steps=steps,selected_sha256=checkpoint['sha256'],final_sha256=checkpoint['sha256'],
        validation=checkpoint['metrics'],reload_replay_passed=checkpoint['reload_replay_passed'],folder=str(dest))
    write_json(dest/'complete.json',done)
    return dest


def run():
    torch.set_num_threads(2);OUT.mkdir(exist_ok=True)
    trained=read(ROOT/'summary.json');assert len(trained)==2
    selection={r['mode']:dict(steps=r['selected_steps'],sha256=r['selected_sha256'],validation=r['validation']) for r in trained}
    frozen=OUT/'frozen_selection_2023.json'
    if frozen.exists():assert read(frozen)==selection
    else:write_json(frozen,selection)
    panel=Panel(EVAL_DEST);rows=[];published=[];bundles=[]
    for r in trained:
        assert read(Path(r['folder'])/'training_config.json')['validation_start']=='2023-01-01'
        for checkpoint in r['checkpoints']:
            steps=checkpoint['steps'];folder=make_bundle(r,checkpoint);bundle=PolicyBundle(folder)
            selected=steps==r['selected_steps'];key=f"lstm_ppo_{r['mode']}_steps{steps}_seed11"
            ident=dict(key=key,mode=r['mode'],steps=steps,profile=r['profile'],selected=selected)
            rows.append(dict(**ident,period='validation_2023',folder=str(Path(r['folder'])/f'validation_{steps}'),**checkpoint['metrics']))
            bundles.append(dict(**ident,folder=str(folder),source=str(r['folder'])))
            for period,(start,end) in PERIODS.items():
                dest=OUT/key/period;complete=dest/'review_complete.json'
                if not complete.exists():
                    policy=SensitivityPolicy(bundle)
                    metrics=mark_acceptance(evaluate(panel,bundle.config,start,end,policy,dest))
                    write_json(dest/'metrics.json',metrics)
                    audit=validate_replay(dest,panel,bundle.config);write_json(dest/'audit.json',audit)
                    b=behavior(dest,panel);write_json(dest/'cost_behavior.json',b)
                    pd.DataFrame(policy.rows).to_csv(dest/'local_sensitivity.csv',index=False,encoding='utf-8-sig')
                    for name in ('orders','ledger'):pd.read_parquet(dest/f'{name}.parquet').to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
                    write_json(complete,dict(metrics=metrics,audit=audit,behavior=b))
                saved=read(complete);metrics=saved['metrics'];assert saved['audit']['passed']
                rows.append(dict(**ident,period=period,folder=str(dest),**metrics))
                if period=='2024_2026_continuous':
                    pub=dest/'published.json'
                    if not pub.exists():
                        tag=datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_RL_REPEAT_'+key
                        label=f"LSTM等权超额v8 {r['mode']} {steps}步 {'2023选定' if selected else '对照'}"
                        summary={**metrics,'回测名称':label,'回测开始日期':start,'回测结束日期':end,'回测结束日期是否包含':True,
                            '初始资金':bundle.config.initial_cash,'策略最终总资产（扣手续费）':metrics['final_nav'],
                            '累计收益率（扣手续费）':metrics['total_return']*100,'最大回撤 (%)':metrics['max_drawdown']*100,
                            '年化收益率 (%)':metrics['annual_return']*100,'夏普比率':metrics['sharpe'],
                            '相对等权累计超额（百分点）':metrics['excess_total_return']*100,
                            '等权持有累计收益 (%)':metrics['benchmark_total_return']*100,
                            '平均仓位 (%)':metrics['mean_exposure']*100,'总交易次数':metrics['orders'],
                            '总手续费':metrics['commission'],'滑点成本':metrics['slippage_cost'],'回测标的':list(map(str,panel.codes)),
                            '回测配置':dict(adopt_model='rl_sector_allocator_v8_excess_return',run_name=label,algorithm='lstm_ppo',
                                execution=bundle.config.to_dict(),seed=11,profile=r['profile'],steps=steps,selected_on_2023=selected,
                                input_weights=bundle.metadata['input_weights'],model_path=str(folder/'selected.zip'),start_date=start,end_date=end,
                                codes=list(map(str,panel.codes)),minimum_hold_enforced=False,historical_reconstruction=True,evaluation_eligible=False),
                            '研究提示':'2019–2022从零重复训练；2023选检查点。后期已查看、概率历史重构，不作为盲测或生产升级。',
                            '审计文件':{'含费成本与盈亏逐笔CSV':str(dest/'cost_state_at_trade.csv'),
                                '局部输入响应CSV':str(dest/'local_sensitivity.csv'),'逐笔成交CSV':str(dest/'orders.csv'),
                                '逐日账户CSV':str(dest/'ledger.csv'),'训练配置':str(folder/'training_config.json')}}
                        paths,curve=export(dest,panel,bundle.config,tag,summary,dest/'benchmark')
                        write_json(pub,dict(key=key,mode=r['mode'],steps=steps,selected=selected,run_tag=tag,saved_paths=paths,curve_info=curve))
                    published.append(read(pub))
                write_json(OUT/'progress.json',dict(completed=len(rows),last=f'{key}/{period}'))
                print(dict(key=key,period=period,return_=metrics['total_return'],dd=metrics['max_drawdown'],exposure=metrics['mean_exposure']),flush=True)
    write_json(OUT/'summary.json',rows);pd.DataFrame(rows).to_csv(OUT/'summary.csv',index=False,encoding='utf-8-sig')
    write_json(OUT/'bundles.json',bundles);write_json(OUT/'published.json',published)
    finalize()


def finalize():
    rows=pd.DataFrame(read(OUT/'summary.json'));assert len(rows)==40
    trained=read(ROOT/'summary.json');pubs=read(OUT/'published.json');assert len(pubs)==8
    audits=0;orders=0
    for row in rows.to_dict('records'):
        a=read(Path(row['folder'])/'audit.json')
        assert a['passed'] and a['cash_quantity_nav_rebuilt'] and a['orders']==row['orders']
        audits+=1;orders+=a['orders']
    oldroot=Path('D:/database/sector_rl/evaluation_v6_cost_state')
    old=pd.DataFrame(read(oldroot/'summary.json'))
    comparison=[];sensitivity=[]
    for r in trained:
        mode=r['mode'];g=rows[rows['mode'].eq(mode)&rows.period.eq('2024_2026_continuous')]
        selected=g[g.selected].iloc[0];short=g[g.steps.eq(8192)].iloc[0]
        for algorithm in ('lstm_ppo','ppo'):
            previous=old[old['mode'].eq(mode)&old.period.eq('2024_2026_continuous')&old.algorithm.eq(algorithm)&old.profile.eq('v5_original')].iloc[0]
            comparison.append(dict(成交模式=mode,本轮选择步数=r['selected_steps'],本轮收益=selected.total_return,
                本轮8192步收益=short.total_return,相对短训练收益差百分点=(selected.total_return-short.total_return)*100,
                本轮回撤=selected.max_drawdown,本轮平均仓位=selected.mean_exposure,旧模型=algorithm,
                旧模型收益=previous.total_return,旧模型回撤=previous.max_drawdown,旧模型仓位=previous.mean_exposure,
                相对旧模型收益差百分点=(selected.total_return-previous.total_return)*100))
    pd.DataFrame(comparison).to_csv(OUT/'循环训练与原模型中文对照.csv',index=False,encoding='utf-8-sig')
    lines=['# LSTM-PPO：2019–2022反复学习研究','',
        '固定输入、成本、奖励、网络和随机种子，从新参数训练；完整历史回放与连续随机窗口交替。2023只验证选模型，2024后冻结复核。基准为同BT等权初始建仓后持有，净超额收益为累计收益差。', '',
        '## 2023验证：训练步数增加是否有效','',
        '|成交方式|步数|净超额收益|最大回撤|平均仓位|满足70%/30%|选择|','|---|---:|---:|---:|---:|---|---|']
    for r in rows[rows.period.eq('validation_2023')].to_dict('records'):
        lines.append(f"|{r['mode']}|{r['steps']}|{r['excess_total_return']:.2%}|{r['max_drawdown']:.2%}|{r['mean_exposure']:.2%}|{'是' if r['risk_exposure_accepted'] else '否'}|{'选定' if r['selected'] else ''}|")
    lines += ['', '## 2024年初独立建仓至2026年8月底','',
        '|成交方式|版本|净收益|最大回撤|平均仓位|','|---|---|---:|---:|---:|']
    for r in rows[rows.period.eq('2024_2026_continuous')].to_dict('records'):
        lines.append(f"|{r['mode']}|{r['steps']}步{'（2023选定）' if r['selected'] else ''}|{r['total_return']:.2%}|{r['max_drawdown']:.2%}|{r['mean_exposure']:.2%}|")
    for r in old[old.period.eq('2024_2026_continuous')&old.profile.eq('v5_original')].to_dict('records'):
        lines.append(f"|{r['mode']}|原v5 {r['algorithm']}|{r['total_return']:.2%}|{r['max_drawdown']:.2%}|{r['mean_exposure']:.2%}|")
    lines += ['', '## 持仓与盈亏输入响应','',
        '|成交方式|步数|完整持仓周期中位天数|不足一个月清仓次数|净浮盈+10个百分点的目标仓位平均绝对变化(bp)|',
        '|---|---:|---:|---:|---:|']
    for pub in pubs:
        summary=read(pub['saved_paths']['summary']);stats=summary['板块持仓周期统计']
        s=pd.read_csv(OUT/pub['key']/'2024_2026_continuous/local_sensitivity.csv')
        s=s[s.feature.eq('net_liquidation_return')&s.raw_delta.gt(0)&s.actual_delta.gt(1e-8)]
        effect=float(s.target_weight_change_bp.abs().mean())
        lines.append(f"|{pub['mode']}|{pub['steps']}|{stats['median_closed_days']}|{stats['early_full_exits']}|{effect:.4f}|")
        sensitivity.append(dict(mode=pub['mode'],steps=pub['steps'],samples=len(s),net_pnl_mean_abs_response_bp=effect))
    pd.DataFrame(sensitivity).to_csv(OUT/'sensitivity_summary.csv',index=False,encoding='utf-8-sig')
    lines += ['', '## 口径与复用','',
        '- 同一成交方式各检查点来自同一条持续训练路径，保留参数和优化器；每次验证保持训练随机流。',
        '- 训练只推进2019–2022日期；标准化沿用原v6在2017–2021拟合的冻结参数，以避免同时改变输入表达。没有用2023以后数据重新拟合。',
        '- next_open固定pnl_cost_2x，close固定pnl_cost_4x；seed11。对照8192步也使用本轮的训练区间与窗口方案。',
        '- 原v5指标沿用上一轮相同起点、初始资金、成交模式和成本的独立回放；不能把变化全部解释成网络结构作用。',
        '- 局部单特征干预仅检查响应，可能打破相关特征之间的关系；目标仓位变化不等于实际成交，也不证明调仓具有因果收益。',
        '- 持仓账本、LSTM记忆在episode边界重置；episode内逐日连续。初始建仓费用纳入绩效。',
        '- 模型包包含参数、优化器、RNG、schema、成本配置、源代码、MLflow ID。续训须从新episode重置账户和记忆，不冒充精确的episode中途恢复。',
        '- 只有一个随机种子；后期数据已查看、概率为历史重构，不能称为独立盲测或直接推广实盘。',
        '- 最大回撤30%和平均仓位70%是验收目标；不满足则标记失败，不能靠低仓位包装优势。', '',
        f'自检：{audits}段回放、{orders}笔成交独立核账通过。8条连续回测已保存现有结果页，搜索“LSTM循环学习”。', '']
    (OUT/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    for pub in pubs:
        path=Path(pub['saved_paths']['summary']);s=read(path)
        s['审计文件'].update({'循环学习研究报告':str(OUT/'report.md'),'全部训练预算与时期CSV':str(OUT/'summary.csv'),
            '与短训练及原模型中文对照CSV':str(OUT/'循环训练与原模型中文对照.csv')})
        write_json(path,s)
    write_json(OUT/'evaluation_validation.json',dict(passed=True,replays=audits,orders=orders,models=8,
        frontend_records=8,selected_on_2023_only=True,production_promoted=False))
    from .learning_plot import render
    render(OUT)


if __name__=='__main__':run()
