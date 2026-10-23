import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v8_excess_return.config import Config
from models.rl_sector_allocator_v8_excess_return.execution import plan_orders,minimal_risk_sales


def test_real_training_failure_restores_existing_risk_before_ordinary_rotation():
    import json
    x=json.loads(Path(__file__).with_name('fee_failure_fixture.json').read_text(encoding='utf-8'))
    cfg=Config();s,info=plan_orders(**x,config=cfg)
    q=np.array(x['qty']);p=np.array(x['prices']);nav=x['cash']+np.dot(q,p)
    initial_risk=minimal_risk_sales(q*p,nav,np.array(x['valid'])&(p/np.array(x['previous_close'])-1>=-cfg.move_limit),cfg)
    assert info['risk_reference_total']>=initial_risk.sum()-1e-7
    fill=p*(1+np.sign(s)*cfg.slippage);cash=x['cash']-np.dot(s,fill)-np.dot(abs(s),fill)*cfg.commission
    final_nav=cash+np.dot(q+s,p)
    assert cash>=0 and not info['risk_unresolved']
    assert np.max((q+s)*p/final_nav)<=cfg.max_weight+1e-8
    assert info['expected_turnover']<=cfg.turnover_limit+1e-8


def test_fee_risk_credit_does_not_toggle_ordinary_sale_at_deadband():
    cfg=Config();q=np.array([1e6]+[7e6/89]*89);p=np.ones(90);target=q/1e7
    target[0]=.095;target[1]+=.005
    sizes,info=plan_orders(q,p,p,np.ones(90,bool),target,2e6,cfg)
    assert sizes[0]<-49000 and sizes[1]>49000
    assert info['risk_reference_total']==pytest.approx(0,abs=1e-7)
    assert info['projected_exposure']==pytest.approx(.8,abs=1e-8)
    assert not info['risk_unresolved']


def test_slight_global_breach_sells_only_minimum_not_all_negative_targets():
    cfg=Config();nav=10_000_000.;qty=np.full(90,.950262*nav/90);p=np.ones(90)
    target=qty/nav;target[:45]-=.001;target[45:]+=.001;target*=.95/target.sum()
    # 风控必要量不依赖任意板块调仓偏好。
    risk=minimal_risk_sales(qty,nav,np.ones(90,bool),cfg)
    fs=1-(1-cfg.slippage)*(1-cfg.commission)
    expected=(qty.sum()-.95*nav)/(1-.95*fs)
    assert risk.sum()==pytest.approx(expected,rel=1e-9)
    # 关闭普通调仓，只核验必要风险单，即使很多小目标卖单也不能放大。
    strict=Config(deadband=.005,relative_deadband=.05)
    sizes,info=plan_orders(qty,p,p,np.ones(90,bool),target,nav-qty.sum(),strict)
    assert -sizes.sum()==pytest.approx(expected,rel=1e-8)
    assert info['projected_exposure']==pytest.approx(.95,abs=1e-9)


def test_small_sector_preferences_can_trade_but_no_micro_orders():
    cfg=Config();nav=10_000_000.;q=np.full(90,.8*nav/90);p=np.ones(90)
    target=q/nav;target[:45]+=.0006;target[45:]-=.0006
    sizes,info=plan_orders(q,p,p,np.ones(90,bool),target,nav-q.sum(),cfg)
    assert (sizes>0).any() and (sizes<0).any()
    gross=abs(sizes)*p*(1+np.sign(sizes)*cfg.slippage)
    assert (gross[gross>1e-8]>=cfg.deadband*nav-1e-5).all()
    assert info['projected_exposure']==pytest.approx(.8,abs=1e-8)


def test_filtered_buy_does_not_cause_excess_sell():
    cfg=Config();q=np.full(90,80000/90);p=np.ones(90);target=q/100000
    target[0]-=.001;target[1:]+=.001/89
    sizes,info=plan_orders(q,p,p,np.ones(90,bool),target,20000,cfg)
    assert abs(sizes).max()<1e-7
    assert info['projected_exposure']==pytest.approx(.8)


def test_risk_works_for_single_sector_and_both_caps():
    cfg=Config();h=np.array([15.]+[81/89]*89)
    risk=minimal_risk_sales(h,100,np.ones(90,bool),cfg)
    nav=100-risk.sum()*(1-(1-cfg.slippage)*(1-cfg.commission))
    after=(h-risk)/nav
    assert after.max()<=.1+1e-9 and after.sum()<=.95+1e-9
    assert risk.sum()<6


@pytest.mark.parametrize('price,buy,sell',[(1.10,False,True),(.90,True,False),(1.098,True,True),(.902,True,True)])
def test_directional_limits(price,buy,sell):
    cfg=Config(max_weight=1,max_exposure=1,initial_exposure=0,turnover_limit=2,relative_deadband=0)
    b,_=plan_orders([0],[price],[1],[True],[.5],100,cfg)
    s,_=plan_orders([50],[price],[1],[True],[0],50,cfg)
    assert (b[0]>0)==buy and (s[0]<0)==sell


def test_random_stress_cash_turnover_and_caps():
    rng=np.random.default_rng(81);cfg=Config()
    for _ in range(600):
        p=rng.uniform(5,500,90);nav=1e7;w=rng.dirichlet(np.ones(90))*rng.uniform(.1,.98)
        w=np.minimum(w,.12);q=w*nav/p;cash=nav-w.sum()*nav
        t=rng.dirichlet(np.ones(90))*rng.uniform(.2,.95);t=np.minimum(t,.1)
        sizes,info=plan_orders(q,p,p,np.ones(90,bool),t,cash,cfg)
        assert info['expected_turnover']<=.2+1e-8 and (q+sizes).min()>=-1e-7
        if not info['risk_unresolved']:assert info['projected_exposure']<=.95+1e-8


def test_sell_all_never_exceeds_exact_fractional_quantity():
    rng=np.random.default_rng(73)
    cfg=Config(max_weight=1,max_exposure=1,turnover_limit=2,deadband=0,relative_deadband=0)
    for _ in range(500):
        quantity=10.**rng.uniform(-14,4);price=10.**rng.uniform(0,5)
        sizes,_=plan_orders([quantity],[price],[price],[True],[0.],quantity*price*.25,cfg)
        assert quantity+sizes[0]>=0


def test_single_cap_risk_dust_does_not_block_rotation_and_costs_close():
    cfg=Config();nav=1e7;p=np.ones(90)
    q=np.array([1500000.]+[6500000/89]*89)
    t=np.array([.1]+[.70/89]*89);t[1:45]-=.001;t[45:]+=.001*44/45
    risk=minimal_risk_sales(q,nav,np.ones(90,bool),cfg)
    assert np.count_nonzero(risk)==1
    sizes,info=plan_orders(q,p,p,np.ones(90,bool),t,2000000.,cfg)
    policy=np.asarray(info['policy_reference_by_sector'])
    assert (policy>1000).any() and (policy<-1000).any()
    fill=p*(1+np.sign(sizes)*cfg.slippage)
    final_nav=nav-np.sum(abs(sizes)*cfg.slippage)-np.sum(abs(sizes)*fill)*cfg.commission
    assert np.max((q+sizes)/final_nav)<=.1+1e-10
    # 风险量恰好覆盖单板块超限和本批真实成本，无预留未来调仓费用。
    assert (q[0]+sizes[0])/final_nav==pytest.approx(.1,abs=1e-10)


def test_random_concentrated_rotation_restores_all_tradable_caps():
    cfg=Config();rng=np.random.default_rng(137)
    for _ in range(300):
        q=rng.dirichlet(np.ones(90))*.8*1e7
        q[0]+=1e6;q[1]+=0.5e6
        t=np.minimum(rng.dirichlet(np.ones(90))*.9,.1)
        sizes,info=plan_orders(q,np.ones(90),np.ones(90),np.ones(90,bool),t,1e7-q.sum(),cfg)
        fill=1+np.sign(sizes)*cfg.slippage
        nv=1e7-np.sum(abs(sizes)*cfg.slippage)-np.sum(abs(sizes)*fill)*cfg.commission
        if not info['risk_unresolved']:
            assert np.max((q+sizes)/nv)<=.1+1e-8
            assert np.sum((q+sizes)/nv)<=.95+1e-8
