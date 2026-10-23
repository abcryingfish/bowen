"""按目标选择与统一选择的时间、窗口、排名尺度契约。"""
from pathlib import Path
from types import SimpleNamespace
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_target_specific_research as m


def panel():
    dates=pd.bdate_range('2019-01-01','2026-09-14')
    times=pd.Series(np.repeat(dates,3));target=next(iter(m.TARGETS))
    frame=pd.DataFrame({target:np.ones(len(times))})
    return SimpleNamespace(dates=dates,times=times,years=times.dt.year.to_numpy(),frame=frame),target


def test_fixed_grid_and_target_policies():
    assert len(m.CONFIGS)==54
    assert len(m.group_names('delta_peak_5d','original'))==5
    assert len(m.group_names('delta_valley_20d','original'))==6
    for target in m.TARGETS:
        assert 'constituent_breadth' not in m.group_names(target,'no_breadth')
        assert m.group_names(target,'technical_relative')==['technical','relative_strength']


def test_window_alpha_and_mature_training_tail():
    p,target=panel();x=np.ones((len(p.times),2))
    mask,alpha,info=m.training_design(p,x,target,2026,'core',1000,'window3')
    assert info['train_days']==756
    assert alpha==pytest.approx(1000*mask.sum()/info['full_history_rows'])
    end=pd.Timestamp(info['train_end'])
    assert len(p.dates[(p.dates>end)&(p.dates<pd.Timestamp('2026-01-01'))])==43
    assert p.times[mask].min()>=pd.Timestamp('2021-01-01')


def test_top_training_excludes_pre2021_even_if_inputs_finite():
    p,target=panel();mask,alpha,info=m.training_design(p,np.ones((len(p.times),2)),target,2023,'core',100,'full')
    assert p.times[mask].min()==pd.Timestamp('2021-01-01')
    assert alpha==100


def score(obj,years,halves):return {'objective':obj,'year_ics':years,'half_ics':halves}


def test_candidate_with_one_bad_year_rejected():
    name=next(n for n in m.CONFIGS if n!='baseline')
    scores={'baseline':score(.1,[.1,.1],[.1]*4),name:score(.2,[.09,.3],[.1]*4)}
    assert m.choose_config(scores)=='baseline'


def test_candidate_with_bad_half_rejected():
    name=next(n for n in m.CONFIGS if n!='baseline')
    scores={'baseline':score(.1,[.1,.1],[.1]*4),name:score(.2,[.2,.2],[.09,.3,.2,.2])}
    assert m.choose_config(scores)=='baseline'


def test_consistent_gain_accepted_unknown_ignored():
    name=next(n for n in m.CONFIGS if n!='baseline')
    scores={'baseline':score(.1,[.1,.1],[.1]*4),name:score(.12,[.12,.12],[.12]*4),'unknown':score(.9,[.9,.9],[.9]*4)}
    assert m.choose_config(scores)==name


def test_future_ic_changes_cannot_affect_choice():
    dates=pd.bdate_range('2022-01-01','2025-12-31')
    frame=pd.DataFrame(.1,index=dates,columns=list(m.CONFIGS))
    name=next(n for n in m.CONFIGS if n!='baseline');frame[name]=.11
    end=pd.Timestamp('2023-09-29')
    before=m.validation_scores(frame,2024,end,dates)
    frame.loc[frame.index>end,:]=999
    after=m.validation_scores(frame,2024,end,dates)
    assert before==after
    assert m.choose_config(after)==name
    assert before['baseline']['half_days']==[129,131,130,65]


def test_validation_common_dates_and_sparse_half_rejected():
    dates=pd.bdate_range('2022-01-01','2023-09-29')
    frame=pd.DataFrame(.1,index=dates,columns=list(m.CONFIGS))
    sparse=dates[(dates.year==2022)|(dates.month<=6)|(dates.day==1)]
    with pytest.raises(ValueError):m.validation_scores(frame,2024,dates[-1],sparse)


def test_rank_blend_scale_invariance_and_daily_ties():
    times=pd.Series(np.repeat(pd.date_range('2024-01-01',periods=2),4))
    a=np.array([1,1,2,3,3,2,1,1.]);b=np.array([4,3,2,1,1,2,3,4.])
    result=m.blend_rank_predictions(times,a,b)
    np.testing.assert_allclose(result,m.blend_rank_predictions(times,a*100+7,b*.01-9))
    assert np.all((result>=0)&(result<=1))


@pytest.mark.parametrize('bars',[43,45,60])
def test_shared_selection_purge_is_never_shorter_than_target(bars):
    dates=pd.bdate_range('2019-01-01','2026-09-14')
    assert m.purge_end(dates,'2025-01-01',60)<=m.purge_end(dates,'2025-01-01',bars)
