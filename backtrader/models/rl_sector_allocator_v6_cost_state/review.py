"""冻结2022选择后评估后期，完整记录成本状态、行为及网页回测。"""
import json
from datetime import datetime
from pathlib import Path
import numpy as np
import pandas as pd
import torch
from .data import EVAL_DEST,write_json,sha
from .training import ROOT,selection_key,model_class
from .model import PolicyBundle
from .environment import Panel,action_weights
from .evaluation import evaluate
from .checks import validate_replay
from .feature_config import SECTOR_WIDTH,POSITION_NAMES,POSITION_SCALES
from .frontend_export import export

OUT=Path('D:/database/sector_rl/evaluation_v6_cost_state')
PERIODS={'2023':('2023-01-01','2023-12-31'),'2024_2025':('2024-01-01','2025-12-31'),'2026_08':('2026-01-01','2026-08-31')}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def behavior(folder,panel):
    orders=pd.read_parquet(folder/'orders.parquet');pos=pd.read_parquet(folder/'positions.parquet').set_index('date')
    ordinary=orders[orders.phase.eq('policy')&orders.policy_size.abs().gt(1e-8)]
    rows=[];ci=pd.Index(panel.codes)
    for o in ordinary.itertuples():
        j=int(ci.get_loc(o.code));p=pos.loc[o.decision_date]
        x=np.array(p.position_features_raw)[j]
        rows.append(dict(decision_date=o.decision_date,date=o.date,code=o.code,side=o.side,
            policy_size=o.policy_size,risk_size=o.risk_size,value=abs(o.policy_size)*o.price,
            net_liquidation_return=x[POSITION_NAMES.index('net_liquidation_return')],
            floating_pnl=x[POSITION_NAMES.index('floating_pnl')],weight=x[0],
            cost_distance=x[POSITION_NAMES.index('distance_last_buy')],
            holding_drawdown=x[POSITION_NAMES.index('holding_drawdown')]))
    frame=pd.DataFrame(rows)
    frame.to_csv(folder/'cost_state_at_trade.csv',index=False,encoding='utf-8-sig')
    if frame.empty:return dict(ordinary_orders=0)
    buy=frame.policy_size.gt(0);sell=frame.policy_size.lt(0)
    return dict(ordinary_orders=len(frame),buy_orders=int(buy.sum()),sell_orders=int(sell.sum()),
        buy_net_loss_value_share=float(frame.loc[buy&frame.net_liquidation_return.lt(0),'value'].sum()/max(frame.loc[buy,'value'].sum(),1e-12)),
        sell_net_profit_value_share=float(frame.loc[sell&frame.net_liquidation_return.gt(0),'value'].sum()/max(frame.loc[sell,'value'].sum(),1e-12)))


class SensitivityPolicy:
    def __init__(self,bundle):self.bundle=bundle;self.count=0;self.rows=[]
    def predict(self,obs,state=None,episode_start=None,deterministic=True):
        action,new_state=self.bundle.predict(obs,state,episode_start,deterministic)
        if self.count%20==0:
            sectors=obs[:90*SECTOR_WIDTH].reshape(90,SECTOR_WIDTH)
            held=np.flatnonzero(sectors[:,35]*.10>=.005)
            if len(held):
                j=int(held[(self.count//20)%len(held)])
                current=sectors[:,35].astype(float)*.10;valid=sectors[:,-1]>.5
                base_target=action_weights(action,valid,self.bundle.config,current)
                for feature,magnitude in [('floating_pnl',.10),('net_liquidation_return',.10),('distance_last_buy',.05),('holding_drawdown',.05)]:
                    idx=POSITION_NAMES.index(feature)
                    for sign in (-1,1):
                        delta=sign*magnitude;offset=j*SECTOR_WIDTH+35+idx
                        other=obs.copy();other[offset]=np.clip(other[offset]+delta/POSITION_SCALES[idx],-8,8)
                        if feature=='holding_drawdown':other[offset]=max(0.,other[offset])
                        changed,_=self.bundle.predict(other,state,episode_start,True)
                        target=action_weights(changed,valid,self.bundle.config,current)
                        self.rows.append(dict(step=self.count,code=self.bundle.codes[j],feature=feature,raw_delta=delta,
                            actual_delta=float((other[offset]-obs[offset])*POSITION_SCALES[idx]),
                            action_change=float(changed[j]-action[j]),exposure_action_change=float(changed[-1]-action[-1]),
                            target_weight_change_bp=float((target[j]-base_target[j])*10000),
                            total_target_change_bp=float((target.sum()-base_target.sum())*10000)))
        self.count+=1
        return action,new_state


def run():
    torch.set_num_threads(2)
    OUT.mkdir(exist_ok=True)
    rows=read(ROOT/'summary.json');assert len(rows)==12
    selected={}
    for algorithm in ('ppo','lstm_ppo'):
        for mode in ('close','next_open'):
            candidates=[r for r in rows if r['algorithm']==algorithm and r['mode']==mode]
            selected[f'{algorithm}_{mode}']=max(candidates,key=lambda r:selection_key(r['validation']))
    freeze=OUT/'frozen_selection.json'
    if freeze.exists():assert read(freeze)==selected
    else:write_json(freeze,selected)
    panel=Panel(EVAL_DEST);records=[];published=[]
    for r in rows:
        key=f"{r['algorithm']}_{r['mode']}_{r['profile']}_seed{r['seed']}"
        folder=Path(r['folder']);bundle=PolicyBundle(folder)
        chosen=selected[f"{r['algorithm']}_{r['mode']}"]['profile']==r['profile']
        records.append(dict(key=key,period='2022',algorithm=r['algorithm'],mode=r['mode'],profile=r['profile'],selected=chosen,**r['validation']))
        periods=dict(PERIODS)
        if chosen:periods['2024_2026_continuous']=('2024-01-01','2026-08-31')
        for period,(start,end) in periods.items():
            dest=OUT/key/period
            if not (dest/'review_complete.json').exists():
                sensitivity=SensitivityPolicy(bundle)
                result=evaluate(panel,bundle.config,start,end,sensitivity,dest)
                audit=validate_replay(dest,panel,bundle.config);write_json(dest/'audit.json',audit)
                b=behavior(dest,panel);write_json(dest/'cost_behavior.json',b)
                pd.DataFrame(sensitivity.rows).to_csv(dest/'local_sensitivity.csv',index=False,encoding='utf-8-sig')
                pd.read_parquet(dest/'orders.parquet').to_csv(dest/'orders.csv',index=False,encoding='utf-8-sig')
                pd.read_parquet(dest/'ledger.parquet').to_csv(dest/'ledger.csv',index=False,encoding='utf-8-sig')
                write_json(dest/'review_complete.json',dict(metrics=result,audit=audit,behavior=b))
            saved=read(dest/'review_complete.json');result=saved['metrics']
            records.append(dict(key=key,period=period,algorithm=r['algorithm'],mode=r['mode'],profile=r['profile'],selected=chosen,folder=str(dest),**result))
            if period=='2024_2026_continuous':
                pub=dest/'published.json'
                if not pub.exists():
                    tag=datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_RL_V6_COST_'+key
                    label=f"RLv6成本权重 {r['algorithm'].upper()} {r['mode']} {r['profile']} seed{r['seed']}"
                    summary={**result,'回测名称':label,'回测开始日期':start,'回测结束日期':end,'回测结束日期是否包含':True,
                        '初始资金':bundle.config.initial_cash,'策略最终总资产（扣手续费）':result['final_nav'],
                        '最大回撤 (%)':result['max_drawdown']*100,'累计收益率（扣手续费）':result['total_return']*100,
                        '年化收益率 (%)':result['annual_return']*100,'夏普比率':result['sharpe'],'平均仓位 (%)':result['mean_exposure']*100,
                        '总交易次数':result['orders'],'总手续费':result['commission'],'滑点成本':result['slippage_cost'],
                        '回测标的':list(map(str,panel.codes)),
                        '回测配置':dict(adopt_model='rl_sector_allocator_v6_cost_state',run_name=label,algorithm=r['algorithm'],
                            execution=bundle.config.to_dict(),seed=r['seed'],profile=r['profile'],input_weights=bundle.metadata['input_weights'],
                            model_path=str(folder/'selected.zip'),start_date=start,end_date=end,codes=list(map(str,panel.codes)),
                            minimum_hold_enforced=False,historical_reconstruction=True,evaluation_eligible=False),
                        '研究提示':'仅2022选权重。2024后已查看，概率历史重构，研究对照非实盘升级。持仓成本含买入费用，净浮盈扣预计卖出摩擦。',
                        '审计文件':{'含费成本与盈亏逐笔CSV':str(dest/'cost_state_at_trade.csv'),'模型局部敏感性CSV':str(dest/'local_sensitivity.csv'),
                            '逐筆成交CSV':str(dest/'orders.csv'),'逐日账户CSV':str(dest/'ledger.csv'),'输入权重与训练配置':str(folder/'training_config.json')}}
                    paths,curve=export(dest,panel,bundle.config,tag,summary,None)
                    write_json(pub,dict(key=key,run_tag=tag,saved_paths=paths,curve_info=curve))
                published.append(read(pub))
            write_json(OUT/'progress.json',dict(completed=len(records),last=f'{key}/{period}'))
            print(dict(key=key,period=period,return_=result['total_return'],dd=result['max_drawdown'],exposure=result['mean_exposure']),flush=True)
    # Compare original v5 with identical independent periods, not the old 2019-start account path.
    originals=read(ROOT.parent/'evaluation_v5/frozen_selection.json')
    from models.rl_sector_allocator_v5.environment import Panel as OldPanel
    from models.rl_sector_allocator_v5.evaluation import evaluate as old_evaluate
    from models.rl_sector_allocator_v5.config import Config as OldConfig
    from models.rl_sector_allocator_v5.checks import validate_replay as old_validate
    old_panel=OldPanel(EVAL_DEST)
    for old in originals:
        if not old['selected_on_2022']:continue
        key=f"v5_{old['algorithm']}_{old['execution']}_seed{old['seed']}"
        policy=model_class(old['algorithm']).load(Path(old['folder'])/'selected.zip',device='cpu')
        cfg=OldConfig(execution=old['execution'])
        periods=dict(PERIODS);periods['2024_2026_continuous']=('2024-01-01','2026-08-31')
        for period,(start,end) in periods.items():
            dest=OUT/key/period
            if not (dest/'audit.json').exists():
                metrics=old_evaluate(old_panel,cfg,start,end,policy,dest)
                write_json(dest/'audit.json',old_validate(dest,old_panel,cfg))
            else:metrics=read(dest/'metrics.json')
            records.append(dict(key=key,period=period,algorithm=old['algorithm'],mode=old['execution'],profile='v5_original',selected=False,folder=str(dest),**metrics))
            print(dict(key=key,period=period,return_=metrics['total_return']),flush=True)
    write_json(OUT/'summary.json',records);pd.DataFrame(records).to_csv(OUT/'summary.csv',index=False,encoding='utf-8-sig')
    write_json(OUT/'published.json',published)


if __name__=='__main__':run()
