"""审计器必须抓住金额自洽但市场价格错误、漏单、时序和成本/PnL异常。"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator.test_environment import panel
from models.rl_sector_allocator.environment import SectorEnv
from models.rl_sector_allocator.config import Config
from models.rl_sector_allocator.trade_review import review


def fixture(folder,mode):
    p=panel([[10.]*10]*16);cfg=Config(execution=mode,initial_cash=10000)
    env=SectorEnv(p,cfg,record=True)
    try:
        env.reset(seed=1);done=False;n=0
        while not done:
            action=np.r_[np.zeros(10),1 if n%2==0 else -1]
            _,_,done,_,_=env.step(action);n+=1
        for name,data in [('ledger',env.ledger),('orders',env.orders),('positions',env.positions),('actions',env.actions)]:
            pd.DataFrame(data).to_parquet(folder/f'{name}.parquet',index=False)
    finally:env.close()
    return p,cfg


@pytest.mark.parametrize('mode',['close','next_open'])
def test_clean_execution_and_economic_fields(tmp_path,mode):
    p,cfg=fixture(tmp_path,mode)
    stats,trades,days,issues=review(tmp_path,p,cfg)
    assert not issues and stats['policy_orders']>0
    assert len(trades)==stats['orders'] and stats['reverse_5d']>0
    assert all(r['decision_date']<=r['date'] for r in trades)


@pytest.mark.parametrize('corruption,expected',[
    ('reference','reference_matches_original_market'),('pnl','realized_pnl'),
    ('omit','execution_matches_saved_target'),('date','decision_fill_timing'),('cost','daily_cost_basis')])
def test_detects_corruption(tmp_path,corruption,expected):
    p,cfg=fixture(tmp_path,'next_open')
    frame=pd.read_parquet(tmp_path/'orders.parquet')
    if corruption=='reference':frame.loc[0,'reference_price']*=1.01
    elif corruption=='pnl':frame.loc[0,'pnl']=123.
    elif corruption=='omit':frame=frame.iloc[1:].copy()
    elif corruption=='date':frame.loc[0,'date']=p.dates[2]
    elif corruption=='cost':
        pos=pd.read_parquet(tmp_path/'positions.parquet');pos.at[2,'cost']=pos.iloc[2]['cost']+3
        pos.to_parquet(tmp_path/'positions.parquet',index=False)
    frame.to_parquet(tmp_path/'orders.parquet',index=False)
    _,_,_,issues=review(tmp_path,p,cfg)
    assert expected in {r['check'] for r in issues}
