"""小块合并保持 combine_first 的旧值优先、空值和轴语义。"""
import ast
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

source=Path(__file__).with_name('ZXW策略技术因子生成.py')
node=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
          if isinstance(n,ast.FunctionDef) and n.name=='_merge_incremental_factor_frame')
ns=dict(pd=pd)
exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),ns)
merge=ns['_merge_incremental_factor_frame']

@pytest.mark.parametrize('dtype',['float32','float64','int64','object'])
def test_overlapping_values_and_axes_match_original(dtype):
    old=pd.DataFrame([[0,2],[3,4]],index=[2,1],columns=['B','A'],dtype=dtype)
    new=pd.DataFrame([[9,8],[7,6]],index=[1,3],columns=['A','C'],dtype=dtype)
    snapshot=old.copy(deep=True)
    pd.testing.assert_frame_equal(merge(old,new),old.combine_first(new))
    pd.testing.assert_frame_equal(old,snapshot)

def test_random_incremental_nulls_zeros_and_disjoint_columns():
    rng=np.random.default_rng(32)
    old=pd.DataFrame(rng.normal(size=(5,30)),columns=[f'C{i:03}' for i in range(30)])
    old.iloc[::2,::3]=np.nan
    for offset in range(20):
        new=pd.DataFrame(rng.normal(size=(3,4)),index=[2,4,5],columns=[f'C{i:03}' for i in range(offset,offset+4)])
        new.iloc[0,0]=np.nan;new.iloc[1,1]=0
        expected=old.combine_first(new)
        actual=merge(old,new)
        pd.testing.assert_frame_equal(actual,expected)
        old=actual

def test_datetime_axis_and_all_unknown_new_security():
    old=pd.DataFrame({'A':[0.,np.nan]},index=pd.to_datetime(['2026-11-20','2026-11-23']))
    new=pd.DataFrame({'A':[2.,4.],'B':[np.nan,np.nan]},index=pd.to_datetime(['2026-11-23','2026-11-24']))
    pd.testing.assert_frame_equal(merge(old,new),old.combine_first(new))


def test_execution_requires_new_real_bar_but_keeps_financial_scopes():
    node=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
              if isinstance(n,ast.FunctionDef) and n.name=='_execution_needs_observed_bars')
    ns={};exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),ns)
    needed=ns['_execution_needs_observed_bars']
    mask=pd.DataFrame({'OLD':[True,False]},index=pd.to_datetime(['2022-11-18','2026-11-23']))
    args=('daily_checkpoint:momentum_common',mask,pd.Timestamp('2026-11-21'),pd.Timestamp('2026-11-23'))
    assert not needed(['momentum_common'],*args)
    assert needed(['stock_fundamental_raw'],*args)
    assert needed(['momentum_common'],'ths_aggregate',*args[1:])
    mask.iloc[-1,0]=True  # 真实行即使价格未知也不能跳过。
    assert needed(['momentum_common'],*args)
