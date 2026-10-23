"""真实Backtrader场景测试：E/P组合调仓、锁买、额度收缩及真实成交状态。"""
import sys
from pathlib import Path

import backtrader as bt
import pandas as pd
import pytest

BT_DIR = Path(__file__).resolve().parents[2]
if str(BT_DIR) not in sys.path:
    sys.path.append(str(BT_DIR))

from models.zxw_data_pipeline.zxw_view_results_full import FactorPandasData
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import align_schedule
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import FinancingBroker
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.profit_threshold_strategy import (
    FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy as Strategy,
)

A, B = "000001.SZ", "000002.SZ"


def fixture(ep, prices=None, codes=(A,)):
    days = pd.bdate_range("2026-01-02", periods=len(ep))
    prices = prices or {c: [10.] * len(ep) for c in codes}
    frame = pd.DataFrame([
        dict(time=day, htsc_code=code, open=float(px), high=float(px), low=float(px),
             close=float(px), volume=1e6, strong_buy_signal=0., strong_sell_signal=0.,
             block_halving_future_buy=0.)
        for code in codes for day, px in zip(days, prices[code])
    ])
    schedule = align_schedule(pd.DataFrame({"signal_date": days, "ep": ep}), days, days)
    return frame, schedule


def run_ep(frame, schedule, *, weights=None, rate=.06, fee=.0003, move_limit=.098):
    cerebro = bt.Cerebro(stdstats=False)
    broker = FinancingBroker(annual_interest_rate=rate)
    broker.setcash(1e6)
    broker.setcommission(commission=fee)
    broker.set_coc(True)
    cerebro.setbroker(broker)
    for code, group in frame.groupby("htsc_code"):
        cerebro.adddata(FactorPandasData(dataname=group.set_index("time")), name=code)
    cerebro.addstrategy(Strategy, ep_schedule=schedule.to_dict("records"),
                       initial_target_weight_by_code=weights if weights is not None else {A: .02},
                       daily_move_limit=move_limit)
    strategy = cerebro.run()[0]
    for row in broker.financing_log:
        assert row["net_equity"] == pytest.approx(
            row["positions_value"] + row["cash_value"] - row["financing_principal"] - row["interest_due"])
        assert row["interest_total"] == pytest.approx(row["interest_due"] + row["interest_paid_total"])
    for row in broker.execution_log:
        if row["side"] == "BUY":
            assert row["positions_value_after"] <= row["allocation_exposure_cap"] * row["net_equity_after"] + 1e-6
    return strategy, broker


def completed(strategy, side=None, code=None):
    return [o for o in strategy.order_log if o["status"] == "Completed"
            and (side is None or o["side"] == side) and (code is None or o["code"] == code)]


def test_default_strategy_requires_ep_instead_of_silent_old_rules():
    frame, schedule = fixture([.04] * 3)
    with pytest.raises(ValueError, match="必须提供"):
        run_ep(frame, schedule.iloc[:0])


def test_missing_daily_ep_fails_without_reusing_previous_target():
    frame, schedule = fixture([.04] * 3)
    with pytest.raises(ValueError, match="缺少当日E/P"):
        run_ep(frame, schedule.iloc[[0, 2]])


def test_same_close_targets_100_152_200_and_fee_aware_cap():
    frame, schedule = fixture([.04, .06, .08, .08])
    strategy, broker = run_ep(frame, schedule)
    executions = pd.DataFrame(broker.execution_log).groupby("date").tail(1)
    assert list(executions.date)[:3] == ["2026-01-02", "2026-01-05", "2026-01-06"]
    assert list(executions.gross_exposure_after)[:3] == pytest.approx([1., 1.52, 2.], abs=3e-5)
    assert all(o["signal"] != "FACTOR_CHECK_CASH_EMERGENCY_EQUAL" for o in strategy.order_log)
    assert broker.financing_principal > 900000
    assert broker.interest_total > 0


def test_additions_follow_market_value_proportions_and_exceed_two_percent():
    frame, schedule = fixture([.06] * 3, codes=(A, B))
    strategy, _ = run_ep(frame, schedule, weights={A: .02, B: .01}, rate=0)
    sizes = [strategy.getposition(d).size for d in strategy.datas]
    assert sizes[0] / sizes[1] == pytest.approx(2, abs=1e-4)
    assert sizes[0] * 10 > 1e6 * .02
    assert any(o["signal"] == "EP_TARGET_PROPORTIONAL_ADD" for o in completed(strategy, "BUY"))


def test_losing_positions_are_reduced_for_credit_shrink_and_ep_drop_without_lock():
    frame, schedule = fixture([.08, .08, .04, .04], prices={A: [10., 9.5, 9.5, 9.5]})
    strategy, broker = run_ep(frame, schedule)
    sells = completed(strategy, "SELL")
    assert len(sells) == 2
    assert sells[0]["signal"] == "EP_CREDIT_PROPORTIONAL_REDUCE"
    # 第二天利息也可能同时触发授信收缩，目标下降不能只按订单标签判断。
    assert sells[1]["date"] == "2026-01-06"
    assert strategy.ep_allocation_log[2]["target_exposure"] == 1
    assert "target_changed" in strategy.ep_allocation_log[2]["trigger_reasons"]
    assert not strategy._buy_locked_after_partial_sell
    assert strategy._sold_from_base_size_by_code.get(A, 0) == 0
    assert broker.financing_principal == pytest.approx(0, abs=1e-6)
    assert broker.financing_log[-1]["gross_exposure"] <= 1 + 1e-6


def test_proportional_reduction_preserves_relative_holdings():
    frame, schedule = fixture([.08, .04, .04], codes=(A, B))
    strategy, _ = run_ep(frame, schedule, weights={A: .02, B: .01}, rate=0)
    sizes = [strategy.getposition(d).size for d in strategy.datas]
    assert sizes[0] / sizes[1] == pytest.approx(2, abs=1e-4)
    assert len(completed(strategy, "SELL")) == 2


def test_signal_lock_excludes_ep_topups_and_other_unlocked_stock_receives_them():
    frame, schedule = fixture([.06, .08, .08, .08], prices={A: [10., 13., 13., 13.], B: [10.] * 4}, codes=(A, B))
    frame.loc[frame.htsc_code.eq(A) & frame.time.eq(pd.Timestamp("2026-01-05")), "strong_sell_signal"] = 1
    strategy, _ = run_ep(frame, schedule, weights={A: .02, B: .02}, rate=0, move_limit=10)
    assert A in strategy._buy_locked_after_partial_sell
    assert not [o for o in completed(strategy, "BUY", A) if o["date"] >= "2026-01-05"]
    assert [o for o in completed(strategy, "BUY", B) if o["date"] == "2026-01-05"]


def test_signal_sale_and_portfolio_sale_same_day_scale_tiers_only_after_fill():
    frame, schedule = fixture([.08, .04, .04, .04], prices={A: [10., 13., 13., 13.]})
    frame.loc[frame.time.eq(pd.Timestamp("2026-01-05")), "strong_sell_signal"] = 1
    strategy, broker = run_ep(frame, schedule, rate=0, move_limit=10)
    sells = completed(strategy, "SELL")
    assert len(sells) == 2
    base = strategy._position_base_size_by_code[A]
    sold = strategy._sold_from_base_size_by_code[A]
    first_sell = sells[0]["executed_size"]
    initial_size = sum(o["executed_size"] for o in completed(strategy, "BUY") if o["date"] == "2026-01-02")
    assert sold / base == pytest.approx(abs(first_sell) / initial_size)
    assert strategy.position.size == pytest.approx(base - sold)
    assert A in strategy._buy_locked_after_partial_sell
    execution_sells = [o for o in broker.execution_log if o["side"] == "SELL"]
    assert execution_sells[1]["position_size_before"] == initial_size + first_sell


def test_rejected_portfolio_reduction_does_not_scale_or_lock_and_retries(monkeypatch):
    execute = FinancingBroker._execute
    def reject(self, order, *args, **kwargs):
        if order.info.get("ep_portfolio_reduction", False):
            self._reject_for_cash(order)
            return
        return execute(self, order, *args, **kwargs)
    monkeypatch.setattr(FinancingBroker, "_execute", reject)
    frame, schedule = fixture([.08, .04, .04, .04])
    strategy, _ = run_ep(frame, schedule, rate=0)
    assert not completed(strategy, "SELL")
    assert not strategy._buy_locked_after_partial_sell
    assert strategy._position_base_size_by_code[A] == strategy.position.size
    assert "retry_unfilled" in strategy.ep_allocation_log[-1]["trigger_reasons"]


@pytest.mark.parametrize("block", ["zero_volume", "price_limit", "stale_quote"])
def test_blocked_reduction_retries_without_counting_unfilled_sale(block):
    codes = (A, B) if block == "stale_quote" else (A,)
    prices = {c: [10., 8., 8., 8.] if block == "price_limit" else [10.] * 4 for c in codes}
    frame, schedule = fixture([.08, .04, .04, .04], prices=prices, codes=codes)
    mask = frame.htsc_code.eq(A) & frame.time.eq(pd.Timestamp("2026-01-05"))
    if block == "zero_volume":
        frame.loc[mask, "volume"] = 0
    if block == "stale_quote":
        frame = frame[~mask]
    strategy, broker = run_ep(frame, schedule, rate=0, weights={c: .02 for c in codes})
    assert A in strategy.ep_allocation_log[1]["blocked_codes"]
    assert not [o for o in completed(strategy, "SELL", A) if o["date"] == "2026-01-05"]
    assert [o for o in completed(strategy, "SELL", A) if o["date"] == "2026-01-06"]
    assert broker.financing_log[-1]["gross_exposure"] <= 1 + 1e-6


def test_no_holdings_or_buy_signals_stays_in_cash_without_fictitious_borrowing():
    frame, schedule = fixture([.08] * 3)
    strategy, broker = run_ep(frame, schedule, weights={})
    assert not strategy.order_log
    assert broker.getcash() == 1e6
    assert broker.financing_principal == 0
    assert broker.interest_total == 0


def test_terminal_buy_is_pending_not_fake_filled_or_borrowed():
    frame, schedule = fixture([.04, .04, .08])
    strategy, broker = run_ep(frame, schedule)
    assert broker.get_orders_open()
    assert broker.financing_principal == pytest.approx(0)
    assert not [o for o in completed(strategy) if o["date"] == "2026-01-06"]


def test_negative_equity_liquidates_tradable_holdings_without_faking_solvency():
    frame, schedule = fixture([.08, .08, .08], prices={A: [10., 4., 4.]})
    strategy, broker = run_ep(frame, schedule, rate=0, move_limit=10)
    assert strategy.position.size == 0
    assert broker.getvalue() < 0
    assert broker.financing_principal > 0
