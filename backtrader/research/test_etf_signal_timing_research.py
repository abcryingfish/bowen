"""独立确定性案例：执行时间、费用、容量、因果阈值，不调用生产写入。"""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

spec = importlib.util.spec_from_file_location('etf_research', Path(__file__).with_name('etf_signal_timing_research.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_signal_executes_next_day_and_sell_conflict_has_priority():
    buy = np.zeros((6, 1), bool)
    sell = buy.copy()
    buy[0, 0] = True
    buy[2, 0] = sell[2, 0] = True
    price = np.full((6, 1), 10.)
    volume = np.full((6, 1), 1e7)
    result = module.simulate(buy, sell, price, price, volume, 0, 6, 0., 0., .01, 1000., 100)
    np.testing.assert_array_equal(result[2][:, 0], [0, 100, 100, 0, 0, 0])
    np.testing.assert_allclose(result[0], 1.)


def test_partial_orders_persist_and_cash_stays_nonnegative():
    buy = np.zeros((8, 1), bool)
    sell = buy.copy()
    buy[0, 0], sell[3, 0] = True, True
    price = np.full((8, 1), 10.)
    volume = np.full((8, 1), 10000.)
    result = module.simulate(buy, sell, price, price, volume, 0, 8, 0., 0., .01, 5000., 100)
    np.testing.assert_array_equal(result[2][:, 0], [0, 100, 200, 300, 200, 100, 0, 0])
    assert result[3].min() >= 0 and result[9].sum() > 0
    assert result[7].sum() == 1


def test_round_trip_cost_matches_cash_arithmetic():
    buy = np.zeros((4, 1), bool)
    sell = buy.copy()
    buy[0, 0], sell[1, 0] = True, True
    price = np.full((4, 1), 10.)
    result = module.simulate(buy, sell, price, price, np.full((4, 1), 1e9), 0, 4, .0003, .0005, .01, 1000000., 100)
    q = np.floor(1000000 / (10 * 1.0005 * 1.0003) / 100) * 100
    expected = 1000000 - q * 10 * 1.0005 * 1.0003 + q * 10 * .9995 * .9997
    np.testing.assert_allclose(result[0][-1, 0], expected / 1000000, rtol=1e-12)


def test_missing_quote_delays_fill_and_no_future_thresholds():
    buy = np.zeros((4, 1), bool)
    buy[0, 0] = True
    close = np.full((4, 1), 10.)
    vwap = close.copy()
    vwap[1, 0] = np.nan
    result = module.simulate(buy, np.zeros_like(buy), close, vwap, np.full((4, 1), 1e8), 0, 4, 0., 0., .01, 1000., 100)
    np.testing.assert_array_equal(result[2][:, 0], [0, 0, 100, 100])
    dates = pd.bdate_range('2021-01-01', periods=700)
    rng = np.random.default_rng(47)
    values = rng.normal(size=(700, 2))
    changed = values.copy()
    changed[500:] = 1e6
    original = module.trigger_variants(values, dates)
    modified = module.trigger_variants(changed, dates)
    for a, b in zip(original, modified):
        np.testing.assert_array_equal(a[2][:500], b[2][:500])
    np.testing.assert_array_equal(module.regimes(values + 20)[:500], module.regimes(changed + 20)[:500])


def test_future_signals_and_prices_do_not_change_past_accounts():
    rng = np.random.default_rng(530)
    close = np.exp(rng.normal(0, .02, size=(150, 3)).cumsum(axis=0)) * 10
    buy, sell = rng.random((150, 3)) < .1, rng.random((150, 3)) < .07
    volume = np.full((150, 3), 1e8)
    original = module.simulate(buy, sell, close, close, volume, 0, 150)
    changed_close, changed_buy, changed_sell = close.copy(), buy.copy(), sell.copy()
    changed_close[80:] *= 100
    changed_buy[80:] = True
    changed_sell[80:] = False
    altered = module.simulate(changed_buy, changed_sell, changed_close, changed_close, volume, 0, 150)
    for i in range(4):
        np.testing.assert_array_equal(original[i][:80], altered[i][:80])


def test_independent_ledger_replay_and_final_mark_without_forced_sale():
    buy = np.zeros((5, 1), bool)
    sell = buy.copy()
    buy[0] = True
    close = np.array([10., 10., 11., 9., 12.])[:, None]
    vwap = np.array([10., 9.9, 10.8, 9.1, 11.9])[:, None]
    volume = np.full((5, 1), 1e8)
    result = module.simulate(buy, sell, close, vwap, volume, 0, 5)
    assert result[2][-1, 0] > 0 and result[7][0] == 0
    module.replay_check(result, {'close':close, 'vwap':vwap, 'volume':volume}, np.ones(5, bool))
    assert result[0][-1, 0] > 1


def test_regime_entry_filter_does_not_implicitly_force_exit():
    meta = pd.DataFrame({'trigger_id':['buy','sell'], 'array_index':[0,1]}).set_index('trigger_id')
    triggers = np.zeros((2, 6, 1), bool)
    triggers[0, 0] = True
    scopes = {'all':np.ones((6, 1), bool), 'sse_up':np.array([1,1,0,0,0,0], bool)[:,None]}
    rule = {'buy':['buy'],'sell':['sell'],'buy_scope':'sse_up'}
    buy, sell = module.rule_signals(rule, triggers, meta, scopes)
    price, volume = np.full((6, 1), 10.), np.full((6, 1), 1e8)
    plain = module.simulate(buy, sell, price, price, volume, 0, 6)
    assert np.all(plain[2][1:] > 0)
    buy, sell = module.rule_signals(rule | {'exit_when_blocked':True}, triggers, meta, scopes)
    forced = module.simulate(buy, sell, price, price, volume, 0, 6)
    assert forced[2][2, 0] > 0 and forced[2][3, 0] == 0
