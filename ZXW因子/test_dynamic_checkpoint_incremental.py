"""动态回看只推进新算子行，三日结果与原全历史逐值相等。"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).parent))
from 因子热缓存管理 import compute_numerical_checkpoint
from MACD因子 import build_d_class_factor_bundle,operator_checkpoint_scope
from 抄底因子 import build_bottom_fishing_factor_bundle
from 卖出MACD import build_macd_sell_factor_bundle

@pytest.mark.parametrize('builder',[build_d_class_factor_bundle,build_bottom_fishing_factor_bundle,build_macd_sell_factor_bundle])
def test_dynamic_three_day_continuation(builder):
    rng=np.random.default_rng(102)
    dates=pd.bdate_range('2014-01-01',periods=3000)
    close=pd.DataFrame(50*np.exp(np.cumsum(rng.normal(0,.025,(3000,2)),axis=0)),index=dates,columns=['INDEX','ETF'])
    inputs=dict(O=close*.999,H=close*1.02,L=close*.98,C=close)
    expected=builder(**inputs)['factor_dfs']
    _,state=compute_numerical_checkpoint(builder,{k:v.iloc[:-3] for k,v in inputs.items()},
        window=32,context_bars=32,owner=builder.__name__,operator_scope=operator_checkpoint_scope)
    for end in range(2997,3000):
        start=min(pd.Timestamp(s['read_start']) for s in state.values())
        tail={k:v.loc[start:dates[end]] for k,v in inputs.items()}
        assert len(tail['C'])<=66
        actual,state=compute_numerical_checkpoint(builder,tail,initial_states=state,window=32,context_bars=32,
            owner=builder.__name__,operator_scope=operator_checkpoint_scope)
        for key,frame in actual['factor_dfs'].items():
            np.testing.assert_array_equal(frame.iloc[-1].to_numpy(np.float32),expected[key].iloc[end].to_numpy(np.float32),
                err_msg=f'{builder.__name__}/{key}/{dates[end]}')


@pytest.mark.parametrize('builder',[build_d_class_factor_bundle,build_bottom_fishing_factor_bundle,build_macd_sell_factor_bundle])
@pytest.mark.parametrize('length',[15,65,120,900])
def test_dynamic_short_history_missing_fields_and_suspension(builder,length):
    rng=np.random.default_rng(72)
    index=pd.bdate_range('2020-01-01',periods=length)
    close=pd.DataFrame(20*np.exp(np.cumsum(rng.normal(0,.03,(length,2)),axis=0)),index=index,columns=['A','B'])
    inputs=dict(O=close*.999,H=close*1.01,L=close*.99,C=close)
    # 缺字段仍占真实K线；停牌则从该股真实日期轴剔除。
    for frame in inputs.values():frame.iloc[5,0]=np.nan
    observed=pd.DataFrame(True,index=index,columns=close.columns)
    observed.iloc[10,1]=False
    _,state=compute_numerical_checkpoint(builder,{k:v.iloc[:-3] for k,v in inputs.items()},valid_bar=observed.iloc[:-3],
        owner=builder.__name__,window=32,context_bars=32,operator_scope=operator_checkpoint_scope)
    for end in range(length-3,length):
        start=min(pd.Timestamp(s['read_start']) for s in state.values())
        actual,state=compute_numerical_checkpoint(builder,{k:v.loc[start:index[end]] for k,v in inputs.items()},
            initial_states=state,valid_bar=observed.loc[start:index[end]],owner=builder.__name__,window=32,context_bars=32,operator_scope=operator_checkpoint_scope)
        for code in close.columns:
            dates=index[:end+1][observed[code].iloc[:end+1].to_numpy()]
            expected=builder(**{k:v.loc[dates,[code]] for k,v in inputs.items()})['factor_dfs']
            for key,frame in actual['factor_dfs'].items():
                np.testing.assert_array_equal(np.float32(frame.at[index[end],code]),np.float32(expected[key].iloc[-1,0]),
                    err_msg=f'{builder.__name__}/{length}/{key}/{code}/{index[end]}')
