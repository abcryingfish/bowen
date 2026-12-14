import ast
from pathlib import Path
import os
import time
import uuid
import numpy as np
import pandas as pd
import polars as pl


def test_pure_repair_is_bounded_but_cross_sectional_pool_is_complete():
    source=Path(__file__).with_name('ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    tree=ast.parse(source)
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_split_execution_batches_by_codes')
    namespace={}
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<batch planner>','exec'),namespace)
    codes=[f'{i:06d}.SZ' for i in range(501)]
    plans=[dict(bundles=['pure_technical'],codes=codes,target_keys=['ADX_value']),
           dict(bundles=['stock_growth_normalized'],codes=codes,target_keys=['growth_style_score'])]
    result=namespace[node.name](plans,batch_size=200)
    pure=[p for p in result if p['bundles']==['pure_technical']]
    assert [len(p['codes']) for p in pure]==[200,200,101]
    assert [c for p in pure for c in p['codes']]==codes
    assert result[-1]==plans[-1]
    stream=next(n for n in tree.body if isinstance(n,ast.Assign)
                and any(isinstance(t,ast.Name) and t.id=='_STREAMED_BUNDLE_KEYS' for t in n.targets))
    assert 'pure_technical' in ast.literal_eval(stream.value)


def test_stream_skips_absent_bar_but_preserves_observed_null_and_zero(tmp_path):
    source=Path(__file__).with_name('ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    tree=ast.parse(source)
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_stream_write_factor_frame_parts')
    namespace=dict(pd=pd,np=np,pl=pl,os=os,time=time,uuid=uuid,_sanitize_factor_dir_name=lambda key:key)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<stream writer>','exec'),namespace)
    days=pd.to_datetime(['2026-05-06','2026-05-07'])
    values=pd.DataFrame({'A':[np.nan,0.],'B':[1.,np.nan]},index=days)
    observed=pd.DataFrame({'A':[True,True],'B':[False,True]},index=days)
    rows=namespace[node.name](factor_key='test',factor_frame=values,base_dir=str(tmp_path),
                              start_dt=days[0],end_dt=days[-1],observed_bar=observed)
    result=pd.read_parquet(next(tmp_path.rglob('*.parquet')))
    assert rows==3
    assert set(zip(result.htsc_code,result.time))=={('A',days[0]),('A',days[1]),('B',days[1])}
    assert result.value.isna().sum()==2
    assert result.query('htsc_code=="A"').iloc[1].value==0.
