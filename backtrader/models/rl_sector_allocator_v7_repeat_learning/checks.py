"""v6每阶段成交自检：独立账本、执行时序和风控/策略拆分。"""
from pathlib import Path
import numpy as np
import pandas as pd
from .audit import audit_execution
from .environment import Panel,SectorEnv
from .config import Config
from .data import DEST,write_json


def validate_replay(folder,panel,cfg):
    result=audit_execution(folder,panel,cfg)
    orders=pd.read_parquet(Path(folder)/'orders.parquet')
    ledger=pd.read_parquet(Path(folder)/'ledger.parquet');navs=dict(zip(ledger.date,ledger.nav))
    codes={str(c):i for i,c in enumerate(panel.codes)};dates={str(d):i for i,d in enumerate(panel.dates)}
    tiny_ordinary=0;cash=cfg.initial_cash;q=np.zeros(panel.n);cost=np.zeros(panel.n)
    risk_orders=policy_orders=0
    for o in orders.to_dict('records'):
        i=codes[o['code']];gi=dates[o['date']];di=dates[o['decision_date']]
        assert gi==di+(cfg.execution=='next_open')
        price=panel.close[gi,i] if cfg.execution=='close' else panel.open[gi,i]
        move=price/panel.close[gi-1,i]-1;sign=1 if o['side']=='buy' else -1
        assert panel.trade[gi,i] and panel.valid[di,i]
        assert not(sign>0 and move>cfg.move_limit+1e-12) and not(sign<0 and move<-cfg.move_limit-1e-12)
        np.testing.assert_allclose(o['price'],price*(1+sign*cfg.slippage),rtol=1e-10)
        np.testing.assert_allclose(sign*o['size'],o['policy_size']-o['risk_size'],rtol=1e-8,atol=1e-8)
        pnl=0. if sign>0 else o['size']*(o['price']-cost[i])
        np.testing.assert_allclose(o['pnl'],pnl,rtol=1e-8,atol=1e-6)
        if sign>0:cost[i]=(cost[i]*q[i]+o['size']*o['price'])/(q[i]+o['size'])
        else:assert o['size']<=q[i]+1e-7
        q[i]+=sign*o['size'];cash-=sign*o['value']+o['commission'];assert cash>=-1e-5
        if q[i]==0:cost[i]=0.
        if o['phase']=='policy':
            risk_orders+=o['risk_size']>1e-10;policy_orders+=abs(o['policy_size'])>1e-10
            if o['risk_size']<=1e-10:
                # next_open的min订单以真实开盘NAV为准，读取次日账本所存调仓前值。
                j=int(ledger.index[ledger.date.eq(o['date'])][0]) if cfg.execution=='next_open' else int(ledger.index[ledger.date.eq(o['decision_date'])][0])+1
                minimum=cfg.deadband*float(ledger.iloc[j].pretrade_nav)
                tiny_ordinary+=o['value']<minimum-1e-5
    assert tiny_ordinary==0
    result.update(tiny_ordinary_orders=tiny_ordinary,risk_order_count=int(risk_orders),policy_order_count=int(policy_orders),
        cost_basis_pnl_checked=True,dates_market_limits_checked=True)
    return result


def behavior(folder):
    path=Path(folder);orders=pd.read_parquet(path/'orders.parquet');acts=pd.read_parquet(path/'actions.parquet')
    p=orders[orders.phase.eq('policy')] if len(orders) else orders
    active=acts[acts.phase.eq('policy')]
    return dict(policy_orders=len(p),policy_buy=int(p.side.eq('buy').sum()) if len(p) else 0,
        policy_sell=int(p.side.eq('sell').sum()) if len(p) else 0,
        ordinary_sell=int((p.policy_size<-1e-10).sum()) if len(p) else 0,
        risk_sell=int((p.risk_size>1e-10).sum()) if len(p) else 0,
        active_policy_days=int(p.decision_date.nunique()) if len(p) else 0,
        decisions=len(active),negative_exposure_actions=int(sum(a[-1]<0 for a in active.action)),
        policy_cost=float((p.commission+abs(p.price-p.reference_price)*p['size']).sum()) if len(p) else 0.)


def stress():
    panel=Panel(DEST);out=Path('D:/database/sector_rl/checks_v7_repeat_learning');out.mkdir(exist_ok=True);results=[]
    for mode in ('close','next_open'):
        cfg=Config(execution=mode);env=SectorEnv(panel,cfg,episode_days=252,record=True);rng=np.random.default_rng(71)
        try:
            env.reset(seed=71);done=False
            while not done:_,_,done,_,_=env.step(rng.uniform(-1,1,panel.n+1))
            folder=out/mode;folder.mkdir(exist_ok=True)
            for name in ('ledger','orders','actions','positions'):pd.DataFrame(getattr(env,name)).to_parquet(folder/f'{name}.parquet',index=False)
            result=validate_replay(folder,panel,cfg);results.append(dict(mode=mode,**result));print(results[-1],flush=True)
        finally:env.close()
    write_json(out/'environment.json',dict(passed=True,modes=results))


if __name__=='__main__':stress()
