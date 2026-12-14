"""长期股票生产范围必须在计算前生效，且保留未选历史与缓存。"""
from pathlib import Path
import ast
import json
import sys
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import duckdb
import pytest

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE))
from 因子热缓存管理 import (
    load_factor_production_scope, update_factor_cache_manifest,
    IndependentFactorState,
)


def extract(path, name, **env):
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = {'pd':pd, 'Path':Path, **env}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


def scope():
    return dict(schema_version=1, mode='existing_stocks', history_before='2026-11-24',
                authorization=['只需要股票做因子'], stock_codes=['000001.SZ'], factor_ids=['sample'])


def test_missing_config_keeps_original_contract_and_bad_config_does_not_expand(tmp_path):
    assert load_factor_production_scope(tmp_path) is None
    p=tmp_path/'_state/factor_production_scope.json';p.parent.mkdir()
    p.write_text(json.dumps(scope()),encoding='utf-8')
    assert load_factor_production_scope(tmp_path)['stock_codes']==['000001.SZ']
    for bad in [{**scope(),'stock_codes':[]},{**scope(),'stock_codes':['000001.SZ','000001.SZ']},
                {**scope(),'mode':'all_market'},{**scope(),'authorization':[]}]:
        p.write_text(json.dumps(bad),encoding='utf-8')
        with pytest.raises(ValueError):load_factor_production_scope(tmp_path)


def test_market_view_excludes_etfs_indices_and_new_stocks_before_calculation(tmp_path):
    p=tmp_path/'bars.parquet'
    pd.DataFrame({'htsc_code':['000001.SZ','000002.SZ','159001.SZ','000001.SH','881001.THS'],
                  'time':pd.to_datetime(['2026-11-24']*5),'close':[10.]*5}).to_parquet(p)
    build=extract(HERE/'ZXW策略技术因子生成.py','_market_daily_view_sql')
    with duckdb.connect() as con:
        con.execute(build('bars',[str(p)],allowed_codes={'000001.SZ'}))
        assert con.execute('select htsc_code from bars').fetchall()==[('000001.SZ',)]
    with pytest.raises(ValueError):build('bars',[str(p)],allowed_codes=set())


def write_factor(tmp_path,rows):
    p=tmp_path/'factor=sample/year=2026/month=11/merged.parquet';p.parent.mkdir(parents=True,exist_ok=True)
    frame=pd.DataFrame(rows,columns=['htsc_code','time','value']);frame.time=pd.to_datetime(frame.time)
    frame.to_parquet(p,index=False)
    return p


def test_stock_scope_coverage_does_not_expect_historical_etf_rows(tmp_path):
    p=write_factor(tmp_path,[('000001.SZ','2026-11-23',1),('159001.SZ','2026-11-23',2),
                            ('000001.SZ','2026-11-24',3)])
    before=p.read_bytes()
    report=update_factor_cache_manifest(factor_base_dir=tmp_path,target_date='2026-11-24',
        factor_ids={'sample'},state_dir=tmp_path/'_state',state_files=(),production_scope=scope())
    d=json.loads(report.read_text(encoding='utf-8'))
    assert d['status']=='complete' and d['production_scope']['mode']=='existing_stocks'
    assert d['recent_coverage_issues']==[] and p.read_bytes()==before


def test_etf_latest_date_cannot_cover_missing_stock_target_date(tmp_path):
    write_factor(tmp_path,[('000001.SZ','2026-11-23',1),('159001.SZ','2026-11-24',2)])
    report=update_factor_cache_manifest(factor_base_dir=tmp_path,target_date='2026-11-24',
        factor_ids={'sample'},state_dir=tmp_path/'_state',state_files=(),production_scope=scope())
    d=json.loads(report.read_text(encoding='utf-8'))
    assert d['status']=='incomplete' and d['factors']['sample']=='2026-11-23'


def test_cache_commit_updates_selected_stock_and_retains_inactive_etf(tmp_path):
    store=IndependentFactorState(tmp_path,'sample','v1')
    store.stage('000001.SZ','2026-11-23',{'n':1});store.stage('159001.SZ','2026-11-23',{'n':5})
    assert store.commit('2026-11-23',batch_complete=True)
    resumed=IndependentFactorState(tmp_path,'sample','v1')
    resumed.stage('000001.SZ','2026-11-24',{'n':2})
    assert resumed.commit('2026-11-24',batch_complete=True,expected_codes={'000001.SZ'})
    after=IndependentFactorState(tmp_path,'sample','v1')
    assert after.rows['159001.SZ']=={'last_dt':'2026-11-23','payload':{'n':5}}
    assert after.rows['000001.SZ']['last_dt']=='2026-11-24'


def test_momentum_scope_keeps_incremental_start_instead_of_full_history():
    fn=extract(HERE/'ZXW策略技术因子生成.py','_run_stock_momentum_updates')
    calls=[]
    result=fn(builders={'stock_momentum_5d':('out',lambda **kw:calls.append(kw))},
        explicit_bundles=None,target_factors=None,target_codes=None,stock_codes={'000001.SZ','000002.SZ'},
        production_codes=['000001.SZ'],repair_start=None,default_start='2010-01-01',
        end_date='2026-11-24',incremental_start=lambda *args:'2026-11-24')
    assert result=={'stock_momentum_5d'}
    assert calls==[dict(start_date='2026-11-24',end_date='2026-11-24',target_codes=['000001.SZ'])]


def test_interrupted_pure_outputs_recover_cache_without_rewriting_history(tmp_path):
    p=tmp_path/'independent/RSI_test/latest.parquet';p.parent.mkdir(parents=True)
    table=pa.table({'x':[1]}).replace_schema_metadata({b'zxw_state':json.dumps({'asof_date':'2026-11-23'}).encode()})
    pq.write_table(table,p)
    plan=pd.DataFrame([dict(indicator='RSI',factor_id='RSI_test',status='up_to_date',
        last_dt=pd.Timestamp('2026-11-24'),save_start=pd.NaT,save_end=pd.NaT,reason='latest')])
    fn=extract(HERE/'纯技术面因子/将所有的技术面进行使用.py','_recover_uncommitted_pure_plans')
    out=fn(plan,tmp_path,pd.Timestamp('2026-11-24'))
    assert out.iloc[0].status=='stale'
    assert out.iloc[0].save_start==pd.Timestamp('2026-11-24')
    assert out.iloc[0].last_dt==pd.Timestamp('2026-11-24')
    assert plan.iloc[0].status=='up_to_date'
