# -*- coding: utf-8 -*-
"""真实 Backtrader 撮合的手算场景，不用旧模拟器作预期答案。"""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location('ep_bt', Path(__file__).with_name('核对市场EP融资_Backtrader.py'))
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module  # Backtrader 元类从模块注册表解析参数类
spec.loader.exec_module(module)


def frame(targets, intraday=None, overnight=None, dates=None, previous=None):
    n = len(targets)
    days = pd.to_datetime(dates) if dates is not None else pd.date_range('2026-01-02', periods=n)
    prior = pd.to_datetime(previous) if previous is not None else days-pd.Timedelta(days=1)
    return pd.DataFrame(dict(time=days, previous_day=prior, full=targets,
        intraday_return=np.zeros(n) if intraday is None else intraday,
        overnight_return=np.zeros(n) if overnight is None else overnight))


def test_initial_open_execution_fee_and_no_preentry_overnight_profit():
    curve, orders = module.run_backtrader(frame([1.], intraday=[.1], overnight=[.5]), 'full',
        initial_equity=100, annual_interest=0, cost=.001)
    purchase = 200/1.002
    assert len(orders) == 1
    assert orders.status.iloc[0] == 'Completed'
    assert orders.price.iloc[0] == pytest.approx(1500)
    assert orders.signed_value.iloc[0] == pytest.approx(purchase)
    assert orders.commission.iloc[0] == pytest.approx(purchase*.001)
    assert curve.equity.iloc[0] == pytest.approx(100-purchase*.001+purchase*.1)
    assert curve.equity.iloc[0] == pytest.approx(curve.broker_gross_assets.iloc[0]-curve.debt.iloc[0])


def test_native_order_size_does_not_use_same_day_close():
    _, up = module.run_backtrader(frame([.76], intraday=[.3]), 'full', initial_equity=100, cost=.001)
    _, down = module.run_backtrader(frame([.76], intraday=[-.3]), 'full', initial_equity=100, cost=.001)
    assert up['size'].iloc[0] == down['size'].iloc[0]
    assert up.price.iloc[0] == down.price.iloc[0]


def test_profit_expands_debt_and_loss_reduces_it_with_native_orders():
    curve, orders = module.run_backtrader(frame([1., 1., 1.], intraday=[.5, -.1, 0]), 'full',
        initial_equity=100, annual_interest=0, cost=0)
    np.testing.assert_allclose(curve.equity, [200, 160, 160])
    np.testing.assert_allclose(curve.debt, [100, 200, 160])
    np.testing.assert_allclose(orders.signed_value, [200, 100, -40])
    assert orders.reason.tolist() == ['initial', 'position_drift', 'credit_reduction']


def test_weekend_monthly_interest_paid_once_and_reserved_from_capacity():
    curve, orders = module.run_backtrader(frame([1., 1.], dates=['2026-01-30', '2026-02-02'],
        previous=['2026-01-29', '2026-01-30']), 'full', initial_equity=100, cost=0)
    interest = 100*.04*3/365
    assert curve.interest.iloc[1] == pytest.approx(interest)
    assert curve.interest_paid.iloc[1] == pytest.approx(interest)
    assert curve.accrued_interest.iloc[1] == 0
    assert curve.equity.iloc[1] == pytest.approx(100-interest)
    assert curve.debt.iloc[1] == pytest.approx(100-interest)
    assert len(orders) == 2


def test_half_target_has_no_debt_or_interest():
    curve, _ = module.run_backtrader(frame([.5, .5, .5], intraday=[.1, -.1, .05]), 'full',
        initial_equity=100, cost=.001)
    np.testing.assert_allclose(curve.debt, 0, atol=1e-12)
    np.testing.assert_allclose(curve.interest, 0, atol=1e-12)
    np.testing.assert_allclose(curve.equity_exposure, 1, atol=1e-12)
    assert curve.equity.iloc[-1] == pytest.approx(100/1.001*1.1*.9*1.05)


def test_small_drift_does_not_trade_but_target_change_does():
    curve, orders = module.run_backtrader(frame([.76, .76, .78], intraday=[.005, 0, 0]), 'full',
        initial_equity=100, cost=0, annual_interest=0)
    assert curve.traded.tolist() == [1, 0, 1]
    assert len(orders) == 2
    assert curve.equity_exposure.iloc[-1] == pytest.approx(1.56)


def test_nonpositive_equity_stops_native_replay():
    with pytest.raises(ValueError, match='净资产非正'):
        module.run_backtrader(frame([1.], intraday=[-.6]), 'full', initial_equity=100, cost=0)


def test_invalid_returns_and_targets_are_rejected():
    with pytest.raises(ValueError, match='市场收益'):
        module.run_backtrader(frame([1.], intraday=[np.nan]), 'full')
    with pytest.raises(ValueError, match='目标仓位'):
        module.run_backtrader(frame([1.1]), 'full')
