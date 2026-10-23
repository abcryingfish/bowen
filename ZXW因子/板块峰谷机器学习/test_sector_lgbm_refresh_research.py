"""扩展训练、固定种子、隔离边界与排名混合契约。"""
from pathlib import Path
from types import SimpleNamespace
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_lgbm_refresh_research as m


def sample():
    dates=pd.bdate_range('2016-01-01','2026-09-14');times=pd.Series(np.repeat(dates,3))
    return dates,times,np.ones(len(times))


@pytest.mark.parametrize('bars',[43,45,60])
def test_expanding_train_preserves_original_and_maturity(bars):
    dates,times,y=sample();previous=np.zeros(len(times),bool)
    for year in (2024,2025,2026):
        mask,info=m.expanding_train(times,dates,y,year,bars)
        assert np.all(mask[previous]);previous=mask
        end=pd.Timestamp(info['train_end'])
        assert len(dates[(dates>end)&(dates<pd.Timestamp(f'{year}-01-01'))])==bars
        assert info['added_rows']>0
        assert info['train_rows']==mask.sum()
        assert pd.Timestamp(info['train_start'])>=m.TRAIN_START


def test_future_labels_do_not_change_past_training():
    dates,times,y=sample();a=m.expanding_train(times,dates,y,2024,60)
    y[times.ge('2024-01-01')]=np.nan;b=m.expanding_train(times,dates,y,2024,60)
    np.testing.assert_array_equal(a[0],b[0]);assert a[1]==b[1]


@pytest.mark.parametrize('year',[2023,2027])
def test_cannot_refresh_unplanned_year(year):
    dates,times,y=sample()
    with pytest.raises(ValueError):m.expanding_train(times,dates,y,year,43)


def test_seed_and_all_original_hyperparams_unchanged():
    params={'objective':'huber','num_iterations':180,'learning_rate':.04,'num_leaves':31,'max_depth':7,
            'min_data_in_leaf':200,'bagging_fraction':.85,'bagging_freq':1,'feature_fraction':.85,
            'lambda_l1':.1,'lambda_l2':1.5,'max_bin':127,'deterministic':True,'force_col_wise':True,'seed':20261824}
    seed=m.verify_original_params(SimpleNamespace(params=params))
    assert m.make_lgb(seed,2).get_params()['random_state']==20261824
    params['num_iterations']=200
    with pytest.raises(ValueError):m.verify_original_params(SimpleNamespace(params=params))


def test_factorial_and_single_group_policies():
    assert len(m.VARIANTS)==9 and len(m.OTHER)==5
    assert m.VARIANTS['technical_refresh']=={'technical':True,'core':[]}
    assert m.VARIANTS['core_refresh']=={'technical':False,'core':list(m.OTHER)}
    assert m.VARIANTS['full_refresh']=={'technical':True,'core':list(m.OTHER)}
    assert 'market_state_conditioned' not in m.POLICY['delta_peak_5d']


def test_rank_blend_consistent_scale_all_dates_and_ties():
    times=np.repeat(pd.date_range('2024-01-01',periods=2),4)
    a=np.array([1,1,2,3,1,2,3,4.]);b=np.array([3,2,1,1,4,3,2,1.])
    result=m.daily_rank_blend(times,a,b)
    np.testing.assert_allclose(result,m.daily_rank_blend(times,a*100+2,b*.01-3))
    assert (result>0).all() and (result<=1).all()
    np.testing.assert_allclose(m.daily_rank_blend(times,a,a),pd.Series(a).groupby(times).rank(pct=True))


@pytest.mark.parametrize('bad',[[1,np.nan],[1,2,3]])
def test_rank_blend_rejects_invalid_inputs(bad):
    with pytest.raises(ValueError):m.daily_rank_blend([1,1],[1,2],bad)


def test_alignment_reorders_and_rejects_missing_or_duplicate():
    frame=pd.DataFrame({'htsc_code':['881001.THS','885001.THS'],'time':pd.to_datetime(['2024-01-01']*2)})
    other=frame.iloc[::-1].copy();other['score']=[2,1]
    assert m.align(frame,other).score.tolist()==[1,2]
    with pytest.raises(ValueError):m.align(frame,other.iloc[:1])
    with pytest.raises(ValueError):m.align(frame,pd.concat([other.iloc[:1]]*2))
