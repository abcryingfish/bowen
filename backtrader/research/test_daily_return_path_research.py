# -*- coding: utf-8 -*-
from pathlib import Path
import sys
import numpy as np
import pytest
sys.path.append(str(Path(__file__).resolve().parent))
from daily_return_path_research import metrics,adjustment_anomaly


def test_identical_returns_have_distinct_concentration_but_same_efficiency():
    g=np.zeros((3,60));g[0,29]=np.log(1.2);g[1,27:32]=np.log(1.2)/5;g[2,:]=np.log(1.2)/60
    m=metrics(g)
    assert np.allclose(m.total_return,.2)
    assert np.allclose(m.up_top10_share,[1,1,.1])
    assert np.allclose(m.up_effective_days,[1,5,60])
    assert np.allclose(m.efficiency,1.)
    assert m.up_n50_days.tolist()==[1,3,30]
    assert m.trend_r2.iloc[2]==pytest.approx(1.)


def test_losses_are_symmetric_in_log_contributions():
    g=np.zeros((2,60));g[0,20]=np.log(.8);g[1,:]=np.log(.8)/60
    m=metrics(g)
    assert np.allclose(m.total_return,-.2)
    assert np.allclose(m.down_top10_share,[1,.1])
    assert np.allclose(m.down_effective_days,[1,60])
    assert m.up_top10_share.isna().all()


def test_gains_and_losses_do_not_divide_by_near_zero_net_profit():
    g=np.tile([.01,-.01],30)[None,:];m=metrics(g).iloc[0]
    assert m.total_return==pytest.approx(0.,abs=1e-14)
    assert m.up_top10_share==pytest.approx(.2)
    assert m.down_top10_share==pytest.approx(.2)
    assert m.efficiency==pytest.approx(0.)
    assert m.up_longest_run==1 and m.down_longest_run==1


def test_contiguous_burst_differs_from_scattered_large_days():
    g=np.zeros((2,60));g[0,20:25]=.02;g[1,[0,10,20,30,40]]=.02
    m=metrics(g)
    assert np.allclose(m.up_top5_share,1.)
    assert np.allclose(m.up_burst5_share,[1.,.2])
    assert m.up_longest_run.tolist()==[5,1]


def test_flat_window_has_zero_efficiency_and_undefined_directional_shares():
    m=metrics(np.zeros((1,60))).iloc[0]
    assert m.total_return==0 and m.efficiency==0
    assert np.isnan(m.up_top10_share) and np.isnan(m.down_top10_share) and np.isnan(m.trend_r2)


def test_removing_best_days_recompounds_instead_of_subtracting_simple_returns():
    g=np.zeros((1,20));g[0,:3]=np.log([1.1,1.05,.9]);m=metrics(g).iloc[0]
    assert m.total_return==pytest.approx(1.1*1.05*.9-1)
    assert m.return_without_top_up==pytest.approx(-.1)
    assert m.return_without_top_down==pytest.approx(1.1*1.05-1)


def test_small_valid_returns_do_not_turn_effective_days_into_missing():
    m=metrics(np.full((1,60),1e-8)).iloc[0]
    assert m.up_effective_days==pytest.approx(60.)
    assert m.up_n50_days==30 and m.trend_r2==pytest.approx(1.)


@pytest.mark.parametrize('g',[np.array([[np.nan,0.]]),np.array([[np.inf,0.]]),np.zeros((1,1)),np.zeros(3)])
def test_invalid_or_incomplete_windows_are_rejected(g):
    with pytest.raises(ValueError): metrics(g)


def test_metrics_scale_invariant_and_sign_symmetric():
    g=np.random.default_rng(3).normal(0,.02,size=(20,60))
    a=metrics(g);b=metrics(g*3);c=metrics(-g)
    for col in ['up_top10_share','down_top10_share','up_effective_days','down_effective_days','efficiency','trend_r2']:
        assert np.allclose(a[col],b[col],equal_nan=True)
    assert np.allclose(a.up_top10_share,c.down_top10_share)
    assert np.allclose(a.up_effective_days,c.down_effective_days)


def test_large_factor_event_is_quarantined_but_real_price_jump_and_neutral_split_are_not():
    g=np.log([3*3.67/3.78,1.4,1.,.99])
    factors=np.array([3.,1.,2.,1.01])
    assert adjustment_anomaly(g,factors).tolist()==[True,False,False,False]
