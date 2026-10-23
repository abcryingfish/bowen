"""E/P逐笔资金上限与收盘成交时序；使用真实Backtrader，不访问生产数据。"""
import sys
from pathlib import Path

import backtrader as bt
import pandas as pd
import pytest

BT_DIR = Path(__file__).resolve().parents[2]
if str(BT_DIR) not in sys.path:
    sys.path.append(str(BT_DIR))

from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import (
    DEFAULT_ANNUAL_INTEREST_RATE, FinancingBroker,
)


class CappedOrders(bt.Strategy):
    params = (("orders", None),)

    def __init__(self):
        self.completed = []
        self.rejected = []

    def next(self):
        for size, cap in (self.p.orders or {}).get(self.datetime.date(0).isoformat(), []):
            self.buy(size=size, finance_allowed=True, allocation_exposure_cap=cap)

    def notify_order(self, order):
        if order.status == order.Completed:
            self.completed.append(order)
        elif order.status in (order.Margin, order.Rejected):
            self.rejected.append(order)


def run_capped(orders, *, fee=0.0, prices=(10., 10., 10.)):
    cerebro = bt.Cerebro(stdstats=False)
    broker = FinancingBroker()
    broker.setcash(1000.)
    broker.set_coc(True)
    broker.setcommission(commission=fee)
    cerebro.setbroker(broker)
    dates = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
    frame = pd.DataFrame(
        {name: prices for name in ("open", "high", "low", "close")}, index=dates,
    )
    frame["volume"] = 1e6
    cerebro.adddata(bt.feeds.PandasData(dataname=frame), name="000001.SZ")
    cerebro.addstrategy(CappedOrders, orders=orders)
    return cerebro.run()[0], broker


def test_default_six_percent_interest_is_calendar_simple_interest():
    strategy, broker = run_capped({"2026-01-02": [(150, 2.)]})
    assert DEFAULT_ANNUAL_INTEREST_RATE == .06
    assert broker.p.annual_interest_rate == .06
    assert len(strategy.completed) == 1
    assert broker.financing_principal == pytest.approx(500)
    assert broker.interest_total == pytest.approx(500 * .06 * 4 / 365)
    assert broker.getvalue() == pytest.approx(1000 - broker.interest_total)


@pytest.mark.parametrize("size,cap,accepted", [
    (100, 1., True), (101, 1., False),
    (152, 1.52, True), (153, 1.52, False),
    (200, 2., True), (201, 9., False),
])
def test_ep_exposure_limit_and_global_credit_limit(size, cap, accepted):
    strategy, _ = run_capped({"2026-01-02": [(size, cap)]})
    assert bool(strategy.completed) is accepted
    assert bool(strategy.rejected) is not accepted


def test_fee_is_included_in_net_equity_ep_budget():
    strategy, broker = run_capped({"2026-01-02": [(152, 1.52)]}, fee=.001)
    assert not strategy.completed
    assert len(strategy.rejected) == 1
    assert broker.financing_principal == 0
    assert broker.interest_total == 0


def test_multiple_buys_recheck_real_filled_position_instead_of_reusing_credit():
    strategy, broker = run_capped({"2026-01-02": [(100, 1.52), (60, 1.52)]})
    assert len(strategy.completed) == 1
    assert len(strategy.rejected) == 1
    assert broker.financing_principal == 0
    assert strategy.position.size == 100


def test_ep_order_uses_signal_close_and_signal_day_equity():
    strategy, broker = run_capped({"2026-01-02": [(150, 1.52)]}, prices=(10., 5., 5.))
    assert len(strategy.completed) == 1
    order = strategy.completed[0]
    assert bt.num2date(order.executed.dt).date().isoformat() == "2026-01-02"
    assert order.executed.price == 10
    assert order.info.position_size_before == 0
    assert broker.financing_principal == pytest.approx(500)
    assert broker.getvalue() == pytest.approx(250 - broker.interest_total)


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), -.1])
def test_invalid_ep_cap_fails_without_silent_fallback(cap):
    with pytest.raises(ValueError, match="目标敞口"):
        run_capped({"2026-01-02": [(100, cap)]})
