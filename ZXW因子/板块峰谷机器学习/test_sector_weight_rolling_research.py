"""权重贡献符号/尺度、日截面 IC 与标签成熟契约。"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parent))
import sector_weight_rolling_research as m


def test_contribution_multipliers_preserve_sign_l1_and_zero():
    coeff=np.array([.3,-.2,0.,.1])
    changed=m.adjusted_coefficients(coeff,[1.5,.5,1.2,.8])
    np.testing.assert_array_equal(np.sign(changed),np.sign(coeff))
    assert abs(changed).sum()==pytest.approx(abs(coeff).sum())
    np.testing.assert_allclose(m.adjusted_coefficients(coeff,np.ones(4)),coeff)
    np.testing.assert_array_equal(m.adjusted_coefficients(np.zeros(4),np.ones(4)),np.zeros(4))


@pytest.mark.parametrize('mults',[[0,1],[1,2],[np.nan,1],[1]])
def test_invalid_multiplier_rejected(mults):
    with pytest.raises(ValueError):m.adjusted_coefficients([.1,-.2],mults)


def test_cached_daily_ic_matches_reference_with_ties_missing_targets():
    rng=np.random.default_rng(13)
    times=pd.Series(np.repeat(pd.bdate_range('2024-01-01',periods=40),30))
    actual=rng.integers(0,7,len(times)).astype(float);pred=rng.normal(size=len(times));actual[5]=np.nan
    evaluator=m.DailyEvaluator(times,actual)
    result=evaluator.score(pred)
    frame=pd.DataFrame({'time':times,'target':actual,'pred':pred})
    expected=m.regression_metrics(frame,'target','pred')
    assert result['ic']==pytest.approx(expected['rank_ic'],abs=1e-12)
    assert result['days']==40


@pytest.mark.parametrize('bars',[43,45,60])
def test_selection_tail_mature_before_new_year(bars):
    dates=pd.bdate_range('2019-01-01','2026-09-14')
    for year in range(2021,2027):
        end=m.purge_end(dates,f'{year}-01-01',bars)
        assert len(dates[(dates>end)&(dates<f'{year}-01-01')])==bars


def test_effective_weights_change_relative_contributions_not_feature_ranks():
    x=np.array([[.1,.9],[.9,.1]])
    base=np.array([1.,1.])
    np.testing.assert_allclose(x@base,[1,1])
    pred=x@m.adjusted_coefficients(base,[1.5,.5])
    assert pred[1]>pred[0]
