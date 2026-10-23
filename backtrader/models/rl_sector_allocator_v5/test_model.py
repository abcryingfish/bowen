"""加载和配置边界：必须拒绝静默截断、错位输入和隐式记忆重置。"""
import sys
from pathlib import Path
from types import SimpleNamespace
import json
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v5.model import PolicyBundle
from models.rl_sector_allocator_v5.config import Config
from models.rl_sector_allocator_v5.mlflow_model import SectorPolicyModel


def test_dates_reject_outside_snapshot_and_reversed():
    panel=SimpleNamespace(dates=np.array(['2016-01-04','2025-12-31']))
    assert PolicyBundle.check_dates(panel,'2017-01-01','2025-12-31')==('2017-01-01','2025-12-31')
    for start,end in [('2016-01-01','2022-01-01'),('2024-01-01','2026-01-01'),('2024-01-01','2023-01-01')]:
        with pytest.raises(ValueError):PolicyBundle.check_dates(panel,start,end)


def test_mlflow_states_are_per_account_and_explicit():
    model=SectorPolicyModel();model.recurrent=True
    def predict(obs,state,episode_start,deterministic):
        h,c=state
        h=h*(~episode_start)[None,:,None]+1
        return np.zeros((len(obs),91),np.float32),(h,c)
    model.policy=SimpleNamespace(observation_space=SimpleNamespace(shape=(3711,)),predict=predict)
    inputs=dict(observation=np.zeros((2,3711),np.float32),hidden=np.full((2,1,64),4,np.float32),
        cell=np.zeros((2,1,64),np.float32),episode_start=np.array([False,True]))
    out=model.predict(None,inputs)
    assert np.all(out['hidden'][0]==5) and np.all(out['hidden'][1]==1)
    assert np.all(inputs['hidden']==4)
    with pytest.raises(ValueError):model.predict(None,{**inputs,'hidden':np.zeros((1,2,64),np.float32)})


def test_policy_bundle_rejects_implicit_lstm_reset():
    bundle=object.__new__(PolicyBundle);bundle.metadata={'algorithm':'lstm_ppo'}
    with pytest.raises(ValueError,match='记忆'):bundle.predict(np.zeros(3711,np.float32),episode_start=[False])


def test_configured_backtest_forwards_rl_parameters_only(monkeypatch):
    import configurable_backtest as entry
    captured=[];monkeypatch.setattr(entry,'run_registered_model',lambda **kwargs:captured.append(kwargs) or {})
    config=dict(codes=['881101.THS'],start_date='2024-01-01',end_date='2025-12-31',
        adopt_model='rl_sector_allocator_v5',model_parameters={'parameters':{'slippage':.006}})
    entry.run_configured_backtest(config)
    assert captured[-1]['model_parameters']==config['model_parameters']
    entry.run_configured_backtest({**config,'adopt_model':'configurable_signal_rules'})
    assert 'model_parameters' not in captured[-1]


def test_normalization_order_and_account_consistency():
    b=object.__new__(PolicyBundle);b.codes=['881101.THS'];b.n=1
    b.schema=dict(sector_features=['a','b'],position_features=['weight','floating_pnl','holding_days','days_since_trade','last_delta_weight','valid'],
        market_features=['market'],account_features=['exposure','cash_ratio'])
    b.normalization=dict(sector_mean=[1,2],sector_std=[2,2],market_mean=[0],market_std=[1],clip=8)
    sectors=pd.DataFrame([[3,4]],index=b.codes,columns=['a','b'])
    positions=pd.DataFrame([[.8,0,0,0,0,1]],index=b.codes,columns=b.schema['position_features'])
    obs=b.observation(sectors,positions,{'market':2},{'exposure':.8,'cash_ratio':.2})
    np.testing.assert_allclose(obs[:2],[1,1])
    with pytest.raises(ValueError,match='顺序'):b.observation(sectors[['b','a']],positions,{'market':2},{'exposure':.8,'cash_ratio':.2})
    with pytest.raises(ValueError,match='不一致'):b.observation(sectors,positions,{'market':2},{'exposure':.5,'cash_ratio':.5})
