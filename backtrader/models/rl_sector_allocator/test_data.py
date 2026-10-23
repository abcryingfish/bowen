import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parent))
from data import aligned,features_for_prices,training_mask,PROBS
from config import Config


def test_alignment_by_keys_not_row_order():
    x=pd.DataFrame({'htsc_code':['881001.THS','881002.THS'],'time':pd.to_datetime(['2020-01-01']*2)})
    y=x.iloc[::-1].copy();y['a']=[2,1]
    assert aligned(x,y).a.tolist()==[1,2]
    with pytest.raises(ValueError):aligned(x,y.iloc[:1])


def test_features_causal_and_benchmark_equal_returns():
    dates=pd.bdate_range('2020-01-01',periods=100)
    rows=[]
    for code,base,growth in [('881001.THS',10,1.001),('881002.THS',10000,1.002)]:
        for i,d in enumerate(dates):rows.append(dict(htsc_code=code,time=d,close=base*growth**i,open=base*growth**i))
    x=pd.DataFrame(rows);prob=x[['htsc_code','time']].copy()
    for p in PROBS:prob[p]=.1
    a,cols,market=features_for_prices(x,prob)
    changed=x.copy();changed.loc[changed.time>dates[75],'close']*=100
    b,_,_=features_for_prices(changed,prob)
    pd.testing.assert_frame_equal(a[a.time<=dates[75]],b[b.time<=dates[75]])
    np.testing.assert_allclose(a.loc[a.time.eq(dates[50]),'market_return_1'],.0015,atol=1e-12)
    assert not any('future' in c for c in cols+market)


def test_bad_config_rejected():
    for params in ({'slippage':-.01},{'max_weight':1.2},{'execution':'bad'},{'commission':float('nan')}):
        with pytest.raises(ValueError):Config(**params)


def test_training_mask_excludes_warmup_and_validation():
    dates=pd.to_datetime(['2016-12-30','2017-01-03','2021-12-31','2022-01-04'])
    assert training_mask(dates).tolist()==[False,True,True,False]
    with pytest.raises(ValueError):training_mask(dates,start='2030-01-01')
