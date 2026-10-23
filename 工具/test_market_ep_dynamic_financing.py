# -*- coding: utf-8 -*-
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec=importlib.util.spec_from_file_location('dynamic_financing',Path(__file__).with_name('回测市场EP动态融资仓位.py'))
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def frame(targets, intraday=None, overnight=None, dates=None, previous=None, key='full'):
    n=len(targets)
    dates=pd.to_datetime(dates) if dates is not None else pd.date_range('2026-01-02',periods=n)
    previous=pd.to_datetime(previous) if previous is not None else dates-pd.Timedelta(days=1)
    return pd.DataFrame(dict(time=dates,previous_day=previous,overnight_return=np.zeros(n) if overnight is None else overnight,
                            intraday_return=np.zeros(n) if intraday is None else intraday,**{key:targets}))


def test_credit_expands_with_profits_even_without_target_change():
    c=module.finance_simulate(frame([1,1],intraday=[.5,0]),'full',100,annual_interest=0,cost=0)
    assert c.equity.tolist()==[200,200]
    assert c.debt.tolist()==[100,200]
    assert c.stock.tolist()==[300,400]
    assert c.trade_reason.tolist()==['initial','position_drift']


def test_loss_contracts_credit_at_next_open():
    c=module.finance_simulate(frame([1,1],intraday=[-.1,0]),'full',100,annual_interest=0,cost=0)
    assert c.equity.tolist()==[80,80]
    assert c.debt.tolist()==[100,80]
    assert c.stock.tolist()==[180,160]
    assert c.credit_breach_close.tolist()==[1,0]
    assert c.trade_reason.iloc[1]=='credit_reduction'


def test_fees_cannot_push_initial_debt_above_dynamic_equity():
    c=module.finance_simulate(frame([1]),'full',100,annual_interest=0,cost=.001)
    assert c.stock.iloc[0]==pytest.approx(200/1.002)
    assert c.debt.iloc[0]==pytest.approx(c.equity.iloc[0])
    assert c.equity.iloc[0]+c.fee.iloc[0]==pytest.approx(100)


def test_half_position_is_unlevered_and_fee_funded_from_equity():
    c=module.finance_simulate(frame([.5]),'full',100,cost=.001)
    assert c.debt.iloc[0]==pytest.approx(0,abs=1e-8)
    assert c.stock.iloc[0]==pytest.approx(c.equity.iloc[0])


def test_weekend_interest_reserve_and_monthly_settlement_balance():
    f=frame([1,1],dates=['2026-01-30','2026-02-02'],previous=['2026-01-29','2026-01-30'])
    c=module.finance_simulate(f,'full',100,cost=0)
    charge=100*.04*3/365
    assert c.interest.iloc[1]==pytest.approx(charge)
    assert c.interest_paid.iloc[1]==pytest.approx(charge)
    assert c.accrued_interest.iloc[1]==0
    assert c.equity.iloc[1]==pytest.approx(100-charge)
    assert c.debt.iloc[1]==pytest.approx(100-charge)


def test_interest_reserve_without_payment_still_reduces_credit():
    c=module.finance_simulate(frame([1,1]),'full',100,cost=0)
    assert c.accrued_interest.iloc[1]>0
    assert c.debt.iloc[1]+c.accrued_interest.iloc[1]==pytest.approx(c.equity_after_trade.iloc[1])
    assert c.trade_reason.iloc[1]=='credit_reduction'


def test_drift_below_two_points_does_not_trade_but_signal_does():
    f=frame([.76,.76,.78],intraday=[.005,0,0],key='linear')
    c=module.finance_simulate(f,'linear',100,cost=0,annual_interest=0)
    assert c.traded.tolist()==[1,0,1]


def test_no_overnight_profit_before_initial_entry():
    c=module.finance_simulate(frame([1],overnight=[.5],intraday=[.1]),'full',100,cost=0,annual_interest=0)
    assert c.equity.iloc[0]==pytest.approx(120)


def test_zero_threshold_resets_exact_leverage_each_open():
    c=module.finance_simulate(frame([1,1,1],intraday=[.005,.005,0]),'full',100,cost=0,annual_interest=0,drift_threshold=0)
    np.testing.assert_allclose(c.equity_exposure,2)
    assert c.traded.sum()==3


def test_nonpositive_equity_fails_explicitly():
    with pytest.raises(ValueError,match='净资产非正'):
        module.finance_simulate(frame([1],intraday=[-.6]),'full',100,cost=0)
