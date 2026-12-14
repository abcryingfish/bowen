"""R01：三态条件、保留未知的读端、逐动作依赖及真实模拟成交。"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from models.configurable_signal_rules import data as rules_data
from models.zxw_factor_check_common import signal_data
from models.zxw_factor_check_common.init_alloc import compute_backscan_initial_weights
from models.zxw_data_pipeline import zxw_view_results_full as pipeline
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.profit_threshold_strategy import (
    FactorCheckProfitThresholdDualAssumptionZxwStrategy as LegacyStrategy,
)
from models.zxw_factor_check_base_threshold import fundamental_filter
from models.zxw_legacy_mac_kdj_bottom import zxw_view_results_legacy as snapshot
from models.configurable_signal_rules.strategy import ConfigurableSignalStrategy
import settings


@pytest.mark.parametrize('operator', ['or', 'and'])
@pytest.mark.parametrize('left,right', list(itertools.product([True, False, None], repeat=2)))
def test_truth_table(operator, left, right):
    rules = rules_data.normalize_rules([{'factor': 'A', 'threshold': 1}, {'factor': 'B', 'threshold': 1}], 'buy')
    frame = pd.DataFrame({rules[0].column: [left], rules[1].column: [right]}, index=[19])
    result = rules_data._combine_rule_columns(frame, rules, operator)
    if operator == 'or':
        expected = True if left is True or right is True else (None if left is None or right is None else False)
    else:
        expected = False if left is False or right is False else (None if left is None or right is None else True)
    assert result.index.tolist() == [19]
    if expected is None:
        assert pd.isna(result.iloc[0])
    else:
        assert bool(result.iloc[0]) is expected


@pytest.mark.parametrize('operator', ['gt', 'gte', 'lt', 'lte', 'eq', 'ne', 'between'])
@pytest.mark.parametrize('unknown', [None, pd.NA, np.nan, np.inf, -np.inf, 'bad'])
def test_unknown_never_becomes_a_value_comparison(operator, unknown):
    spec = {'factor': 'A', 'mode': 'value', 'operator': operator, 'value': 0, 'min': 0, 'max': 1}
    rule = rules_data.normalize_rules([spec], 'buy')[0]
    frame = pd.DataFrame({rule.column: [unknown]})
    assert pd.isna(rules_data._combine_rule_columns(frame, [rule], 'and').iloc[0])


def test_real_zero_can_satisfy_condition_and_empty_rules_disable_action():
    rule = rules_data.normalize_rules([{'factor': 'A', 'mode': 'value', 'operator': 'eq', 'value': 0}], 'buy')[0]
    frame = pd.DataFrame({rule.column: [0, None]})
    result = rules_data._combine_rule_columns(frame, [rule], 'or')
    assert bool(result.iloc[0]) is True and pd.isna(result.iloc[1])
    assert rules_data._combine_rule_columns(frame, [], 'and').tolist() == [False, False]


@pytest.mark.parametrize('operator,expected', [('or', True), ('and', False)])
def test_three_conditions_and_reordering(operator, expected):
    rules = rules_data.normalize_rules([{'factor': n, 'threshold': 1} for n in ['A', 'B', 'C']], 'buy')
    frame = pd.DataFrame({r.column: [v] for r, v in zip(rules, [None, 1, 0])})
    for order in itertools.permutations(rules):
        assert bool(rules_data._combine_rule_columns(frame, list(order), operator).iloc[0]) is expected


def prices(codes=('000001.SZ',), periods=4):
    return pd.DataFrame([
        dict(time=day, htsc_code=code, open=10., high=10., low=10., close=10., volume=1e6)
        for code in codes for day in pd.bdate_range('2026-05-06', periods=periods)
    ])


@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_common_merge_preserves_raw_unknown_and_other_stocks(monkeypatch, side):
    rules = rules_data.normalize_rules([{'factor': 'A', 'threshold': 1}, {'factor': 'B', 'threshold': 1}], side)
    frame = prices(('000001.SZ', '000002.SZ', '000003.SZ'), 1)
    factors = frame[['time', 'htsc_code']].copy()
    factors[rules[0].column] = [None, 0, 1]
    factors[rules[1].column] = [0, 0, None]
    monkeypatch.setattr(signal_data, '_load_factor_frame', lambda *a: factors)
    merge = signal_data.merge_strong_buy_signal if side == 'buy' else signal_data.merge_strong_sell_signal
    result = merge(frame, rules, 'or')
    np.testing.assert_equal(result[f'strong_{side}_signal'].to_numpy(), [np.nan, 0., 1.])
    assert pd.isna(result.loc[0, rules[0].column]) and pd.isna(result.loc[2, rules[1].column])
    assert result.loc[1, rules[0].column] == 0


def test_no_sell_configuration_is_distinct_from_missing_data():
    frame = prices(periods=3)
    frame['total_buy_signal'] = [None, 0., 1.]
    frame['total_sell_signal'] = [None, 0., 1.]
    bought = signal_data.merge_strong_buy_signal(frame, [], 'and')
    result = signal_data.merge_strong_sell_signal(bought, [], 'or')
    np.testing.assert_equal(result.strong_buy_signal.to_numpy(), [np.nan, 0., 1.])
    np.testing.assert_equal(result.total_sell_signal.to_numpy(), [np.nan, 0., 1.])
    assert result.strong_sell_signal.tolist() == [0., 0., 0.]
    assert signal_data.merge_strong_buy_signal(prices(), [], 'and').strong_buy_signal.isna().all()


def test_configurable_reader_preserves_both_sides_and_aux(monkeypatch):
    frame = prices(periods=3)
    buy = rules_data.normalize_rules([{'factor': 'BUY', 'threshold': 1}], 'buy')
    sell = rules_data.normalize_rules([{'factor': 'SELL', 'threshold': 1}], 'sell')
    def load(rules, *args):
        result = frame[['time', 'htsc_code']].copy()
        for rule in rules:
            result[rule.column] = [None, 0, 1] if rule.factor != 'SELL' else [1, None, 0]
        return result
    monkeypatch.setattr(rules_data, '_load_price_frame', lambda *a: frame)
    monkeypatch.setattr(rules_data, '_load_factor_frame', load)
    result = rules_data.build_configurable_bt_dataframe(['000001.SZ'], '2026-05-06', '2026-05-15', buy, sell, 'and', 'or')
    np.testing.assert_equal(result.buy_signal.to_numpy(), [np.nan, 0, 1])
    np.testing.assert_equal(result.sell_signal.to_numpy(), [1, np.nan, 0])
    assert pd.isna(result.loc[0, 'mac_total'])


def test_nullable_factor_inputs_can_be_loaded_by_real_feed(monkeypatch):
    frame = prices(periods=3)
    buy = rules_data.normalize_rules([{'factor': 'BUY', 'threshold': 1}], 'buy')
    sell = rules_data.normalize_rules([{'factor': 'SELL', 'threshold': 1}], 'sell')
    def load(rules, *args):
        result = frame[['time', 'htsc_code']].copy()
        for rule in rules:
            result[rule.column] = pd.Series([pd.NA, 0, 1], dtype='Float64')
        return result
    monkeypatch.setattr(rules_data, '_load_price_frame', lambda *a: frame)
    monkeypatch.setattr(rules_data, '_load_factor_frame', load)
    result = rules_data.build_configurable_bt_dataframe(['000001.SZ'], '2026-05-06', '2026-05-15', buy, sell, 'and', 'or')
    cerebro = settings.create_cerebro(['000001.SZ'], result, verbose=False)
    cerebro.addstrategy(ConfigurableSignalStrategy)
    strategy = cerebro.run()[0]
    assert np.isnan(strategy.datas[0].mac_total.array[0])
    assert np.isnan(strategy.datas[0].buy_signal.array[0])


def test_same_factor_shared_by_aux_buy_and_sell_retains_both_rule_aliases(monkeypatch):
    frame = prices(periods=4)
    buy = rules_data.normalize_rules([{'factor': 'MAC总', 'operator': 'gt', 'value': 0}], 'buy')
    sell = rules_data.normalize_rules([{'factor': 'MAC总', 'operator': 'lt', 'value': 0}], 'sell')
    def load(rules, *args):
        assert len([r for r in rules if r.factor == 'MAC总']) == 1
        result = frame[['time', 'htsc_code']].copy()
        for rule in rules:
            result[rule.column] = [-1., 0., 1., np.nan]
        return result
    monkeypatch.setattr(rules_data, '_load_price_frame', lambda *a: frame)
    monkeypatch.setattr(rules_data, '_load_factor_frame', load)
    result = rules_data.build_configurable_bt_dataframe(['000001.SZ'], '2026-05-06', '2026-05-15', buy, sell, 'and', 'or')
    np.testing.assert_equal(result.buy_signal.to_numpy(), [0, 0, 1, np.nan])
    np.testing.assert_equal(result.sell_signal.to_numpy(), [1, 0, 0, np.nan])


@pytest.mark.parametrize('case', ['sell', 'buy', 'risk_state'])
def test_configurable_actions_and_risk_state_are_independent(case):
    frame = prices(periods=4)
    frame['buy_signal'] = frame['sell_signal'] = frame['mac_total'] = np.nan
    if case == 'sell':
        frame.loc[1:, ['open', 'high', 'low', 'close']] = 16.
        frame.loc[1, 'sell_signal'] = 1.
    elif case == 'buy':
        frame.loc[1, 'mac_total'] = 1.
    else:
        frame['time'] = pd.to_datetime(['2026-05-06', '2026-05-07', '2027-05-10', '2027-05-11'])
        frame.loc[2:, ['open', 'high', 'low', 'close']] = 4.
    class SeededStrategy(ConfigurableSignalStrategy):
        def nextstart(self):
            # 隔离首日等权满仓；验证生产next与真实撮合，不改生产初始化。
            self._initialized = True
            self._submit_buy_value(self.datas[0], self.broker.getvalue()*.02, 'TEST_INITIAL')
    cerebro = settings.create_cerebro(['000001.SZ'], frame, verbose=False)
    cerebro.addstrategy(SeededStrategy)
    strategy = cerebro.run()[0]
    completed = [r for r in strategy.order_log if r['status'] == 'Completed']
    if case == 'sell':
        assert any(r['signal'] == 'FULL_SELL_PROFIT_GT_50_AND_LOCKED_SELL_FACTORS' for r in completed)
    elif case == 'buy':
        assert any(r['signal'] == 'BUY_TOTAL_BUY_SIGNAL_ADJUSTED_TARGET_5_PERCENT' for r in completed)
    else:
        assert '000001.SZ' in strategy._blocked_after_one_year_drop
        assert not any(r['side'] == 'SELL' for r in completed)


def test_main_pipeline_does_not_fill_unknown_factor_columns(monkeypatch):
    frame = prices(periods=3)
    factors = frame[['time', 'htsc_code']].copy()
    factors['次买入信号'] = [None, 0, 1]
    monkeypatch.setattr(pipeline, 'load_signal_factor_wide', lambda **kw: factors)
    result = pipeline.build_bt_dataframe(price_df=frame, target_codes=['000001.SZ'], backtest_start='2026-05-06',
        backtest_end_exclusive='2026-05-15', enable_future_halving_mask=False)
    np.testing.assert_equal(result.total_buy_signal.to_numpy(), [np.nan, 0, 1])
    assert result.mac_total.isna().all()
    assert (result.block_halving_future_buy == 0).all()  # 明确关闭的可选规则。


def test_initial_backscan_unknown_sell_only_blocks_dependent_candidate():
    frame = prices(('000001.SZ', '000002.SZ', '000003.SZ'), 3)
    frame['strong_buy_signal'] = [1, 0, 0, 1, 0, 0, 0, 0, 1]
    frame['strong_sell_signal'] = [0, np.nan, 0, 0, 0, 0, np.nan, 0, 0]
    result = compute_backscan_initial_weights(frame, sorted(frame.htsc_code.unique()), '2026-05-12')
    assert set(result) == {'000002.SZ', '000003.SZ'}
    assert result['000002.SZ'] == .05


def simulate_legacy(buy, sell, px=None, initial=True, cash_gate=1.):
    frame = prices(periods=len(buy))
    if px is not None:
        for col in ['open', 'high', 'low', 'close']:
            frame[col] = px
    frame['strong_buy_signal'] = buy
    frame['strong_sell_signal'] = sell
    frame['block_halving_future_buy'] = 0.
    cerebro = pipeline.create_cerebro(['000001.SZ'], frame, verbose=False)
    cerebro.addstrategy(LegacyStrategy, initial_target_weight_by_code={'000001.SZ': .02} if initial else {},
                        daily_move_limit=10., cash_ratio_gate=cash_gate)
    strategy = cerebro.run()[0]
    orders = [r for r in strategy.order_log if r['status'] == 'Completed']
    return strategy, orders


def test_unknown_buy_does_not_block_valid_sell_real_execution():
    strategy, orders = simulate_legacy([np.nan]*4, [0, 1, 0, 0])
    assert any(r['signal'] == 'FACTOR_CHECK_SELL_SIGNAL_FULL_CLOSE' for r in orders)
    assert strategy.getposition(strategy.datas[0]).size == 0


def test_unknown_sell_does_not_block_independent_valid_buy_real_execution():
    strategy, orders = simulate_legacy([0, 1, 0, 0], [np.nan]*4, initial=False)
    assert any(r['signal'] == 'FACTOR_CHECK_STRONG_BUY_TARGET_WEIGHT' for r in orders)
    assert strategy.getposition(strategy.datas[0]).size > 0


def test_both_unknown_do_not_liquidate_or_generate_signal_orders():
    strategy, orders = simulate_legacy([np.nan]*4, [np.nan]*4)
    assert len(orders) == 1 and orders[0]['signal'] == 'INIT_BACKSCAN_TARGET_WEIGHT'
    assert strategy.getposition(strategy.datas[0]).size > 0


def test_independent_profit_control_still_executes_with_both_unknown():
    strategy, orders = simulate_legacy([np.nan]*4, [np.nan]*4, [10, 21, 21, 21])
    assert any(r['signal'] == 'PROFIT_GT_200_FULL_CLOSE_UNLOCK_BUY' for r in orders)
    assert strategy.getposition(strategy.datas[0]).size == 0


def test_unknown_sell_does_not_prove_cash_topup_condition():
    _, unknown = simulate_legacy([np.nan]*4, [np.nan]*4, cash_gate=.1)
    _, known = simulate_legacy([np.nan]*4, [0.]*4, cash_gate=.1)
    assert not any(r['signal'] == 'FACTOR_CHECK_CASH_EMERGENCY_EQUAL' for r in unknown)
    assert any(r['signal'] == 'FACTOR_CHECK_CASH_EMERGENCY_EQUAL' for r in known)


@pytest.mark.parametrize('obv,expected', [(np.nan, False), (0., True)])
def test_snapshot_unknown_obv_cannot_be_used_as_zero_to_buy(obv, expected):
    frame = prices(periods=5)
    frame['mac_total'] = frame['kdj_signal'] = frame['bottom_score'] = 1.
    frame['obv_bullish'] = obv
    cerebro = snapshot.create_cerebro(['000001.SZ'], frame, verbose=False)
    cerebro.addstrategy(snapshot.MacKdjBottomScoreBuyAndHoldStrategy)
    strategy = cerebro.run()[0]
    buys = [r for r in strategy.order_log if r['status'] == 'Completed' and r['side'] == 'BUY']
    assert bool(buys) is expected


def test_fundamental_filter_uses_three_states(monkeypatch):
    frame = prices(('A', 'B', 'C', 'D', 'E'), 1)
    frame['strong_buy_signal'] = [1., np.nan, 1., 0., 1.]
    base = frame[['time', 'htsc_code']].copy()
    base['pe_filter'] = [20., 60., 20., np.nan, 20.]
    base['pb_filter'] = [np.nan, np.nan, 2., np.nan, 2.]
    base['roe_filter'] = [20., 20., 20., np.nan, 20.]
    base['oper_revenue_yoy_filter'] = [20., 20., 20., np.nan, 20.]
    monkeypatch.setattr(fundamental_filter, '_prepare_base_frame', lambda *args: base)
    result, stats = fundamental_filter.apply_base_threshold_filter(frame, pd.DataFrame(), pd.DataFrame())
    np.testing.assert_equal(result.strong_buy_signal.to_numpy(), [np.nan, 0., 1., 0., 1.])
    assert stats['unknown_buy_signals'] == 1


def test_fundamental_missing_table_cannot_be_reported_as_valid_failure(monkeypatch):
    frame = prices(periods=3)
    frame['strong_buy_signal'] = [1., 0., np.nan]
    monkeypatch.setattr(fundamental_filter, '_prepare_base_frame', lambda *args: pd.DataFrame())
    result, stats = fundamental_filter.apply_base_threshold_filter(frame, pd.DataFrame(), pd.DataFrame())
    np.testing.assert_equal(result.strong_buy_signal.to_numpy(), [np.nan, 0., np.nan])
    assert stats['unknown_buy_signals'] == 2 and stats['filtered_buy_signals'] == 0
