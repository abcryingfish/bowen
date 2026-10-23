import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator.config import Config as RealConfig
from models.rl_sector_allocator.environment import Panel, SectorEnv, action_weights, plan_orders


def Config(**kwargs):
    return RealConfig(**dict(dict(initial_exposure=0,max_exposure=1),**kwargs))


def panel(close,opening=None):
    p=object.__new__(Panel)
    p.close=np.array(close,float)
    if p.close.ndim==1:p.close=p.close[:,None]
    p.open=p.close.copy() if opening is None else np.array(opening,float).reshape(p.close.shape)
    p.n=p.close.shape[1];p.codes=np.array([f'881{j:03}.THS' for j in range(p.n)])
    p.dates=pd.bdate_range('2017-01-03',periods=len(p.close)).strftime('%Y-%m-%d').to_numpy()
    p.valid=np.ones_like(p.close,bool);p.trade=p.valid.copy()
    p.features=np.zeros((*p.close.shape,35),np.float32);p.market=np.zeros((len(p.close),5),np.float32)
    return p


@pytest.mark.parametrize('mode,price,date',[('close',10.,'2017-01-03'),('next_open',10.5,'2017-01-04')])
def test_bt_fill_nav_cost_timing_and_terminal(mode,price,date):
    env=SectorEnv(panel([10,14],[10,10.5]),Config(execution=mode,initial_cash=1000,exposure_penalty=0),record=True)
    try:
        obs,info=env.reset(seed=7)
        assert info['nav']==1000 and not env.orders
        obs,reward,done,truncated,info=env.step_target([.1])
        assert done and not truncated and env.observation_space.contains(obs)
        assert len(env.orders)==1 and len(env.actions)==1
        order=env.orders[0];q=order['size']
        assert order['date']==date and order['decision_date']=='2017-01-03'
        assert order['price']==pytest.approx(price*1.005)
        assert q!=int(q)
        expected_cash=1000-q*price*1.005*1.0003
        expected_nav=expected_cash+q*14
        assert info['cash']==pytest.approx(expected_cash)
        assert info['nav']==pytest.approx(expected_nav)
        assert order['commission']==pytest.approx(q*price*1.005*.0003)
        assert reward==pytest.approx(100*(np.log(expected_nav/1000)-.0005*info['turnover']))
        with pytest.raises(RuntimeError):env.step([0,1])
    finally:env.close()
    assert env.thread is None


@pytest.mark.parametrize('price,buy,sell',[(11,False,True),(9,True,False),(10.98,True,True),(9.02,True,True)])
def test_directional_limit_and_equality(price,buy,sell):
    cfg=Config(max_weight=1,turnover_limit=2)
    sizes,_=plan_orders([0],[price],[10],np.array([True]),np.array([.5]),1000,cfg)
    assert bool(sizes[0]>0)==buy
    sizes,_=plan_orders([50],[price],[10],np.array([True]),np.array([0]),500,cfg)
    assert bool(sizes[0]<0)==sell


def test_next_open_guard_uses_open_not_future_close():
    env=SectorEnv(panel([10,10],[10,11]),Config(execution='next_open'),record=True)
    try:
        env.reset();env.step_target([.1]);assert not env.orders
    finally:env.close()


@pytest.mark.parametrize('mode',['close','next_open'])
def test_sells_fund_buys_and_round_trip_fees(mode):
    env=SectorEnv(panel([[10,20]]*4),Config(execution=mode,initial_cash=1000,max_weight=1,turnover_limit=2),record=True)
    try:
        env.reset()
        env.step_target([.5,0]);env.step_target([0,.5]);_,_,done,_,info=env.step_target([0,0])
        assert done
        assert [o['side'] for o in env.orders]==['buy','sell','buy','sell']
        assert [o['code'] for o in env.orders]==[env.panel.codes[i] for i in [0,0,1,1]]
        assert np.max(np.abs(env.positions[-1]['quantities']))<1e-9
        costs=sum(o['commission']+o['size']*o['reference_price']*.005 for o in env.orders)
        assert info['nav']==pytest.approx(1000-costs)
        assert info['cash']==pytest.approx(info['nav'])
    finally:env.close()


def test_masks_cash_deadband_turnover_and_reset():
    p=panel([[10]*10]*5);p.valid[:,0]=False
    env=SectorEnv(p,Config(initial_cash=1000),episode_days=2,record=True)
    try:
        obs,info=env.reset(seed=99);date=info['date']
        _,_,_,_,info=env.step(np.ones(11))
        assert info['turnover']<=.2+1e-10
        assert env.panel.codes[0] not in [o['code'] for o in env.orders]
        assert info['cash']>=0
        obs,info=env.reset(seed=99)
        assert info['date']==date and info['nav']==1000 and not env.orders
        _,_,_,_,info=env.step(np.zeros(11))
        assert info['nav']==1000 and not env.orders
    finally:env.close()
    sizes,_=plan_orders([10],[10],[10],np.array([True]),np.array([.104]),900,Config(max_weight=.2))
    assert sizes[0]==0
    assert action_weights([0,0],[True],Config()).sum()==0


def test_gym_api():
    from gymnasium.utils.env_checker import check_env
    env=SectorEnv(panel([10]*5),Config())
    try:check_env(env,skip_render_check=True)
    finally:env.close()


def test_exposure_independent_of_number_of_valid_sectors():
    cfg=Config()
    for n in (10,40,90):
        valid=np.ones(n,bool)
        for action,total in [(-1,.75),(0,.8),(1,.85)]:
            w=action_weights(np.r_[np.zeros(n),action],valid,cfg,np.full(n,.8/n))
            assert w.sum()==pytest.approx(total)
            assert w.max()<=cfg.max_weight


def test_average_exposure_reward_telescopes_and_does_not_force_daily_minimum():
    cfg=Config(max_weight=1,turnover_limit=2,commission=0,slippage=0)
    env=SectorEnv(panel([10]*4),cfg,record=True)
    try:
        obs,_=env.reset();total=0
        for target in ([1],[1],[0]):
            obs,reward,_,_,info=env.step_target(target);total+=reward
        assert info['exposure']==pytest.approx(0)  # 允许主动空仓，不强制80%。
        mean=np.mean([r['exposure'] for r in env.ledger])
        expected=cfg.exposure_penalty*(len(env.ledger)*max(0,.8-mean)**2-.8**2)
        assert sum(r['exposure_penalty_cost'] for r in env.ledger)==pytest.approx(expected)
        assert obs[-2]==pytest.approx(mean)
        assert info['mean_exposure']==pytest.approx(mean)
    finally:env.close()


@pytest.mark.parametrize('mode',['close','next_open'])
def test_actual_initial_build_and_zero_action_hold(mode):
    cfg=RealConfig(execution=mode,initial_cash=1000)
    env=SectorEnv(panel([[10.]*10]*20),cfg,record=True)
    try:
        obs,info=env.reset(seed=9)
        assert .798<=info['exposure']<=.802
        assert len(env.ledger)>=5 and len(env.orders)>0
        assert all(o['phase']=='initial_build' for o in env.orders)
        assert all(r['turnover']<=.2+1e-8 for r in env.ledger)
        assert info['nav']<1000 and info['total_commission']>0
        count=len(env.orders);nav=info['nav'];qty=env.positions[-1]['quantities']
        obs,_,_,_,info=env.step(np.zeros(11))
        assert len(env.orders)==count and info['nav']==pytest.approx(nav)
        np.testing.assert_array_equal(env.positions[-1]['quantities'],qty)
    finally:env.close()


def test_residual_action_limits_and_passive_overweight():
    cfg=RealConfig();current=np.full(20,.04);a=np.r_[np.linspace(-1,1,20),1]
    w=action_weights(a,np.ones(20,bool),cfg,current)
    assert w.sum()==pytest.approx(.85)
    assert abs(w-current).max()<=cfg.max_sector_step+1e-9
    high=np.full(20,.05)
    w=action_weights(np.zeros(21),np.ones(20,bool),cfg,high)
    assert w.sum()<=.95+1e-9


def test_total_exposure_cap_after_deadband_filters_sells():
    cfg=RealConfig(max_weight=.2)
    qty=np.array([14.]+[9.]*9);prices=np.ones(10)
    # 当前95%，目标总95%；分散小卖单被死区忽略，大买单仍可触发。
    target=np.array([.18]+[.77/9]*9)
    sizes,_=plan_orders(qty,prices,prices,np.ones(10,bool),target,5.,cfg)
    fill=prices*(1+np.sign(sizes)*cfg.slippage)
    final_cash=5.-np.dot(sizes,fill)-np.dot(abs(sizes),fill)*cfg.commission
    holdings=np.dot(qty+sizes,prices)
    assert holdings/(holdings+final_cash)<=.95+1e-10


def test_passive_limit_reduction_not_blocked_by_deadband():
    cfg=RealConfig();qty=np.full(90,96/90)
    sizes,plan=plan_orders(qty,np.ones(90),np.ones(90),np.ones(90,bool),np.full(90,.95/90),4.,cfg)
    assert (sizes<0).all() and plan['projected_exposure']<.95


def test_global_adjustment_survives_individual_deadbands():
    cfg=RealConfig();qty=np.full(90,80/90)
    sizes,plan=plan_orders(qty,np.ones(90),np.ones(90),np.ones(90,bool),np.full(90,.85/90),20.,cfg)
    assert (sizes>0).all()
    assert .848<plan['projected_exposure']<=.85+1e-10
