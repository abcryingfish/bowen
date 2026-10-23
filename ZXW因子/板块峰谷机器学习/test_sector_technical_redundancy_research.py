"""逐折特征筛选、删除证据、成熟边界及主键契约。"""
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_technical_redundancy_research as m


def sample():
    rng=np.random.default_rng(5)
    times=pd.Series(np.repeat(pd.bdate_range('2022-01-03',periods=20),40))
    a=rng.normal(size=len(times))
    return pd.DataFrame({'a':a,'b':a*3+7,'c':-a,'d':rng.normal(size=len(times)),'constant':1.}),times


def test_redundancy_removes_positive_negative_and_constant():
    frame,times=sample();mask=np.ones(len(frame),bool)
    corr,coverage,varying,meta=m.correlation_inputs(frame,times,mask)
    selected,record=m.choose_features(frame.columns,corr,coverage,varying,.95)
    assert selected==['a','d']
    reasons={r['feature']:r for r in record['removed']}
    assert reasons['c']['correlation']==pytest.approx(-1)
    assert reasons['b']['representative']=='a'
    assert 'constant' in reasons
    assert meta['train_rows']==800


def test_future_inputs_cannot_change_training_selection():
    frame,times=sample();mask=times.lt('2022-01-17').to_numpy()
    before=m.correlation_inputs(frame,times,mask)
    changed=frame.copy();changed.loc[~mask]=np.arange((~mask).sum())[:,None]*np.arange(5)
    after=m.correlation_inputs(changed,times,mask)
    for a,b in zip(before[:3],after[:3]):np.testing.assert_array_equal(a,b)
    assert before[3]==after[3]


def test_selection_is_column_order_invariant_and_output_order_preserved():
    frame,times=sample();mask=np.ones(len(frame),bool)
    args=m.correlation_inputs(frame,times,mask)
    selected,_=m.choose_features(frame.columns,*args[:3],.95)
    reverse=frame[frame.columns[::-1]];args=m.correlation_inputs(reverse,times,mask)
    reverse_selected,_=m.choose_features(reverse.columns,*args[:3],.95)
    assert set(selected)==set(reverse_selected)
    assert reverse_selected==['d','a']


def test_every_removed_correlated_feature_has_kept_representative():
    frame,times=sample();args=m.correlation_inputs(frame,times,np.ones(len(frame),bool))
    selected,record=m.choose_features(frame.columns,*args[:3],.9)
    for row in record['removed']:
        if row['reason']=='absolute_correlation':
            assert row['representative'] in selected
            assert abs(row['correlation'])>=.9


@pytest.mark.parametrize('threshold',[0,-.1,1.01])
def test_bad_threshold_rejected(threshold):
    with pytest.raises(ValueError):m.choose_features(['a'],np.eye(1),[1],[True],threshold)


def test_no_variable_features_fails_explicitly():
    with pytest.raises(ValueError):m.choose_features(['a'],np.eye(1),[1],[False],.9)


@pytest.mark.parametrize('bars',[43,45,60])
def test_mature_training_tail(bars):
    dates=pd.bdate_range('2016-01-01','2026-09-14')
    end=m.purge_end(dates,'2023-01-01',bars)
    assert len(dates[(dates>end)&(dates<pd.Timestamp('2023-01-01'))])==bars


def test_past_selection_rejects_unstable_or_unknown_variant():
    b={'objective':.1,'half_ics':[.1,.1]};bad={'objective':.2,'half_ics':[.09,.3]};good={'objective':.12,'half_ics':[.12,.12]}
    assert m.choose_prior({'baseline':b,'raw90':bad,'not_predefined':good})=='baseline'
    assert m.choose_prior({'baseline':b,'raw98':good})=='raw98'


def test_key_alignment_reorders_and_rejects_duplicate():
    frame=pd.DataFrame({'htsc_code':['881001.THS','885001.THS'],'time':pd.to_datetime(['2024-01-01']*2)})
    other=frame.iloc[::-1].copy();other['score']=[2,1]
    assert m.align(frame,other).score.tolist()==[1,2]
    with pytest.raises(ValueError):m.align(frame,pd.concat([other.iloc[:1]]*2))
