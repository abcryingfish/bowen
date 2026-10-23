"""同一BT环境计算基线和模型绩效，逐日导出可核对账本。"""
from pathlib import Path
from dataclasses import replace
import numpy as np
import pandas as pd
from .environment import SectorEnv
from .data import write_json


class FixedExposure:
    """目标仅按验证期平均仓位校准，留出期保持不变的等权对照。"""
    def __init__(self,exposure):
        self.exposure=float(exposure)

    def target_weights(self,panel,gi,config):
        valid=panel.valid[gi];w=np.zeros(panel.n)
        if not 0<=self.exposure<=config.max_exposure:raise ValueError('基线目标仓位超过上限')
        if valid.any():w[valid]=min(self.exposure/valid.sum(),config.max_weight)
        return w


def baseline_weights(name,panel,gi,config):
    valid=panel.valid[gi];w=np.zeros(panel.n)
    if name=='cash':return w
    if name=='hold_initial':return None
    if name in ('equal_weight','fixed_85'):
        target=config.initial_exposure if name=='equal_weight' else .85
        if valid.any():w[valid]=min(target/valid.sum(),config.max_weight)
    elif name=='probability':
        # 三周期波谷减波峰，截面正分前10；无正分时现金。
        score=(panel.probabilities[gi,:,::2]-panel.probabilities[gi,:,1::2]).mean(axis=1)
        picks=np.flatnonzero(valid&(score>0));picks=picks[np.argsort(score[picks])[-10:]]
        if len(picks):w[picks]=min(config.initial_exposure/len(picks),config.max_weight)
    else:raise ValueError(name)
    return w


def metrics(ledger,positions,orders,initial_cash,exposure_target=.8,drawdown_target=.3):
    frame=pd.DataFrame(ledger);nav=frame.nav.to_numpy(float);ret=nav[1:]/nav[:-1]-1
    periods=len(ret);annual=float((nav[-1]/nav[0])**(252/max(periods,1))-1)
    dd=1-nav/np.maximum.accumulate(nav);mdd=float(dd.max())
    volatility=float(np.std(ret,ddof=0));down=float(np.sqrt(np.mean(np.minimum(ret,0)**2)))
    dates=pd.to_datetime(frame.date)
    monthly=pd.Series(nav,index=dates).resample('ME').last()
    monthly_ret=monthly.pct_change();monthly_ret.iloc[0]=monthly.iloc[0]/nav[0]-1
    weights=np.array([r['weights'] for r in positions]);exposure=weights.sum(axis=1)
    conditional=np.divide(weights,exposure[:,None],out=np.zeros_like(weights),where=exposure[:,None]>1e-12)
    fees=sum(o['commission'] for o in orders)
    slip=sum(abs(o['price']-o['reference_price'])*o['size'] for o in orders)
    gross=sum(o['value'] for o in orders)
    result=dict(total_return=float(nav[-1]/nav[0]-1),annual_return=annual,max_drawdown=mdd,
        calmar=annual/mdd if mdd>1e-12 else None,
        sharpe=float(np.mean(ret)/volatility*np.sqrt(252)) if volatility>1e-12 else None,
        sortino=float(np.mean(ret)/down*np.sqrt(252)) if down>1e-12 else None,
        monthly_win_rate=float((monthly_ret>0).mean()),annual_turnover=float(frame.turnover.sum()*252/max(periods,1)),
        cumulative_turnover=float(frame.turnover.sum()),commission=float(fees),slippage_cost=float(slip),
        commission_to_initial=fees/initial_cash,total_cost_to_initial=(fees+slip)/initial_cash,
        commission_to_traded=fees/gross if gross else 0.,mean_exposure=float(exposure.mean()),
        mean_hhi=float(np.mean(np.sum(weights**2,axis=1))),invested_hhi=float(np.mean(np.sum(conditional**2,axis=1))),
        cash_time_ratio=float((exposure<.01).mean()),full_time_ratio=float((exposure>.95).mean()),
        final_nav=float(nav[-1]),periods=periods,orders=len(orders),drawdown_accepted=mdd<=drawdown_target,
        exposure_accepted=float(exposure.mean())>=exposure_target,
        risk_exposure_accepted=mdd<=drawdown_target and float(exposure.mean())>=exposure_target)
    return result




class _AcceleratedReplayEnv(SectorEnv):
    """网页回放的数据适配层；冻结的环境/策略源码及模型哈希保持原样。"""

    def _run(self):
        import backtrader as bt
        import traceback
        from settings import FastPandasData, attach_backtest_progress, report_backtest_progress
        from .environment import InteractiveStrategy
        try:
            cfg=self.config;p=self.panel;a=self.start_index;b=self.end_index+1
            progress=getattr(self,'_runtime_progress',None)
            label=getattr(self,'_runtime_label','主策略')
            first,label_start,label_end=(40,45,75) if label=='主策略' else (76,80,93)
            report_backtest_progress(progress,label+'构建数据',first,'创建板块行情 feed')
            c=bt.Cerebro(stdstats=False,cheat_on_open=cfg.execution=='next_open');self.cerebro=c
            c.broker.setcash(cfg.initial_cash);c.broker.setcommission(commission=cfg.commission)
            c.broker.set_coc(cfg.execution=='close');c.broker.set_coo(cfg.execution=='next_open')
            c.broker.set_slippage_perc(cfg.slippage,slip_open=True,slip_match=True,slip_out=True)
            dates=pd.to_datetime(p.dates[a:b])
            for j,code in enumerate(p.codes):
                frame=pd.DataFrame({'open':p.open[a:b,j],'close':p.close[a:b,j],
                    'high':np.maximum(p.open[a:b,j],p.close[a:b,j]),'low':np.minimum(p.open[a:b,j],p.close[a:b,j]),'volume':1e12},index=dates)
                c.adddata(FastPandasData(dataname=frame),name=str(code))
            c.addstrategy(InteractiveStrategy,bridge=self)
            attach_backtest_progress(c,progress,dates,label,first+3,label_start,label_end)
            c.run(runonce=False,preload=True)
        except BaseException as exc:
            self.outputs.put(('error',repr(exc),traceback.format_exc()))


def evaluate(panel,config,start,end,policy,out=None,*,progress=None,phase="主策略",accelerate_feed=False):
    if isinstance(policy,str) and policy=='cash':config=replace(config,initial_exposure=0)
    env_type=_AcceleratedReplayEnv if accelerate_feed else SectorEnv
    env=env_type(panel,config,start,end,record=True);state=None;episode_start=np.ones(1,bool)
    env._runtime_progress=progress;env._runtime_label=phase
    try:
        obs,info=env.reset(seed=0);done=False
        while not done:
            if isinstance(policy,str) or isinstance(policy,FixedExposure):
                gi=int(np.searchsorted(panel.dates,info['date']))
                target=baseline_weights(policy,panel,gi,config) if isinstance(policy,str) else policy.target_weights(panel,gi,config)
                obs,_,done,_,info=env.step_target(target)
            else:
                action,state=policy.predict(obs,state=state,episode_start=episode_start,deterministic=True)
                obs,_,done,_,info=env.step(action)
            episode_start[:]=done
        result=metrics(env.ledger,env.positions,env.orders,config.initial_cash,config.exposure_target,config.drawdown_target)
        result['initial_built_exposure']=env.initial_info['exposure']
        from .attribution import adjustment_behavior
        behavior=adjustment_behavior(panel,env.orders,env.positions)
        if out:
            out=Path(out);out.mkdir(parents=True,exist_ok=True)
            pd.DataFrame(env.ledger).to_parquet(out/'ledger.parquet',index=False)
            pd.DataFrame(env.orders).to_parquet(out/'orders.parquet',index=False)
            pd.DataFrame(env.positions).to_parquet(out/'positions.parquet',index=False)
            pd.DataFrame(env.actions).to_parquet(out/'actions.parquet',index=False)
            write_json(out/'metrics.json',result)
            write_json(out/'adjustment_behavior.json',behavior)
            write_json(out/'initial_build.json',env.initial_info)
        return result
    finally:env.close()


def run_baselines():
    from .environment import Panel
    from .config import Config
    from .data import DEST
    panel=Panel(DEST);root=Path('D:/database/sector_rl/baselines_v4');rows=[]
    for mode in ('close','next_open'):
        for name in ('cash','hold_initial','equal_weight','fixed_85','probability'):
            for label,start,end in [('train','2017-01-01','2021-12-31'),('validation','2022-01-01','2022-12-31')]:
                result=evaluate(panel,Config(execution=mode),start,end,name,root/mode/name/label)
                row=dict(execution=mode,baseline=name,period=label,**result);rows.append(row)
                print({k:row[k] for k in ('execution','baseline','period','annual_return','max_drawdown','orders')},flush=True)
    write_json(root/'summary.json',rows)


def add_high_exposure_baseline():
    import json
    from .environment import Panel
    from .config import Config
    from .data import DEST
    panel=Panel(DEST);root=Path('D:/database/sector_rl/baselines_v4')
    rows=json.loads((root/'summary.json').read_text(encoding='utf-8'))
    rows=[r for r in rows if r['baseline']!='fixed_85']
    for mode in ('close','next_open'):
        for label,start,end in [('train','2017-01-01','2021-12-31'),('validation','2022-01-01','2022-12-31')]:
            result=evaluate(panel,Config(execution=mode),start,end,'fixed_85',root/mode/'fixed_85'/label)
            rows.append(dict(execution=mode,baseline='fixed_85',period=label,**result))
            print(dict(execution=mode,period=label,**result),flush=True)
    write_json(root/'summary.json',rows)


if __name__=='__main__':run_baselines()
