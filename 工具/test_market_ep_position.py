# -*- coding: utf-8 -*-
import importlib.util
from pathlib import Path

import pandas as pd
import pytest
import numpy as np

spec = importlib.util.spec_from_file_location("ep_position", Path(__file__).with_name("回测市场EP仓位.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_grid_position_linear_and_clamped():
    result = module.grid_position(pd.Series([0.02, 0.04, 0.05, 0.06, 0.08, 0.12]))
    assert result.tolist() == [0.50, 0.50, 0.62, 0.76, 1.00, 1.00]
    assert all((result * 100).round().astype(int) % 2 == 0)


def test_signal_is_executed_next_day():
    out = module.make_targets(pd.Series([0.04, 0.08, 0.04])).shift(1)
    assert pd.isna(out.loc[0, 'linear'])
    assert out.loc[1, 'linear'] == 0.50
    assert out.loc[2, 'linear'] == 1.00


def market_frame(overnight, intraday):
    times = pd.date_range('2026-01-01', periods=len(overnight))
    return pd.DataFrame(dict(time=times, previous_day=times-pd.Timedelta(days=1),
                             overnight_return=overnight, intraday_return=intraday))


def test_new_position_does_not_earn_overnight_return():
    frame = market_frame([0., .1], [0., .1])
    curve = module.simulate(frame, pd.Series([.5, 1.], name='linear'), cost=0)
    assert curve.nav.iloc[1] == pytest.approx(1.05*1.1)


def test_cost_cash_and_full_investment_balance():
    s, c, turnover, fee = module.trade_to_target(0, 1, 1, .001)
    assert s == pytest.approx(1/1.001)
    assert c == pytest.approx(0)
    assert s+c+fee == pytest.approx(1)
    s2, c2, _, fee2 = module.trade_to_target(s, c, .5, .001)
    assert s2/(s2+c2) == pytest.approx(.5)
    assert s2+c2+fee2 == pytest.approx(s+c)


def test_unchanged_target_holds_drift_and_no_hidden_rebalance():
    curve = module.simulate(market_frame([0., 0.], [.1, .1]), pd.Series([.5, .5], name='linear'), cost=0)
    assert curve.nav.iloc[-1] == pytest.approx(.5*1.1**2+.5)
    assert curve.traded.tolist() == [1, 0]
    assert curve.open_position.iloc[-1] > .5


def test_smoothing_preserves_raw_ep_boundaries_and_causality():
    ep = pd.Series([.06]*70+[.03,.09])
    targets = module.make_targets(ep)
    for col in ['linear','smooth20','smooth60','convex','sine','sine20']:
        assert targets[col].iloc[-2:].tolist() == [.5,1.]
    pd.testing.assert_frame_equal(targets.iloc[:70], module.make_targets(ep.iloc[:70]))


def test_sine_mapping_endpoints_midpoints_missing_and_grid():
    ep = pd.Series([.02,.04,.05,.06,.07,.08,.12,np.nan])
    result = module.make_targets(ep)['sine']
    assert result.iloc[:7].tolist() == [.5,.5,.7,.86,.96,1.,1.]
    assert pd.isna(result.iloc[-1])
    curve = module.make_targets(pd.Series(np.linspace(.04,.08,1001)))
    assert curve.sine.diff().dropna().ge(-1e-10).all()
    assert (curve.sine >= curve.linear-1e-10).all()
    np.testing.assert_allclose(curve.sine/.02, np.round(curve.sine/.02), atol=1e-10)


def test_sine20_averages_ep_before_mapping_and_delays_execution():
    ep = pd.Series([.041]*10+[.079]*10+[.04,.08,np.nan])
    result = module.make_targets(ep)
    assert result.sine20.iloc[:19].isna().all()
    # 平均E/P=6%，正弦仓位85.36%取整86%；先映射再平均会不同。
    assert result.sine20.iloc[19] == .86
    assert result.sine20.iloc[20] == .5
    assert result.sine20.iloc[21] == 1.
    assert pd.isna(result.sine20.iloc[22])
    assert result.sine20.iloc[19] != pytest.approx(result.sine.iloc[:20].mean())
    executed = result.sine20.shift(1)
    assert executed.iloc[20] == .86
    assert executed.iloc[21] == .5


def test_drawdown_includes_initial_loss():
    curve = module.simulate(market_frame([0.,0.], [-.1,0.]), pd.Series([1.,1.],name='full'), cost=0)
    stats = module.metrics(curve, pd.Timestamp('2025-12-31'))
    assert stats['max_drawdown'] == pytest.approx(-.1)


def test_return_loader_excludes_missing_adjustment_and_suspended_interval(tmp_path):
    t = tmp_path/'t'/'year=2026'/'month=01'
    a = tmp_path/'a'/'year=2026'/'month=01'
    t.mkdir(parents=True)
    a.mkdir(parents=True)
    dates = pd.date_range('2026-01-01', periods=3)
    rows, factors = [], []
    for code, closes, present in [('600001.SH', [100.,110.,121.], [0,1,2]),
                                  ('600002.SH', [100.,1000.,1000.], [0,1,2]),
                                  ('600003.SH', [100.,100.,200.], [0,2])]:
        for i in present:
            rows.append(dict(time=dates[i], htsc_code=code, open=closes[i], close=closes[i], total_market_val=100.))
            if code != '600002.SH':
                factors.append(dict(time=dates[i], htsc_code=code, adj_factor=1.))
    pd.DataFrame(rows).to_parquet(t/'merged.parquet', index=False)
    pd.DataFrame(factors).to_parquet(a/'merged.parquet', index=False)
    out = module.load_market_returns(tmp_path/'t', tmp_path/'a')
    np.testing.assert_allclose(out.market_return.iloc[1:], [.1, .1])
    assert out.return_stocks.iloc[-1] == 1
    assert out.return_cap_coverage.iloc[-1] == pytest.approx(.5)
