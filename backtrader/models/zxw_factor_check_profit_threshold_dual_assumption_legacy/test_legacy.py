"""旧版真实成交回归：卖出因子、止盈优先级、锁买及独立注册。"""
import sys
from pathlib import Path

import pandas as pd

sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.zxw_data_pipeline import zxw_view_results_full as pipeline
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.profit_threshold_strategy import (
    FactorCheckProfitThresholdDualAssumptionZxwStrategy as Strategy,
)
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.runner import _resolve_legacy_factor_names


def simulate(prices, sell_days=(), buy_days=()):
    frame = pd.DataFrame([
        dict(time=day, htsc_code="000001.SZ", open=px, high=px, low=px, close=px,
             volume=1e6, strong_buy_signal=float(i in buy_days),
             strong_sell_signal=float(i in sell_days), block_halving_future_buy=0.)
        for i, (day, px) in enumerate(zip(pd.bdate_range("2020-01-02", periods=len(prices)), prices))
    ])
    cerebro = pipeline.create_cerebro(["000001.SZ"], frame, verbose=False)
    cerebro.addstrategy(Strategy, initial_target_weight_by_code={"000001.SZ": .02},
                        daily_move_limit=10., cash_ratio_gate=1.)
    strategy = cerebro.run()[0]
    return strategy, [r for r in strategy.order_log if r["status"] == "Completed"]


def test_sell_signal_closes_even_at_loss():
    strategy, orders = simulate([10., 9., 9., 9.], sell_days=(1,))
    sells = [r for r in orders if r["side"] == "SELL"]
    assert len(sells) == 1
    assert sells[0]["signal"] == "FACTOR_CHECK_SELL_SIGNAL_FULL_CLOSE"
    assert strategy.getposition(strategy.datas[0]).size == 0


def test_half_profit_has_priority_and_locks_buy():
    strategy, orders = simulate([10., 16., 16., 16.], sell_days=(1,), buy_days=(2,))
    sells = [r for r in orders if r["side"] == "SELL"]
    assert len(sells) == 1
    assert sells[0]["signal"] == "PROFIT_GT_150_SELL_HALF_LOCK_BUY"
    assert len([r for r in orders if r["side"] == "BUY"]) == 1
    assert strategy.getposition(strategy.datas[0]).size == 10000


def test_double_price_closes_without_sell_signal():
    strategy, orders = simulate([10., 21., 21.])
    assert any(r["signal"] == "PROFIT_GT_200_FULL_CLOSE_UNLOCK_BUY" for r in orders)
    assert strategy.getposition(strategy.datas[0]).size == 0


def test_registry_and_aliases_are_independent():
    from model_registry import REGISTRY, list_models_public
    old = REGISTRY["zxw_factor_check_profit_threshold_dual_assumption_legacy"]
    current = REGISTRY["zxw_factor_check_profit_threshold_dual_assumption"]
    assert old.run is not current.run
    assert old.web_runnable and old.uses_frontend_buy_sell_rules
    assert "旧版20260617" in old.title
    assert old.id in [r["id"] for r in list_models_public()]
    rules = [{"factor": "卖出因子（1.5-120）", "threshold": 1}]
    assert _resolve_legacy_factor_names(rules)[0]["factor"] == "sell_factor_1_5_120"
    assert rules[0]["factor"] == "卖出因子（1.5-120）"
