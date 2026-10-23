import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
import numpy as np
import pandas as pd
import pytest
from models.rl_sector_allocator_v7_repeat_learning.environment import Panel,SectorEnv
from models.rl_sector_allocator_v7_repeat_learning.config import Config
from models.rl_sector_allocator_v7_repeat_learning.checks import validate_replay
from models.rl_sector_allocator_v7_repeat_learning.feature_config import SECTOR_WIDTH,POSITION_NAMES


def panel(days=40):
    p=object.__new__(Panel);p.n=10;p.codes=np.array([f'881{j:03}.THS' for j in range(10)])
    p.dates=pd.bdate_range('2017-01-03',periods=days).strftime('%Y-%m-%d').to_numpy()
    p.close=np.full((days,10),10.);p.close[10:20]*=.95;p.close[20:]*=1.05
    p.open=p.close.copy();p.features=np.zeros((days,10,35),np.float32)
    p.market=np.zeros((days,5),np.float32);p.valid=np.ones((days,10),bool);p.trade=p.valid.copy()
    return p


@pytest.mark.parametrize('mode',['close','next_open'])
def test_real_bt_cost_features_are_cash_reconciled(tmp_path,mode):
    p=panel();cfg=Config(execution=mode);env=SectorEnv(p,cfg,record=True)
    try:
        obs,_=env.reset(seed=0);done=False;day=0
        assert obs.shape==(p.n*SECTOR_WIDTH+21,)
        while not done:
            a=np.zeros(p.n+1);a[0]=.8 if day%4<2 else -.8;a[-1]=.3 if day%4<2 else -.3
            obs,_,done,_,_=env.step(a);day+=1
            assert np.isfinite(obs).all()
        for name in ('ledger','orders','positions','actions'):
            pd.DataFrame(getattr(env,name)).to_parquet(tmp_path/f'{name}.parquet',index=False)
        validate_replay(tmp_path,p,cfg)
        assert len(env.positions[-1]['position_features_raw'][0])==len(POSITION_NAMES)
        assert any(o['side']=='sell' for o in env.orders)
    finally:env.close()
