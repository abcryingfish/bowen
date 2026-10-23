from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from .holding_records import sector_cycles,yearly_records


def fixture_data():
    p=SimpleNamespace(codes=['881001.THS'],dates=pd.bdate_range('2026-01-01','2026-03-10').strftime('%Y-%m-%d').to_numpy(),close=np.full((49,1),12.))
    p.close=np.full((len(p.dates),1),12.)
    orders=pd.DataFrame([
        dict(date='2026-01-02',code='881001.THS',side='buy',size=10.,price=10.,commission=1.,risk_size=0.,policy_size=10.),
        dict(date='2026-01-12',code='881001.THS',side='sell',size=3.,price=11.,commission=.3,risk_size=0.,policy_size=-3.),
        dict(date='2026-02-10',code='881001.THS',side='sell',size=7.,price=12.,commission=.7,risk_size=0.,policy_size=-7.)])
    return p,orders


def test_partial_sale_does_not_end_cycle_or_double_count_open_mark():
    p,o=fixture_data()
    r=sector_cycles(o.iloc[:2],p,'2026-02-08').iloc[0]
    assert r.status=='open' and r.exit_date=='' and r.valuation_date=='2026-02-06'
    assert r.remaining_quantity==7 and r.net_pnl==pytest.approx(15.7)
    assert r.realized_net_pnl==pytest.approx(2.4)
    assert r.unrealized_net_pnl==pytest.approx(13.3)
    assert r.minimum_month_met and not r.early_full_exit


def test_closed_cycle_reentry_and_account_identity():
    p,o=fixture_data();r=sector_cycles(o,p,'2026-02-10')
    assert len(r)==1 and r.iloc[0].net_pnl==pytest.approx(15.)
    assert r.iloc[0].remaining_quantity==0 and r.iloc[0].holding_calendar_days==39
    new=o.iloc[[0]].copy();new['date']='2026-02-11'
    r=sector_cycles(pd.concat([o,new],ignore_index=True),p,'2026-02-12')
    assert len(r)==2 and r.net_pnl.sum()==pytest.approx(34.)


def test_no_silent_oversell():
    p,o=fixture_data();o.loc[2,'size']=8
    with pytest.raises(ValueError,match='超卖'):sector_cycles(o,p,'2026-02-10')


def test_yearly_returns_include_first_day_and_compound():
    ledger=pd.DataFrame(dict(date=['2024-12-30','2024-12-31','2025-01-02','2025-12-31'],nav=[100.,110.,99.,121.],exposure=[.8]*4,turnover=[0.]*4))
    orders=pd.DataFrame(columns=['date','commission','price','reference_price','size','side'])
    y=yearly_records(ledger,orders,100.)
    assert y.total_return.to_list()==pytest.approx([.1,.1])
    assert y.max_drawdown.iloc[1]==pytest.approx(.1)
    assert np.prod(1+y.total_return)==pytest.approx(1.21)
