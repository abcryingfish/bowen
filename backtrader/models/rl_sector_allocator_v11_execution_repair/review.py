"""冻结2023选型后，逐模型账本审核、历史复核、网页发布及反事实抽样。"""
from pathlib import Path
from datetime import datetime
from dataclasses import replace
import json
import numpy as np
import pandas as pd
import mlflow
from .research import ROOT,read,behavior_audit
from .environment import Panel,SectorEnv
from .data import EVAL_DEST,write_json,sha
from .model import PolicyBundle
from .evaluation import evaluate,FixedExposure
from .constraints import initial_weights
from .feature_config import POSITION_NAMES,SECTOR_WIDTH
from .frontend_export import export
from .holding_records import sector_cycles,yearly_records
from .training import selection_key
from .counterfactual import compare_event
from .archive_helpers import TRACKING,numeric

PERIODS=[('2024_2025','2024-01-01','2025-12-31'),('2026_01_08','2026-01-01','2026-08-31'),('continuous','2024-01-01','2026-08-31')]


class InitialSetExposure(FixedExposure):
    def __init__(self,exposure,panel,start,cfg):
        super().__init__(exposure)
        gi=int(np.searchsorted(panel.dates,start))
        self.selected=initial_weights(panel,gi,cfg)>0
    def target_weights(self,panel,gi,config):
        valid=self.selected&panel.valid[gi];w=np.zeros(panel.n)
        if valid.any():w[valid]=min(self.exposure/valid.sum(),config.max_weight)
        return w


def records(folder,panel,cfg):
    ledger=pd.read_parquet(folder/'ledger.parquet');orders=pd.read_parquet(folder/'orders.parquet')
    cycles=sector_cycles(orders,panel,ledger.date.iloc[-1])
    np.testing.assert_allclose(cycles.net_pnl.sum(),ledger.nav.iloc[-1]-cfg.initial_cash,atol=1e-4)
    cycles.to_csv(folder/'sector_holding_cycles.csv',index=False,encoding='utf-8-sig')
    yearly_records(ledger,orders,cfg.initial_cash).to_csv(folder/'yearly_metrics.csv',index=False,encoding='utf-8-sig')
    for name in ('ledger','orders'):pd.read_parquet(folder/f'{name}.parquet').to_csv(folder/f'{name}.csv',index=False,encoding='utf-8-sig')


def event_review(bundle,panel,out):
    path=out/'counterfactual_review.json'
    if path.exists():return read(path)
    env=SectorEnv(panel,bundle.config,'2024-01-01','2026-08-31',record=True)
    events=[];responses=[];state=None;starts=np.ones(1,bool);decision_number=0
    try:
        obs,info=env.reset();first=env.start_index;last=env.end_index
        while not env.terminated:
            date=info['date'];before=len(env.orders)
            a,next_state=bundle.policy.predict(obs,state=state,episode_start=starts,deterministic=True)
            if decision_number%40==0:
                groups=dict(market=list(range(11)),probability=list(range(11,35)),
                    pnl=[35+POSITION_NAMES.index(n) for n in ('floating_pnl','net_liquidation_return','realized_pnl_to_initial','cycle_realized_return','holding_unit_return','holding_peak_unit_return')],
                    cost_reference=[35+POSITION_NAMES.index(n) for n in ('distance_last_buy','distance_last_sell')],
                    holding_risk=[35+POSITION_NAMES.index('holding_drawdown')])
                for group,columns in groups.items():
                    changed=obs.copy();changed[:panel.n*SECTOR_WIDTH].reshape(panel.n,SECTOR_WIDTH)[:,columns]=0
                    alternative,_=bundle.policy.predict(changed,state=state,episode_start=starts,deterministic=True)
                    responses.append(dict(date=date,group=group,changed_sector_choices=int(np.count_nonzero(alternative[:-1]!=a[:-1])),
                        total_exposure_choice_changed=bool(alternative[-1]!=a[-1])))
            state=next_state;decision_number+=1
            obs,_,done,_,info=env.step(a);starts[:]=False
            ordinary=[o for o in env.orders[before:] if abs(o['policy_size'])>1e-8]
            if int(np.searchsorted(panel.dates,date))+60<=last and ordinary:
                events.append(dict(prefix=len(env.decision_history)-1,action=a.copy(),date=date,
                    buy_notional=sum(max(0,o['policy_size'])*o['price'] for o in ordinary),
                    sell_notional=sum(max(0,-o['policy_size'])*o['price'] for o in ordinary)))
        history=env.decision_history.copy()
    finally:env.close()
    pd.DataFrame(responses).to_csv(out/'local_input_response.csv',index=False,encoding='utf-8-sig')
    write_json(out/'local_input_response_note.json',dict(method='每40决策日单独归零一组标准化输入，冻结同一LSTM决策前记忆；只观察原始动作变化，不执行扰动动作',
        limitation='局部敏感性不是因果重要性或收益贡献，可能产生训练分布外组合；记忆保留过去信息，因此零响应不证明该组无用。'))
    # 固定等间隔抽取，不按已实现盈亏挑事件；窗口重叠不可当独立样本。
    selected=[events[i] for i in np.unique(np.linspace(0,len(events)-1,min(6,len(events)),dtype=int))] if events else []
    rows=[]
    for event in selected:
        for horizon in (5,20,60):
            r=compare_event(panel,bundle.config,bundle.policy,first,last,history[:event['prefix']],event['action'],horizon)
            r.update(buy_notional=event['buy_notional'],sell_notional=event['sell_notional'])
            rows.append(r)
    result=dict(eligible_events=len(events),sampled_events=len(selected),rows=rows,
        caveat='固定间隔抽样；不是逐笔独立因果估计；窗口重叠；后续分支状态及动作会改变。')
    write_json(path,result)
    pd.DataFrame([{k:v for k,v in r.items() if not isinstance(v,dict)} for r in rows]).to_csv(out/'counterfactual_review.csv',index=False,encoding='utf-8-sig')
    return result


def run(calibration=True,frozen_override=None):
    from .floor_calibration import run as calibrate
    if calibration:calibrate()
    panel=Panel(EVAL_DEST);trained=read(ROOT/'training_summary.json');out=ROOT/'review';out.mkdir(exist_ok=True)
    write_json(out/'evaluation_manifest.json',dict(dataset=str(EVAL_DEST),panel_sha256=sha(EVAL_DEST/'panel.npz'),
        feature_schema_sha256=sha(EVAL_DEST/'feature_schema.json'),data_start=str(panel.dates[0]),data_end=str(panel.dates[-1]),
        periods=PERIODS,post_period_previously_seen=True))
    # 所有已训练种子均报告；候选仅依据2023，历史复核不能重新挑冠军。
    frozen=frozen_override or {mode:max([r for r in trained if r['mode']==mode],key=lambda r:selection_key(r['validation']))['key'] for mode in ('next_open','close')}
    frozen_path=ROOT/'frozen_selection_2023.json'
    if frozen_path.exists():
        if read(frozen_path)!=frozen:raise ValueError('2023冻结候选发生变化，禁止覆盖已有后期复核选型')
    else:write_json(frozen_path,frozen)
    rows=[];published=[]
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient()
    client.set_tag(read(ROOT/'mlflow.json')['run_id'],'research_phase','frozen_historical_review')
    for item in trained:
        bundle=PolicyBundle(item['folder']);cfg=bundle.config
        for period,start,end in PERIODS:
            dest=out/item['key']/period;dest.mkdir(parents=True,exist_ok=True)
            if not (dest/'audited.json').exists():
                m=evaluate(panel,cfg,start,end,bundle.policy,dest)
                audit=behavior_audit(dest,panel,cfg);records(dest,panel,cfg)
                write_json(dest/'audited.json',dict(metrics=m,audit=audit))
            saved=read(dest/'audited.json');m=saved['metrics']
            # 兼容中断前报告：仅修正验收标签，不重算/改变冻结交易。
            m['exposure_accepted']=m['mean_exposure']>=.7
            m['risk_exposure_accepted']=m['exposure_accepted'] and m['drawdown_accepted']
            write_json(dest/'metrics.json',m);write_json(dest/'audited.json',saved)
            rows.append(dict(key=item['key'],mode=item['mode'],seed=item['seed'],cf=item['cf'],period=period,selected_2023=item['key']==frozen[item['mode']],**m))
            for key,value in numeric(m).items():client.log_metric(item['run_id'],period+'_'+key,value)
            if period=='continuous':
                pub=dest/'published.json'
                if not pub.exists():
                    tag=datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_RLv11_'+item['key']
                    label=f"RLv11 {item['algorithm']} {item['mode']} seed{item['seed']} CF{int(item['cf'])}"
                    label+=f" step{item['selected_steps']}"
                    if item.get('execution_calibration'):label+=' 目标下限72%校准'
                    summary={**m,'回测名称':label,'回测开始日期':start,'回测结束日期':end,'回测结束日期是否包含':True,
                        '初始资金':cfg.initial_cash,'策略最终总资产（扣手续费）':m['final_nav'],'累计收益率（扣手续费）':m['total_return']*100,
                        '最大回撤 (%)':m['max_drawdown']*100,'年化收益率 (%)':m['annual_return']*100,'夏普比率':m['sharpe'],
                        '平均仓位 (%)':m['mean_exposure']*100,'总交易次数':m['orders'],'总手续费':m['commission'],'滑点成本':m['slippage_cost'],
                        '回测标的':list(map(str,panel.codes)),
                        '回测配置':dict(adopt_model='rl_sector_allocator_v11_execution_repair',run_name=label,execution=cfg.to_dict(),
                            model_path=str(Path(item['folder'])/'selected.zip'),seed=item['seed'],algorithm=item['algorithm'],
                            selected_steps=item['selected_steps'],execution_calibration=item.get('execution_calibration',False),
                            start_date=start,end_date=end,codes=list(map(str,panel.codes)),selected_on_2023=item['key']==frozen[item['mode']],historical_reconstruction=True),
                        '研究提示':'初始20板块等权持有为主对照。2019–2022训练、2023选择；后期已看过且概率历史重构，不是盲测。收盘成交为理想化敏感性研究。',
                        '审计文件':{'逐笔CSV':str(dest/'orders.csv'),'逐日CSV':str(dest/'ledger.csv'),'训练配置':str(Path(item['folder'])/'training_config.json')}}
                    paths,curve=export(dest,panel,cfg,tag,summary,dest/'benchmark')
                    write_json(pub,dict(key=item['key'],run_tag=tag,saved_paths=paths,curve_info=curve))
                published.append(read(pub))
                # 只对提前冻结的两个候选做成本昂贵的双BT归因。
                if item['key']==frozen[item['mode']]:event_review(bundle,panel,dest)
            client.log_artifacts(item['run_id'],str(dest),'historical_review/'+period)
            write_json(out/'summary.json',rows);write_json(out/'published.json',published)
            print(dict(review=item['key'],period=period,return_=m['total_return'],dd=m['max_drawdown'],excess=m['excess_total_return']),flush=True)
    pd.DataFrame(rows).to_csv(out/'summary.csv',index=False,encoding='utf-8-sig')
    # 全90板块等权持有单列，不冒充相同20板块起点的仓位管理对照。
    baselines=[]
    for mode in ('next_open','close'):
        cfg=replace(PolicyBundle(next(r['folder'] for r in trained if r['mode']==mode)).config,max_positions=90,min_open_weight=.001)
        for period,start,end in PERIODS:
            dest=out/'full90_hold'/mode/period
            m=read(dest/'metrics.json') if (dest/'metrics.json').exists() else evaluate(panel,cfg,start,end,'hold_initial',dest)
            baselines.append(dict(mode=mode,period=period,**m))
    write_json(out/'full90_baseline.json',baselines)
    fixed=[]
    for mode,key in frozen.items():
        item=next(r for r in trained if r['key']==key);cfg=PolicyBundle(item['folder']).config
        exposure=min(cfg.max_exposure,item['validation']['mean_exposure'])
        for period,start,end in PERIODS:
            dest=out/'fixed_initial20'/mode/period
            m=read(dest/'metrics.json') if (dest/'metrics.json').exists() else evaluate(panel,cfg,start,end,InitialSetExposure(exposure,panel,start,cfg),dest)
            fixed.append(dict(mode=mode,period=period,validation_fixed_target=exposure,**m))
    write_json(out/'fixed_initial20_baseline.json',fixed)
    parent=read(ROOT/'mlflow.json');client.log_artifacts(parent['run_id'],str(out),'review')
    write_json(ROOT/'finished.json',dict(models=len(trained),evaluations=len(rows),published=len(published),frozen=frozen))
    from .final_analysis import run as finalize
    finalize()


if __name__=='__main__':run()
