from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import backtrader as bt
import pandas as pd
import pytest

BT_DIR = Path(__file__).resolve().parents[2]
if str(BT_DIR) not in sys.path:
    sys.path.append(str(BT_DIR))

from models.zxw_data_pipeline.zxw_view_results_full import FactorPandasData, BuyAndHoldBenchmarkStrategy
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import FinancingBroker
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.profit_threshold_strategy import (
    FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy as FinancingStrategy,
)


def make_frame(prices=(10.0, 10.0, 10.0), codes=("000001.SZ",)):
    days = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07"][:len(prices)])
    return pd.DataFrame([
        dict(time=day, htsc_code=code, open=float(px), high=float(px), low=float(px), close=float(px), volume=1e6,
             strong_buy_signal=0.0, strong_sell_signal=0.0, block_halving_future_buy=0.0)
        for code in codes for day, px in zip(days, prices)
    ])


class ScriptedOrders(bt.Strategy):
    params = (("orders", None),)

    def __init__(self):
        self.completed = []
        self.rejected = []

    def next(self):
        for side, size, finance in (self.p.orders or {}).get(self.datetime.date(0).isoformat(), []):
            if side == "buy":
                self.buy(size=size, finance_allowed=finance)
            else:
                self.sell(size=size)

    def notify_order(self, order):
        if order.status == order.Completed:
            self.completed.append(order)
        elif order.status in (order.Margin, order.Rejected):
            self.rejected.append(order)


def run_frame(frame, strategy=ScriptedOrders, *, initial=1000.0, rate=0.055, fee=0.0, **kwargs):
    cerebro = bt.Cerebro(stdstats=False)
    broker = FinancingBroker(annual_interest_rate=rate)
    broker.setcash(initial)
    broker.set_coc(True)
    broker.setcommission(commission=fee)
    cerebro.setbroker(broker)
    for code, group in frame.groupby("htsc_code", sort=True):
        cerebro.adddata(FactorPandasData(dataname=group.set_index("time")), name=code)
    if strategy is FinancingStrategy:
        kwargs.setdefault("ep_enabled", False)  # 原个股规则/账户的隔离回归；E/P另有完整测试。
    cerebro.addstrategy(strategy, **kwargs)
    result = cerebro.run()[0]
    for row in broker.financing_log:
        expected = row["cash_value"] + row["positions_value"] - row["financing_principal"] - row["interest_due"]
        assert row["net_equity"] == pytest.approx(expected, abs=1e-6)
        assert row["financing_principal"] == pytest.approx(row["borrowed_total"] - row["principal_repaid_total"], abs=1e-6)
        assert row["interest_total"] == pytest.approx(row["interest_paid_total"] + row["interest_due"], abs=1e-6)
    return result, broker


def test_no_borrowing_has_no_interest_and_unused_credit_is_not_cash():
    _, broker = run_frame(make_frame(), orders={"2026-01-02": [("buy", 40, True)]})
    assert broker.getcash() == pytest.approx(600)
    assert broker.getvalue() == pytest.approx(1000)
    assert broker.financing_principal == pytest.approx(0)
    assert broker.interest_total == pytest.approx(0)


def test_real_principal_calendar_interest_is_simple_including_weekend():
    _, broker = run_frame(make_frame(), orders={"2026-01-02": [("buy", 150, True)]})
    expected = 500 * .055 * 4 / 365
    assert broker.financing_principal == pytest.approx(500)
    assert broker.interest_total == pytest.approx(expected)
    assert broker.getvalue() == pytest.approx(1000 - expected)
    assert broker.getcash() == 0


def test_sales_pay_interest_then_principal_and_stop_interest():
    _, broker = run_frame(make_frame(), orders={
        "2026-01-02": [("buy", 150, True)], "2026-01-05": [("sell", 60, False)],
    })
    expected = 500 * .055 * 3 / 365
    assert broker.interest_total == pytest.approx(expected)
    assert broker.interest_paid_total == pytest.approx(expected)
    assert broker.financing_principal == pytest.approx(0)
    assert broker.interest_due == pytest.approx(0)
    assert broker.getcash() == pytest.approx(100 - expected)
    assert broker.getvalue() == pytest.approx(1000 - expected)


@pytest.mark.parametrize("shares,accepted", [(199, True), (200, False)])
def test_leverage_limit_includes_commission(shares, accepted):
    strat, broker = run_frame(make_frame(), fee=.001, rate=0,
                             orders={"2026-01-02": [("buy", shares, True)]})
    assert bool(strat.completed) is accepted
    assert bool(strat.rejected) is not accepted
    assert broker.financing_log[-1]["positions_value"] <= 2 * broker.getvalue() + 1e-6


def test_passive_over_leverage_blocks_buys_without_forced_sale():
    strat, broker = run_frame(make_frame((10, 9, 9)), rate=0, orders={
        "2026-01-02": [("buy", 190, True)], "2026-01-05": [("buy", 1, True)],
    })
    assert len(strat.completed) == 1
    assert len(strat.rejected) == 1
    assert strat.position.size == 190
    assert broker.financing_log[-1]["gross_exposure"] > 2


def test_coc_credit_check_cannot_use_the_next_days_price():
    strat, broker = run_frame(make_frame((10, 10, 5)), rate=0, orders={
        "2026-01-02": [("buy", 150, True)], "2026-01-05": [("buy", 40, True)],
    })
    assert len(strat.completed) == 2
    assert strat.position.size == 190
    assert broker.getvalue() == pytest.approx(50)


def test_cash_only_order_and_unfilled_terminal_order_never_borrow():
    strat, broker = run_frame(make_frame(), orders={
        "2026-01-02": [("buy", 150, False)], "2026-01-06": [("buy", 150, True)],
    })
    assert not strat.completed
    assert broker.financing_principal == pytest.approx(0)
    assert broker.interest_total == pytest.approx(0)


def test_cash_reinvestment_does_not_spend_unused_credit():
    frame = make_frame()
    strat, broker = run_frame(frame, FinancingStrategy, initial=1e6,
                             initial_target_weight_by_code={"000001.SZ": .02})
    assert broker.financing_principal == pytest.approx(0)
    assert strat.position.size * 10 <= 1e6
    assert broker.getvalue() == pytest.approx(1e6)


def test_losing_stock_can_be_topped_up_to_two_percent_of_own_equity():
    codes = [f"{i:06d}.SZ" for i in range(1, 51)]
    frame = make_frame((10, 10, 10, 10), codes)
    mask = frame.htsc_code.eq(codes[0]) & frame.time.gt(pd.Timestamp("2026-01-02"))
    frame.loc[mask, ["open", "high", "low", "close"]] = 9.2
    frame.loc[mask & frame.time.eq(pd.Timestamp("2026-01-05")), "strong_buy_signal"] = 1
    strat, broker = run_frame(frame, FinancingStrategy, initial=1e6,
                             initial_target_weight_by_code={c: .02 for c in codes})
    buys = [o for o in strat.order_log if o["code"] == codes[0] and o["side"] == "BUY" and o["status"] == "Completed"]
    assert len(buys) == 2
    assert buys[-1]["executed_size"] == 170
    assert broker.financing_principal == pytest.approx(1564)
    pos = strat.getposition(strat.datas[0])
    assert pos.price > 9.2
    assert pos.size * 9.2 <= .02 * broker.getvalue() + 1


@pytest.mark.parametrize("multiple,sold", [(1.2, 0), (1.5, 10), (1.5001, 30), (2.0, 30), (2.0001, 80)])
def test_original_profit_tiers_and_buy_lock_are_preserved(multiple, sold):
    frame = make_frame((10, 10 * multiple, 10 * multiple))
    frame.loc[frame.time.eq(pd.Timestamp("2026-01-05")), "strong_sell_signal"] = 1
    frame.loc[frame.time.eq(pd.Timestamp("2026-01-06")), "strong_buy_signal"] = 1
    strat, _ = run_frame(frame, FinancingStrategy, initial=50000, rate=0,
                        initial_target_weight_by_code={"000001.SZ": .02},
                        cash_ratio_gate=2.0, daily_move_limit=10)
    assert strat.position.size == 100 - sold
    assert ("000001.SZ" in strat._buy_locked_after_partial_sell) is bool(sold)


@pytest.mark.parametrize("with_financing", [False, True])
def test_runner_publishes_net_equity_curves_and_financing_ledger(tmp_path, monkeypatch, with_financing):
    import settings
    from models.zxw_factor_check_sell_signal_profit20_step_position_financing import runner
    from model_registry import list_models_public, run_registered_model

    codes = [f"{i:06d}.SZ" for i in range(1, 51)] if with_financing else ["000001.SZ"]
    frame = make_frame((10, 10, 10, 10), codes)
    frame.loc[frame.time.eq(pd.Timestamp("2026-01-02")), "strong_buy_signal"] = 1
    if with_financing:
        mask = frame.htsc_code.eq(codes[0]) & frame.time.gt(pd.Timestamp("2026-01-02"))
        frame.loc[mask, ["open", "high", "low", "close"]] = 9.2
        frame.loc[mask, "strong_buy_signal"] = 1
    monkeypatch.setattr(settings, "SAVE_DIR", tmp_path / "records")
    monkeypatch.setattr(settings, "TOTAL_RECORD_DIR", tmp_path / "summaries")
    monkeypatch.setattr(settings, "STOCK_BASE_PATH", tmp_path / "curves")
    monkeypatch.setattr(runner, "_load_zxw", lambda: SimpleNamespace(
        build_zxw_rule_bt_dataframe_for_range=lambda *a, **k: (frame.copy(), codes),
        BuyAndHoldBenchmarkStrategy=BuyAndHoldBenchmarkStrategy,
    ))
    monkeypatch.setattr(runner, "merge_strong_buy_signal", lambda frame, *args: frame)
    monkeypatch.setattr(runner, "merge_strong_sell_signal", lambda frame, *args: frame)
    from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import align_schedule
    days = sorted(frame.time.unique())
    schedule = align_schedule(pd.DataFrame({"signal_date": days, "ep": .08 if with_financing else .04}), days, days)
    monkeypatch.setattr(runner, "load_ep_schedule", lambda *args: (schedule, {}))
    mid = "zxw_factor_check_sell_signal_profit20_step_position_financing"
    entry = next(row for row in list_models_public() if row["id"] == mid)
    assert entry["title"] == "ZXW组合规则(20%盈利门槛+卖出信号阶梯减仓+可融)"
    assert "年利率<strong>6%</strong>" in entry["description_html"]
    result = run_registered_model(model_id=mid, codes=codes, start_date="2026-01-02",
        end_date="2026-01-08", run_name="融资隔离测试", frontend_buy_rules=[{"factor": "buy", "value": 1}],
        frontend_sell_rules=[{"factor": "sell", "value": 1}], frontend_buy_operator="and",
        frontend_sell_operator="or", progress=None)
    ledger = pd.read_parquet(result["saved_paths"]["financing_log"])
    summary = json.loads(Path(result["saved_paths"]["summary"]).read_text(encoding="utf-8"))
    assert result["config"]["financing"]["annual_interest_rate"] == .06
    assert "×6%×" in summary["融资计息说明"]
    assert result["config"]["financing"]["cash_reinvestment_includes_unused_credit"] is True
    assert result["config"]["financing"]["over_limit_action"] == "proportional_reduce_to_ep_target"
    assert result["config"]["ep_allocation"]["portfolio_reduction_creates_buy_lock"] is False
    assert result["config"]["ep_allocation"]["portfolio_reduction_overrides_profit20_and_sell_signal"] is True
    assert {"ep_schedule", "ep_allocation_log", "execution_ledger"}.issubset(result["saved_paths"])
    assert summary["期末自有净资产（扣手续费及融资利息）"] == pytest.approx(ledger.net_equity.iloc[-1])
    assert result["curve_info"]["partition_paths"]
    curve = pd.concat([pd.read_parquet(p) for p in result["curve_info"]["partition_paths"]])
    curve = curve[curve.htsc_code.eq("000000.YKRS")].sort_values("time")
    assert curve.close.iloc[-1] == pytest.approx(ledger.net_equity.iloc[-1] / settings.INITIAL_CASH)
    assert bool(ledger.financing_principal.max() > 0) is with_financing
    assert bool(summary["累计融资利息"] > 0) is with_financing
    for path in result["saved_paths"].values():
        assert Path(path).is_relative_to(tmp_path)


def test_later_starting_symbol_is_not_valued_before_first_bar():
    frame = make_frame(codes=("000001.SZ", "000002.SZ"))
    frame = frame[~(frame.htsc_code.eq("000002.SZ") & frame.time.eq(pd.Timestamp("2026-01-02")))]
    frame.loc[frame.htsc_code.eq("000001.SZ"), "strong_buy_signal"] = 1
    strat, broker = run_frame(frame, FinancingStrategy, initial=50000, cash_ratio_gate=2.0)
    assert strat.getposition(strat.datas[0]).size > 0
    assert broker.interest_total == pytest.approx(0)


def test_stale_sell_signal_is_not_repeated_during_missing_bar():
    frame = make_frame((10, 13, 13, 13), codes=("000001.SZ", "000002.SZ"))
    frame.loc[frame.htsc_code.eq("000001.SZ") & frame.time.eq(pd.Timestamp("2026-01-05")), "strong_sell_signal"] = 1
    frame = frame[~(frame.htsc_code.eq("000001.SZ") & frame.time.eq(pd.Timestamp("2026-01-06")))]
    strat, broker = run_frame(frame, FinancingStrategy, initial=50000, rate=0, cash_ratio_gate=2.0,
        daily_move_limit=10, initial_target_weight_by_code={"000001.SZ": .02})
    sells = [o for o in strat.order_log if o["side"] == "SELL" and o["status"] == "Completed"]
    assert len(sells) == 1
    assert strat.getposition(strat.datas[0]).size == 90


def test_rejected_step_sell_does_not_consume_quota_or_lock_buying(monkeypatch):
    original_execute = FinancingBroker._execute
    def reject_sell(self, order, *args, **kwargs):
        if order.issell():
            self._reject_for_cash(order)
            return
        return original_execute(self, order, *args, **kwargs)
    monkeypatch.setattr(FinancingBroker, "_execute", reject_sell)
    frame = make_frame((10, 13, 13))
    frame.loc[frame.time.eq(pd.Timestamp("2026-01-05")), "strong_sell_signal"] = 1
    strat, _ = run_frame(frame, FinancingStrategy, initial=50000, rate=0, cash_ratio_gate=2.0,
        daily_move_limit=10, initial_target_weight_by_code={"000001.SZ": .02})
    assert strat.position.size == 100
    assert strat._sold_from_base_size_by_code.get("000001.SZ", 0) == 0
    assert not strat._buy_locked_after_partial_sell
    assert not strat._pending_step_sell


def test_multiple_buy_orders_cannot_each_spend_the_same_credit():
    strat, broker = run_frame(make_frame(), rate=0, orders={
        "2026-01-02": [("buy", 150, True), ("buy", 60, True)],
    })
    assert len(strat.completed) == 1
    assert len(strat.rejected) == 1
    assert broker.financing_principal == pytest.approx(500)


def test_unlevered_benchmark_matches_original_broker():
    from models.zxw_data_pipeline.zxw_view_results_full import create_cerebro
    from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import create_financing_cerebro
    frame = make_frame((10, 11, 12), codes=("000001.SZ", "000002.SZ"))
    values = []
    for factory in (create_cerebro, create_financing_cerebro):
        cerebro = factory(list(frame.htsc_code.unique()), frame, verbose=False)
        cerebro.addstrategy(BuyAndHoldBenchmarkStrategy)
        cerebro.run()
        values.append(cerebro.broker.getvalue())
    assert values[0] == pytest.approx(values[1], abs=1e-6)


def test_negative_equity_never_forces_sales_or_fakes_zero_return():
    strat, broker = run_frame(make_frame((10, 4, 4)), rate=0, orders={
        "2026-01-02": [("buy", 190, True)], "2026-01-05": [("buy", 1, True)],
    })
    assert broker.getvalue() == pytest.approx(-140)
    assert strat.position.size == 190
    assert len(strat.rejected) == 1
