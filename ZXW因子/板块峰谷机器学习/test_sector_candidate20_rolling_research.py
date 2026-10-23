"""备选筛选、时序资格、权重与整层对照契约。"""
import sys
from pathlib import Path
import json

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_candidate20_rolling_research as m


def test_twenty_are_distinct_improved_alternatives_not_previous_winners():
    choices = m.choose_twenty()
    assert len(choices) == 20
    assert len({(c['stage'], c['target'], c['trial']) for c in choices}) == 20
    assert pd.Series([c['stage'] for c in choices]).value_counts().eq(4).all()
    for c in choices:
        assert c['trial'] != c['previous_selected_trial']
        assert c['validation_gain'] > .001
        payload = json.loads(Path(c['source_study']).read_text(encoding='utf-8'))
        base = payload['trials'][0]['user_attrs']['fold_ics']
        assert all(a >= b-.005 for a, b in zip(c['fold_ics'], base))
        if c['stage'] in m.TUNED_GROUPS:
            assert c['stage'] in m.POLICY[c['target']]


def test_recency_weights_preserve_mean_and_favor_recent_observations():
    dates = pd.bdate_range('2020-01-01', periods=1000)
    times = pd.Series(np.repeat(dates, 2))
    train = times.le(dates[-100]).to_numpy()
    weights = m.recency_weights(dates, times, train, dates[-100], 252)
    assert weights.mean() == pytest.approx(1.)
    assert weights[-1] > weights[0] > 0
    assert weights[0] == weights[1]


@pytest.mark.parametrize('bars',[43,45,60])
def test_inner_labels_mature_before_outer_year(bars):
    dates = pd.bdate_range('2019-01-01','2026-09-14')
    for year in (2024,2025,2026):
        end = m.purge_end(dates,f'{year}-01-01',bars)
        assert len(dates[(dates > end) & (dates < f'{year}-01-01')]) == bars


def test_rolling_options_are_fixed_before_outcomes():
    assert len(m.ROLLING_OPTIONS) == 8
    assert m.ROLLING_OPTIONS['ridge_1000']['alpha'] == 1000
    assert m.ROLLING_OPTIONS['recent_weight']['half_life'] == 252
    assert m.ROLLING_OPTIONS['two_year_window']['window'] == 504
    assert m.ROLLING_OPTIONS['equal_weight']['blend'] == 1


def test_rank_is_per_date_and_preserves_missing():
    panels = object.__new__(m.Panels)
    panels.times = pd.Series(pd.to_datetime(['2020-01-01']*3+['2020-01-02']*3))
    values = panels.rank(np.array([1.,3.,2.,np.nan,100.,-1.]))
    np.testing.assert_allclose(values[:3],[1/3,1,2/3])
    assert np.isnan(values[3])
    np.testing.assert_allclose(values[4:],[1,.5])


def test_ridge_context_gate_rejects_no_actual_improvement(tmp_path):
    dates=pd.bdate_range('2019-01-01','2019-12-31')
    panels=object.__new__(m.Panels)
    panels.times=pd.Series(np.repeat(dates,20))
    panels.dates=dates
    panels.years=panels.times.dt.year.to_numpy()
    target='delta_peak_ultra_short'
    rng=np.random.default_rng(123)
    x=rng.normal(size=(len(panels.times),2))
    panels.frame=pd.DataFrame({'time':panels.times,target:x[:,0]+rng.normal(size=len(x))})
    panels.technical=lambda _: (x,['a','b'])
    choice={'id':'invalid_context','target':target,'stage':'ridge_technical','params':{'alpha':1000.}}
    with pytest.raises(ValueError,match='未达到改善门槛'):
        m.validate_ridge_context(tmp_path,panels,[choice])
