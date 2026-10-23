"""训练标签的日期隔离、并列、排序query与逐年成熟边界。"""
from pathlib import Path
from types import SimpleNamespace
import sys
import joblib
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_rank_objective_research as m


@pytest.mark.parametrize('mode', ['rank', 'zscore', 'relevance'])
def test_label_transform_isolated_by_date(mode):
    dates=pd.to_datetime(['2021-01-01']*4+['2022-01-01']*4)
    y=np.array([1,1,2,10,3,5,6,7.])
    a=m.training_labels(dates,y,mode)
    y[4:]=[500,10,-100,300]
    b=m.training_labels(dates,y,mode)
    np.testing.assert_array_equal(a[:4],b[:4])
    np.testing.assert_array_equal(a[:4],m.training_labels(dates[:4],y[:4],mode))
    assert a[0]==a[1] and a[1]<a[2]<a[3]


def test_rank_label_matches_manual_standardized_average_ranks():
    y=[1.,1.,2.,10.];r=np.array([1.5,1.5,3.,4.])
    result=m.training_labels(['2021-01-01']*4,y,'rank')
    np.testing.assert_allclose(result,(r-r.mean())/r.std(),rtol=0,atol=1e-12)
    transformed=m.training_labels(['2021-01-01']*4,np.exp(y),'rank')
    np.testing.assert_array_equal(result,transformed)


@pytest.mark.parametrize('mode',['rank','zscore'])
def test_constant_date_becomes_zero(mode):
    np.testing.assert_array_equal(m.training_labels(['2021-01-01']*4,[2]*4,mode),np.zeros(4))


def test_relevance_ties_not_split_and_linear_gains():
    y=np.array([0]*100+[1]*100+[2]*100+[3]*100)
    r=m.training_labels(['2021-01-01']*400,y,'relevance')
    assert np.issubdtype(r.dtype,np.integer)
    assert len(np.unique(r))==4 and 0<=r.min()<=r.max()<=19
    for value in np.unique(y):assert len(np.unique(r[y==value]))==1
    assert m.make_tree('ranker',1,1).get_params()['label_gain']==list(range(20))


@pytest.mark.parametrize('dates', [['2021-01-02','2021-01-01'],['2021-01-01','2021-01-02','2021-01-01']])
def test_reject_noncontiguous_queries(dates):
    with pytest.raises(ValueError):m.query_sizes(dates)


def test_query_sizes_after_filter_and_upper_bound():
    dates=pd.to_datetime(['2021-01-01']*4+['2021-01-02']*3)
    keep=[0,1,3,4,6]
    np.testing.assert_array_equal(m.query_sizes(dates[keep]),[3,2])
    with pytest.raises(ValueError):m.query_sizes(['2021-01-01']*513)


@pytest.mark.parametrize('bars',[43,45,60])
def test_training_boundary_excludes_immature_labels_and_early_core(bars):
    dates=pd.bdate_range('2019-01-01','2026-09-14')
    times=pd.Series(np.repeat(dates,2));target=next(t for t,b in m.TARGETS.items() if b==bars)
    p=SimpleNamespace(dates=dates,times=times,years=times.dt.year.to_numpy(),frame=pd.DataFrame({target:np.ones(len(times))}))
    x=np.ones((len(times),2));mask,end=m.train_mask(p,x,target,'core',2024)
    assert len(dates[(dates>end)&(dates<'2024-01-01')])==bars
    assert not mask[p.years<2021].any() and not mask[times>end].any()
    old=mask.copy();p.frame.loc[times>end,target]=np.nan
    np.testing.assert_array_equal(m.train_mask(p,x,target,'core',2024)[0],old)


def test_label_nonfinite_rejected_and_singleton_preserved():
    with pytest.raises(ValueError):m.training_labels(['2021-01-01']*2,[1,np.nan],'rank')
    np.testing.assert_array_equal(m.training_labels(['2021-01-01'],[7],'raw'),[7])
    for mode in ('rank','zscore'):
        np.testing.assert_array_equal(m.training_labels(['2021-01-01'],[7],mode),[0])
    np.testing.assert_array_equal(m.query_sizes(['2021-01-01']),[1])


def test_tree_controls_and_ranker_reload(tmp_path):
    reg=m.make_tree('lgbm',42,1);ranker=m.make_tree('ranker',42,1)
    for key in ('n_estimators','learning_rate','num_leaves','max_depth','random_state','reg_lambda'):
        assert reg.get_params()[key]==ranker.get_params()[key]
    rng=np.random.default_rng(42);x=pd.DataFrame(rng.normal(size=(600,3)),columns=['a','b','c'])
    dates=np.repeat(pd.date_range('2021-01-01',periods=3),200)
    y=m.training_labels(dates,x.a.to_numpy(),'relevance')
    ranker.set_params(n_estimators=3,min_child_samples=10).fit(x,y,group=m.query_sizes(dates))
    file=tmp_path/'ranker.joblib';joblib.dump(ranker,file)
    np.testing.assert_array_equal(ranker.predict(x),joblib.load(file).predict(x))


def test_blend_all_dates_uses_ranks_and_rejects_nan():
    dates=[1,1,1,2,2,2];a=np.array([1,2,3,2,2,4.]);b=a[::-1]
    np.testing.assert_array_equal(m.rank_blend(dates,a,b),m.rank_blend(dates,100*a,2+b))
    with pytest.raises(ValueError):m.rank_blend([1,1],[1,np.nan],[2,3])
