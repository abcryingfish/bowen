"""缺状态新股、历史缺口与正常种子必须使用独立读取范围。"""
import ast
from pathlib import Path
import numpy as np
import pandas as pd
from 纯技术面因子.AMA import _ama_state_usable,build_ama_factor_matrices_with_state,load_ama_state_cache,commit_ama_state_cache

source=Path(__file__).parent/'纯技术面因子/将所有的技术面进行使用.py'
node=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
          if isinstance(n,ast.FunctionDef) and n.name=='_ama_independent_read_batches')
ns=dict(pd=pd,np=np,_ama_state_usable=_ama_state_usable)
exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),ns)
plan_batches=ns['_ama_independent_read_batches']

def test_one_missing_state_does_not_expand_mature_code_read(tmp_path):
    dates=pd.bdate_range('2024-01-02',periods=500)
    close=pd.DataFrame({'OLD':100+np.arange(500)*.1+np.sin(np.arange(500)/9)},index=dates)
    cache=tmp_path/'state.parquet'
    build_ama_factor_matrices_with_state(close.iloc[:-1],state_cache_path=cache)
    commit_ama_state_cache(cache)
    states=load_ama_state_cache(cache)
    plan=pd.DataFrame([dict(indicator='AMA',status='stale',last_dt=dates[-2],missing_codes=('NEW',))])
    batches=plan_batches(plan,['OLD','NEW'],states,'2010-01-01',200)
    old=next(p for p in batches if 'OLD' in p['codes']);new=next(p for p in batches if 'NEW' in p['codes'])
    assert old['mode']=='state_incremental' and old['read_start']==states['OLD']['tail_dates'][0]
    assert new['read_start']==pd.Timestamp('2010-01-01') and new['codes']==['NEW']
    actual=build_ama_factor_matrices_with_state(close.loc[old['read_start']:],state_cache_path=cache)
    expected=build_ama_factor_matrices_with_state(close,state_cache_path=tmp_path/'cold.parquet')
    for key in expected:
        np.testing.assert_allclose(actual[key].iloc[-1],expected[key].iloc[-1],atol=1e-12)
    plan.loc[0,'last_dt']=dates[-10]
    replay=plan_batches(plan,['OLD'],states,'2010-01-01',200)[0]
    assert replay['mode']=='history_replay' and replay['replay']

def test_same_day_mature_tail_remains_usable(tmp_path):
    close=pd.DataFrame({'A':np.linspace(10,50,150)},index=pd.bdate_range('2025-01-01',periods=150))
    cache=tmp_path/'cache.parquet'
    build_ama_factor_matrices_with_state(close,state_cache_path=cache);commit_ama_state_cache(cache)
    states=load_ama_state_cache(cache)
    plan=pd.DataFrame([dict(indicator='AMA',status='stale',last_dt=close.index[-1],missing_codes=())])
    batch=plan_batches(plan,['A'],states,'2010-01-01',200)[0]
    assert batch['mode']=='state_incremental' and not batch['replay']
