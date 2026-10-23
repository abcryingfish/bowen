"""训练历史窗口、权重、正则和因果选择的针对性测试。"""
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import Ridge

sys.path.append(str(Path(__file__).resolve().parent))
import sector_training_history_research as m


def sample():
    dates = pd.bdate_range('2018-01-01', periods=1700)
    times = pd.Series(np.repeat(dates, 2))
    return dates, times, np.ones(len(times), bool)


@pytest.mark.parametrize('option,days',[('window3',756),('window5',1260)])
def test_window_ends_at_mature_cutoff_and_scales_alpha(option, days):
    dates,times,eligible = sample()
    mask,w,alpha,r = m.history_design(dates,times,eligible,dates[1500],option)
    assert r['train_days'] == days
    assert times[mask].min() == dates[1501-days]
    assert times[mask].max() == dates[1500]
    assert alpha == pytest.approx(1000*days/1501)
    assert np.all(w==1)


def test_decay_half_life_and_missing_rows_normalization():
    dates,times,eligible = sample()
    eligible[1::5] = False
    mask,w,alpha,r = m.history_design(dates,times,eligible,dates[-1],'decay1')
    selected=times[mask].reset_index(drop=True)
    recent=w[selected.eq(dates[-1])][0]
    earlier=w[selected.eq(dates[-253])][0]
    assert recent/earlier == pytest.approx(2)
    assert w.mean() == pytest.approx(1)
    assert alpha == 1000
    assert 0 < r['kish_effective_rows'] < mask.sum()


def test_five_year_window_does_not_invent_early_history():
    dates,times,eligible = sample()
    a=m.history_design(dates,times,eligible,dates[500],'window5')
    b=m.history_design(dates,times,eligible,dates[500],'full')
    np.testing.assert_array_equal(a[0],b[0])
    assert a[2] == b[2] == 1000
    assert a[3]['train_days'] == 501


def test_constant_decay_weights_preserve_ridge_and_alpha_scale_preserves_average_loss():
    rng=np.random.default_rng(1)
    x=rng.normal(size=(50,4));y=rng.normal(size=50)
    a=Ridge(alpha=1000).fit(x,y)
    b=Ridge(alpha=1000).fit(x,y,sample_weight=np.ones(50))
    c=Ridge(alpha=2000).fit(np.repeat(x,2,axis=0),np.repeat(y,2))
    np.testing.assert_allclose(a.coef_,b.coef_,atol=1e-12)
    np.testing.assert_allclose(a.coef_,c.coef_,atol=1e-12)


def test_fixed_alpha_diagnostic_does_not_scale_penalty():
    dates,times,eligible=sample()
    a=m.history_design(dates,times,eligible,dates[-1],'window3',False)
    assert a[2] == 1000


@pytest.mark.parametrize('bars',[43,45,60])
def test_purge_retains_required_label_maturity(bars):
    dates,_,_=sample()
    end=m.purge_end(dates,'2023-01-01',bars)
    assert len(dates[(dates>end)&(dates<pd.Timestamp('2023-01-01'))]) == bars


def test_selection_rejects_one_bad_half_and_diagnostic_winner():
    baseline={'objective':.1,'half_ics':[.1,.1]}
    bad={'objective':.2,'half_ics':[.2,.09]}
    good={'objective':.11,'half_ics':[.11,.11]}
    assert m.select_history({'baseline':baseline,'both_window3':bad,'both_window3_fixed_alpha':good})=='baseline'
    assert m.select_history({'baseline':baseline,'both_window3':good})=='both_window3'


def test_window_rejects_empty_samples():
    dates,times,eligible=sample()
    with pytest.raises(ValueError):
        m.history_design(dates,times,~eligible,dates[-1],'full')


def test_key_alignment_reorders_and_rejects_missing_keys():
    base=pd.DataFrame({'htsc_code':['881001.THS','885001.THS'],'time':pd.to_datetime(['2024-01-01']*2)})
    other=base.iloc[::-1].copy();other['score']=[2,1]
    assert m.align(base,other).score.tolist()==[1,2]
    with pytest.raises(ValueError):m.align(base,other.iloc[:1])
