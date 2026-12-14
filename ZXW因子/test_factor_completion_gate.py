"""防止局部股票已更新时把缺少非个股结果的全批误记为完成。"""
import ast
from pathlib import Path
from datetime import datetime

import pandas as pd

import pytest


def load_gate():
    path=Path(__file__).with_name('ZXW策略技术因子生成.py')
    nodes=[n for n in ast.parse(path.read_text(encoding='utf-8-sig')).body
           if isinstance(n,ast.FunctionDef) and n.name in
           {'_stage_batch_watermark','_commit_staged_batch_watermark'}]
    writes=[]
    def writer(base,payload):
        writes.append((base,dict(payload)))
        return Path(base)/'watermark.json'
    ns={'Path':Path,'_pending_batch_watermarks':{},'_write_batch_watermark_atomic':writer,
        '_batch_watermark_path':lambda base:Path(base)/'watermark.json'}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),ns)
    return ns,writes


@pytest.mark.parametrize('patch',[
    {'status':'incomplete'},
    {'recent_coverage_issues':[{'factor_id':'mac_total','issue':'code_coverage_drop'}]},
    {'incomplete_factors':['mac_total']},
    {'factor_count':879},
    {'asof_date':'2026-11-13'},
])
def test_partial_coverage_cannot_advance_complete_watermark(patch):
    ns,writes=load_gate()
    payload={'status':'complete','last_complete_date':'2026-11-16','factor_count':880}
    ns['_stage_batch_watermark']('library',payload)
    assert not writes
    manifest={'status':'complete','asof_date':'2026-11-16','factor_count':880,
              'recent_coverage_issues':[],'incomplete_factors':[],**patch}
    with pytest.raises(RuntimeError):ns['_commit_staged_batch_watermark']('library',manifest)
    assert not writes
    assert ns['_pending_batch_watermarks']['library']==payload


def test_verified_full_coverage_publishes_once():
    ns,writes=load_gate()
    payload={'status':'complete','last_complete_date':'2026-11-16','factor_count':880}
    ns['_stage_batch_watermark']('library',payload)
    manifest={'status':'complete','asof_date':'2026-11-16','factor_count':880,
              'recent_coverage_issues':[],'incomplete_factors':[]}
    ns['_commit_staged_batch_watermark']('library',manifest)
    assert writes==[('library',payload)]
    assert not ns['_pending_batch_watermarks']
    with pytest.raises(RuntimeError):ns['_commit_staged_batch_watermark']('library',manifest)


@pytest.mark.parametrize('scoped', [False, True])
def test_resume_compacts_previous_target_parts_only_in_managed_full_scope(tmp_path, scoped):
    path=Path(__file__).with_name('ZXW策略技术因子生成.py')
    node=next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
              if isinstance(n,ast.FunctionDef) and n.name=='_finalize_factor_batch')
    for field,month in [('selected','11'),('excluded','11'),('old_only','10')]:
        folder=tmp_path/f'factor={field}/year=2026/month={month}'
        folder.mkdir(parents=True);(folder/'part_previous.parquet').touch()
    calls=[]
    ns={'pd':pd,'Path':Path,'datetime':datetime,'SCOPED_RUN':scoped,'REPAIR_MODE':False,
        'V2_PEAK_VALLEY_SIGNAL_FACTOR_ID':'v2','_sanitize_factor_dir_name':lambda name:name,
        '_batch_watermark_path':lambda base:Path(base)/'watermark.json'}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),ns)
    ns['_finalize_factor_batch'](base_dir=str(tmp_path),factor_dfs_dict={},factor_name_map_dict={},
        target_date=pd.Timestamp('2026-11-24'),all_market_codes={'000001.SZ'},ths_codes=set(),
        ths_only_factor_keys=set(),managed_factor_name_map={'selected':'selected','old_only':'old_only'},
        compact_func=lambda **kw:calls.append(kw),
        watermark_writer=lambda *args:tmp_path/'watermark.json',
        factor_last_date_loader=lambda base:{'selected':'2026-11-24','old_only':'2026-11-24'})
    assert [c['factor'] for c in calls] == ([] if scoped else ['selected'])
    if calls:assert calls[0]['year']==2026 and calls[0]['month']==11
