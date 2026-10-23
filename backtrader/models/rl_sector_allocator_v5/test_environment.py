import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v5.environment import Panel,SectorEnv
from models.rl_sector_allocator_v5.config import Config
from models.rl_sector_allocator_v5.checks import validate_replay


def panel(close,opening=None):
    p=object.__new__(Panel);p.close=np.array(close,float)
    if p.close.ndim==1:p.close=p.close[:,None]
    p.open=p.close.copy() if opening is None else np.array(opening,float).reshape(p.close.shape)
    p.n=p.close.shape[1];p.codes=np.array([f'881{j:03}.THS' for j in range(p.n)])
    p.dates=pd.bdate_range('2017-01-03',periods=len(p.close)).strftime('%Y-%m-%d').to_numpy()
    p.valid=np.ones_like(p.close,bool);p.trade=p.valid.copy()
    p.features=np.zeros((*p.close.shape,35),np.float32);p.market=np.zeros((len(p.close),5),np.float32)
    return p


@pytest.mark.parametrize('mode',['close','next_open'])
def test_real_bt_forced_risk_sell_with_zero_policy_action(tmp_path,mode):
    panel=object.__new__(Panel);panel.n=10;panel.codes=np.array([f'881{j:03}.THS' for j in range(10)])
    panel.dates=pd.bdate_range('2017-01-03',periods=20).strftime('%Y-%m-%d').to_numpy()
    panel.close=np.full((20,10),10.);panel.close[9:,0]=30.;panel.open=panel.close.copy()
    panel.features=np.zeros((20,10,35),np.float32);panel.market=np.zeros((20,5),np.float32)
    panel.valid=np.ones((20,10),bool);panel.trade=panel.valid.copy()
    cfg=Config(execution=mode);env=SectorEnv(panel,cfg,record=True)
    try:
        env.reset(seed=0);done=False
        while not done:_,_,done,_,_=env.step(np.zeros(11))
        risk=[o for o in env.orders if o['risk_size']>1e-10]
        assert risk and all(o['side']=='sell' for o in risk)
        assert max(env.positions[-1]['weights'])<=.1+1e-7
        for name in ('ledger','orders','positions','actions'):pd.DataFrame(getattr(env,name)).to_parquet(tmp_path/f'{name}.parquet',index=False)
        validate_replay(tmp_path,panel,cfg)
    finally:env.close()
