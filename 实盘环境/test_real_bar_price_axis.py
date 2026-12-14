"""盘中、收盘批算的真实K线轴及不同股票相互隔离。"""
from pathlib import Path
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent / '实时因子'))
import realtime_factor_core as rt


def test_gap_positions_and_other_stocks_cannot_change_price_components():
    cases = []
    for n in [21, 277, 750, 1301]:
        x = np.arange(n)
        p = 20 + np.sin(x/13) + np.cos(x/29)
        positions = x+30
        positions[n//2:] += 75
        cases.append(dict(length=int(positions[-1])+1, positions=positions,
                          O=p, H=p+.3, L=p-.3, C=p+.03))
    result = rt.evaluate_close_price_scenarios(cases)
    for row, case in enumerate(cases):
        n = len(case['positions'])
        own = rt.evaluate_close_price_scenarios([dict(case, positions=np.arange(n), length=n)])
        np.testing.assert_allclose(result.iloc[row], own.iloc[0], rtol=0, atol=1e-12, equal_nan=True)


def test_live_cache_matches_own_axis_and_keeps_all_missing_real_row():
    dates = pd.bdate_range('2023-01-02', periods=900)
    frames = {key: pd.DataFrame(index=[*dates.strftime('%Y-%m-%d'), 'TODAY'], columns=['A','B'], dtype=float)
              for key in ['open','high','low','close']}
    positions = np.r_[np.arange(20,250),np.arange(310,901)]
    prices = 30 + np.sin(np.arange(len(positions))/9)
    for key, frame in frames.items():
        frame['B'] = 20 + np.sin(np.arange(901)/5)
        frame.iloc[positions,0] = prices + {'open':0, 'high':.5, 'low':-.5, 'close':.1}[key]
    dates = {'A':list(frames['close'].index[positions[:-1]]),
             'B':list(frames['close'].index[:-1])}
    result = rt._real_bar_price_last_values(frames, real_dates=dates)
    own = {field: frame.loc[frame.index[positions], ['A']].copy() for field, frame in frames.items()}
    for frame in own.values():
        frame.attrs = {}
    reference = rt._real_bar_price_last_values(own)
    np.testing.assert_allclose(result.loc['A'], reference.loc['A'], atol=1e-12, equal_nan=True)
    for frame in frames.values():
        frame.iloc[positions[-5],0] = np.nan
    broken = rt._real_bar_price_last_values(frames, real_dates=dates)
    assert broken.loc['A'].isna().all()
    pd.testing.assert_series_equal(broken.loc['B'], result.loc['B'])
