import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
from dataclasses import replace
import numpy as np
import pandas as pd
import pytest
from models.rl_sector_allocator_v11_execution_repair.environment import Panel,SectorEnv
from models.rl_sector_allocator_v11_execution_repair.config import Config
from models.rl_sector_allocator_v11_execution_repair.constraints import initial_weights,trade_permissions,constrained_weights
from models.rl_sector_allocator_v11_execution_repair.feature_config import SECTOR_WIDTH,POSITION_NAMES,weight_vectors,load_profile
from models.rl_sector_allocator_v11_execution_repair.checks import validate_replay
from models.rl_sector_allocator_v11_execution_repair.training import make_model,model_class

def panel(days=85):
    p=object.__new__(Panel);p.n=25;p.codes=np.array([f'881{j:03}.THS' for j in range(p.n)])
    p.dates=pd.bdate_range('2019-01-02',periods=days).strftime('%Y-%m-%d').to_numpy().astype('U10')
    p.close=np.full((days,p.n),10.);p.close[25:40]*=.96;p.close[40:]*=1.04
    p.open=p.close.copy();p.features=np.zeros((days,p.n,35),np.float32)
    p.market=np.zeros((days,5),np.float32);p.valid=np.ones((days,p.n),bool);p.trade=p.valid.copy()
    p.probabilities=np.zeros((days,p.n,6));p.probabilities[:,:,::2]=np.arange(p.n)[None,:,None]/100
    return p

def test_selection_and_cooldown():
    p=panel();cfg=Config();w=initial_weights(p,0,cfg)
    assert (w>0).sum()==20 and w.sum()==pytest.approx(.8)
    assert np.flatnonzero(w)[0]==5
    entry=np.zeros(p.n,int);trade=np.zeros(p.n,int);side=np.ones(p.n,int)
    b,s,m,remaining=trade_permissions(1,p.dates,entry,trade,side,cfg)
    assert not b.any() and not s.any() and not m.any()
    b,s,m,_=trade_permissions(5,p.dates,entry,trade,side,cfg)
    assert b.all() and s.all() and not m.any()
    assert len(weight_vectors(load_profile('balanced'))[1])==25

@pytest.mark.parametrize('mode',['next_open','close'])
def test_bt_constraints_account_audit(tmp_path,mode):
    p=panel();cfg=Config(execution=mode);env=SectorEnv(p,cfg,record=True)
    try:
        obs,info=env.reset(seed=2);assert obs.shape==(p.n*SECTOR_WIDTH+25,)
        rng=np.random.default_rng(9)
        while not env.terminated:env.step(rng.uniform(-1,1,p.n+1))
        for name in ('ledger','orders','positions','actions'):
            pd.DataFrame(getattr(env,name)).to_parquet(tmp_path/f'{name}.parquet',index=False)
        validate_replay(tmp_path,p,cfg)
        assert max(np.count_nonzero(np.array(r['quantities'])>1e-10) for r in env.positions)<=20
        previous={};entry={};qty={}
        for row in env.orders:
            code=row['code'];gi=int(np.searchsorted(p.dates,row['date']));sign=1 if row['side']=='buy' else -1
            if row['phase']=='policy' and row['risk_size']<1e-8 and code in previous:
                day,old=previous[code]
                assert gi-day>=(cfg.reverse_cooldown if old!=sign else cfg.same_direction_cooldown)
            if qty.get(code,0)<=1e-8:entry[code]=pd.Timestamp(row['date'])
            qty[code]=qty.get(code,0)+sign*row['size']
            if qty[code]<=1e-8 and not row['risk_size']>1e-8:
                assert pd.Timestamp(row['date'])>=entry[code]+pd.DateOffset(months=1)
            previous[code]=(gi,sign)
    finally:env.close()

@pytest.mark.parametrize('algorithm',['ppo','lstm_ppo'])
def test_training_reload(tmp_path,algorithm):
    import torch
    torch.set_num_threads(1)
    env=SectorEnv(panel(),Config(),start='2019-01-01',end='2019-05-01')
    try:
        model=make_model(algorithm,env,11);model.learn(512);model.save(tmp_path/'model.zip')
        loaded=model_class(algorithm).load(tmp_path/'model.zip',device='cpu')
        obs,_=env.reset();a,_=model.predict(obs,state=None,episode_start=np.ones(1,bool),deterministic=True)
        b,_=loaded.predict(obs,state=None,episode_start=np.ones(1,bool),deterministic=True)
        np.testing.assert_allclose(a,b)
    finally:env.close()


class ZeroPolicy:
    def __init__(self,n):self.n=n
    def predict(self,obs,state=None,episode_start=None,deterministic=True):
        return np.zeros(self.n+1),None


@pytest.mark.parametrize('mode',['next_open','close'])
def test_counterfactual_replay_and_boundary(mode):
    from models.rl_sector_allocator_v11_execution_repair.counterfactual import compare_event
    p=panel();cfg=Config(execution=mode,counterfactual_weight=.1)
    action=np.zeros(p.n+1);action[5]=.9;action[24]=-.9
    result=compare_event(p,cfg,ZeroPolicy(p.n),0,len(p.dates)-1,[np.zeros(p.n+1)]*8,action,20)
    assert np.isfinite(result['adjustment_value'])
    assert result['scaled_penalty']>=0
    # 相同零动作、无费用差异必为零；实际与跳过分支的初始状态在函数内逐项核验。
    flat=panel();flat.close[:]=10;flat.open[:]=10
    same=compare_event(flat,cfg,ZeroPolicy(p.n),0,len(p.dates)-1,[],np.zeros(p.n+1),20)
    assert abs(same['adjustment_value'])<1e-12
    with pytest.raises(ValueError,match='窗口'):
        compare_event(p,cfg,ZeroPolicy(p.n),0,15,[],action,20)


def test_counterfactual_penalty_is_applied_to_original_action():
    from models.rl_sector_allocator_v11_execution_repair.counterfactual import CounterfactualCallback
    import torch
    torch.set_num_threads(1)
    cfg=Config(counterfactual_weight=.1)
    env=SectorEnv(panel(),cfg,start='2019-01-01',end='2019-05-01',record=True)
    try:
        class VerifiedCallback(CounterfactualCallback):
            def _on_rollout_end(self):
                before=self.model.rollout_buffer.rewards.copy()
                count=len(self.records)
                super()._on_rollout_end()
                if len(self.records)>count:
                    row=self.records[-1];expected=before.copy()
                    expected[row['rollout_index'],0]-=row['scaled_penalty']
                    np.testing.assert_array_equal(self.model.rollout_buffer.rewards,expected)
        model=make_model('lstm_ppo',env,22);callback=VerifiedCallback(env,22)
        model.learn(512,callback=callback)
        assert callback.records
        assert all(r['maturity_date']>r['decision_date'] for r in callback.records)
        assert np.isfinite(model.rollout_buffer.advantages).all()
    finally:env.close()


@pytest.mark.parametrize('mode',['next_open','close'])
def test_drawdown_risk_exit_bypasses_cooldown(mode):
    p=panel(100)
    p.close[:]=10.
    for i in range(12,45):p.close[i:]=10.*(.98**(i-11))
    p.open=p.close.copy()
    env=SectorEnv(p,Config(execution=mode,reverse_cooldown=100,same_direction_cooldown=100),record=True)
    try:
        env.reset()
        while not env.terminated:env.step(np.zeros(p.n+1))
        risk=[r for r in env.orders if r['risk_reason']=='portfolio_drawdown' and r['risk_size']>0]
        assert risk and all(r['side']=='sell' for r in risk)
        assert any(r['risk_mode'] and r['exposure']<=.501 for r in env.ledger)
    finally:env.close()


def test_directional_limit_and_frozen_permissions():
    from models.rl_sector_allocator_v11_execution_repair.execution import plan_orders
    cfg=Config();qty=np.array([100.,100.]);prices=np.array([11.,9.]);previous=np.array([10.,10.])
    sizes,_=plan_orders(qty,prices,previous,np.ones(2,bool),np.array([.08,0.]),20000.,cfg)
    assert sizes[0]<=0 and sizes[1]>=0
    sizes,_=plan_orders(qty,prices,previous,np.ones(2,bool),np.array([0.,.08]),20000.,cfg)
    assert sizes[0]<0 and sizes[1]>0


def test_new_slot_minimum_and_limit():
    from models.rl_sector_allocator_v11_execution_repair.execution import plan_orders
    cfg=Config();prices=np.ones(25);qty=np.r_[np.full(19,400.),np.zeros(6)];cash=2400.
    target=qty/10000.;target[19]=.02
    permissions=(np.ones(25,bool),np.ones(25,bool),np.ones(25,bool))
    sizes,info=plan_orders(qty,prices,prices,np.ones(25,bool),target,cash,cfg,permissions)
    fills=prices*(1+np.sign(sizes)*cfg.slippage)
    nav=cash-np.dot(sizes,fills)-np.dot(np.abs(sizes),fills)*cfg.commission+np.dot(qty+sizes,prices)
    assert sizes[19]>=.02*nav-1e-6
    assert np.count_nonzero(qty+sizes>1e-10)==20
    target[20]=.02;qty[19]=200.;cash=2200.
    sizes,info=plan_orders(qty,prices,prices,np.ones(25,bool),target,cash,cfg,permissions)
    assert sizes[20]==0 and np.count_nonzero(qty+sizes>1e-10)==20


@pytest.mark.parametrize('algorithm',['ppo','lstm_ppo'])
def test_categorical_training_counterfactual_and_reload(tmp_path,algorithm):
    from models.rl_sector_allocator_v11_execution_repair.counterfactual import CounterfactualCallback
    import torch
    torch.set_num_threads(1)
    env=SectorEnv(panel(),Config(action_mode='discrete',counterfactual_weight=.1),start='2019-01-01',end='2019-05-01',record=True)
    try:
        model=make_model(algorithm,env,11);cb=CounterfactualCallback(env,11)
        model.learn(512,callback=cb);assert cb.records
        assert np.isin(env.decision_history,[0,1,2]).all()
        model.save(tmp_path/'discrete.zip');loaded=model_class(algorithm).load(tmp_path/'discrete.zip')
        obs,_=env.reset();start=np.ones(1,bool)
        a,_=model.predict(obs,episode_start=start,deterministic=True);b,_=loaded.predict(obs,episode_start=start,deterministic=True)
        np.testing.assert_array_equal(a,b)
    finally:env.close()
