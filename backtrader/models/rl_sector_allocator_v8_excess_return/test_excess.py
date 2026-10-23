"""真实BT基准、无前视、相对收益口径与日期覆盖回归。"""
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
from dataclasses import replace
import numpy as np
import pytest
from models.rl_sector_allocator_v8_excess_return.test_environment import panel
from models.rl_sector_allocator_v8_excess_return.config import Config
from models.rl_sector_allocator_v8_excess_return.environment import SectorEnv
from models.rl_sector_allocator_v8_excess_return.evaluation import evaluate


@pytest.mark.parametrize('mode',['close','next_open'])
def test_same_hold_has_zero_excess_and_same_initial_cost(mode):
    p=panel();cfg=Config(execution=mode)
    result=evaluate(p,cfg,p.dates[0],p.dates[-1],'hold_initial')
    assert result['commission']>0 and result['slippage_cost']>0
    assert abs(result['excess_total_return'])<1e-12
    assert abs(result['relative_max_drawdown'])<1e-12
    env=SectorEnv(p,cfg,record=True)
    try:
        env.reset()
        while not env.terminated:env.step_target(None)
        for row in env.ledger:
            assert abs(row['nav']-row['benchmark_nav'])<1e-7
            assert abs(row['excess_log_return'])<1e-12
            expected=cfg.reward_scale*(row['excess_log_return']-row['drawdown_penalty_cost']-
                row['turnover_penalty_cost']-row['exposure_penalty_cost'])
            assert row['reward']==pytest.approx(expected)
    finally:env.close()


def test_future_prices_and_policy_do_not_change_past_benchmark():
    p=panel();changed=panel();changed.close[25:]*=1.5;changed.open=changed.close.copy()
    traces=[]
    for data in (p,changed):
        env=SectorEnv(data,Config(),record=True)
        try:
            obs,_=env.reset(seed=11);trace=[obs.copy()]
            for _ in range(12):
                obs,_,_,_,_=env.step(np.zeros(data.n+1));trace.append(obs.copy())
            traces.append((trace,[r['benchmark_nav'] for r in env.ledger]))
        finally:env.close()
    np.testing.assert_allclose(traces[0][0],traces[1][0],rtol=0,atol=0)
    np.testing.assert_allclose(traces[0][1],traces[1][1],rtol=0,atol=0)


def test_incomplete_dates_rejected():
    p=panel()
    with pytest.raises(ValueError,match='日期覆盖不足'):
        evaluate(p,Config(),p.dates[0],'2026-08-31','hold_initial')


def test_relative_compounding_and_selection():
    from models.rl_sector_allocator_v8_excess_return.training import selection_key
    a=dict(max_drawdown=.2,mean_exposure=.8,total_return=.3,excess_total_return=.05)
    b=dict(max_drawdown=.2,mean_exposure=.8,total_return=.4,excess_total_return=-.05)
    assert selection_key(a)>selection_key(b)
    p=panel();r=evaluate(p,replace(Config(),initial_exposure=.8),p.dates[0],p.dates[-1],'equal_weight')
    assert r['excess_total_return']==pytest.approx(r['total_return']-r['benchmark_total_return'])
    assert r['relative_total_return']==pytest.approx((1+r['total_return'])/(1+r['benchmark_total_return'])-1)
    assert r['excess_log_return']==pytest.approx(np.log1p(r['relative_total_return']))
