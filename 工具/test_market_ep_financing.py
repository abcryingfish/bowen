# -*- coding: utf-8 -*-
import importlib.util
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

spec=importlib.util.spec_from_file_location('financing',Path(__file__).with_name('回测市场EP融资仓位.py'))
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def frame(dates, previous, targets, overnight=None, intraday=None, key='linear'):
    n=len(dates)
    return pd.DataFrame(dict(time=pd.to_datetime(dates),previous_day=pd.to_datetime(previous),
        overnight_return=np.zeros(n) if overnight is None else overnight,
        intraday_return=np.zeros(n) if intraday is None else intraday,**{key:targets}))


def test_two_times_and_no_overnight_gain_before_entry():
    f=frame(['2026-01-02'],['2025-12-31'],[1],overnight=[.1],intraday=[.1])
    c=module.finance_simulate(f,'linear',100,100,cost=0)
    assert c.debt.iloc[0]==100
    assert c.equity.iloc[0]==pytest.approx(120)
    assert c.interest.iloc[0]==0


def test_half_position_no_borrow_without_cost():
    c=module.finance_simulate(frame(['2026-01-02'],['2025-12-31'],[.5]),'linear',100,100,cost=0)
    assert c.debt.iloc[0]==0
    assert c.stock.iloc[0]==100
    assert c.position.iloc[0]==.5


def test_weekend_interest_and_unpaid_interest_deduct_equity():
    f=frame(['2026-01-02','2026-01-05'],['2025-12-31','2026-01-02'],[1,1])
    c=module.finance_simulate(f,'linear',100,100,annual_interest=.04,cost=0)
    assert c.interest.iloc[1]==pytest.approx(100*.04*3/365)
    assert c.equity.iloc[1]==pytest.approx(100-100*.04*3/365)
    assert c.debt.iloc[1]==100
    assert c.traded.sum()==1


def test_monthly_interest_sell_preserves_credit_limit_and_counts_trade():
    f=frame(['2026-01-30','2026-02-02'],['2026-01-29','2026-01-30'],[1,1])
    c=module.finance_simulate(f,'linear',100,100,annual_interest=.04,cost=.001)
    assert c.debt.max()<=100+1e-10
    assert c.trade_reason.iloc[1]=='interest_payment'
    assert c.traded.sum()==2
    assert c.accrued_interest.iloc[1]==0
    assert c.interest_paid.iloc[1]==pytest.approx(100*.04*3/365)
    assert c.equity.iloc[-1]==pytest.approx(100-c.fee.sum()-c.interest.sum())


def test_target_sale_pays_down_loan_and_bookkeeping_closes():
    f=frame(['2026-01-02','2026-01-05'],['2025-12-31','2026-01-02'],[1,.5])
    c=module.finance_simulate(f,'linear',100,100,annual_interest=0,cost=0)
    assert c.debt.iloc[-1]==0
    assert c.stock.iloc[-1]==100
    np.testing.assert_allclose(c.stock+c.cash-c.debt-c.accrued_interest,c.equity)


def test_fixed_credit_does_not_grow_with_profit():
    f=frame(['2026-01-02','2026-01-05','2026-01-06'],['2025-12-31','2026-01-02','2026-01-05'],[1,.5,1],intraday=[.5,0,0])
    c=module.finance_simulate(f,'linear',100,100,annual_interest=0,cost=0)
    assert c.equity.iloc[-1]==200
    assert c.debt.max()==100
    assert c.stock.iloc[-1]==300


def test_metrics_include_initial_cost_and_actual_trades():
    f=frame(['2026-01-02','2026-01-05'],['2025-12-31','2026-01-02'],[1,1])
    c=module.finance_simulate(f,'linear',100,100,annual_interest=0,cost=.001)
    m=module.finance_metrics(c,100,pd.Timestamp('2025-12-31'))
    assert m['max_drawdown']==pytest.approx(c.nav.iloc[0]-1)
    assert m['trades']==1
