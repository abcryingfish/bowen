"""断点恢复真实新进程、原子性及范围测试；只写pytest临时目录。"""
import ast
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from 因子热缓存管理 import (FactorResumeJournal, IndependentFactorState,
    resume_input_digest, run_resumable_factor_batch, freeze_factor_payload)

ROOT = Path(__file__).resolve().parents[1]


def stores_at(root, names=('a', 'b')):
    stores = {key: IndependentFactorState(root, key, 'v1', namespace='test') for key in names}
    for store in stores.values():
        if not store.rows:
            store.stage('A', '2026-11-24', {'value': 1, 'unknown': None})
            store.commit('2026-11-24', batch_complete=True)
        store.resume_context = {'state_dir': str(root), 'target_date': '2026-11-25',
                                'scope': {'codes': ['A'], 'fields': list(names)}}
    return stores


def result_frame():
    return pd.DataFrame({'A': [0., np.nan]}, index=pd.to_datetime(['2026-11-24', '2026-11-25']))


def test_new_process_resumes_a_and_only_computes_unfinished_b(tmp_path):
    script = tmp_path / 'worker.py'
    script.write_text('''
import os,sys
from pathlib import Path
sys.path.append(sys.argv[1])
from test_factor_process_resume import stores_at,result_frame,run_resumable_factor_batch
root=Path(sys.argv[2]); phase=sys.argv[3]
stores=stores_at(root)
outputs={}
for name in ['a','b']:
    if name=='b' and phase=='first': os._exit(27)
    store=stores[name]
    def calculate():
        with (root/(name+'.calls')).open('a') as stream:stream.write('calculated\\n')
        store.stage('A','2026-11-25',{'value':2,'unknown':None})
        return {'factor_dfs':{name:result_frame()},'factor_name_map':{'中文':name}}
    outputs[name]=run_resumable_factor_batch({name:store},name,['A'],{'input':result_frame()},calculate)
for name,store in stores.items():
    assert store.pending['A']['payload']['value']==2
    outputs[name]['factor_dfs'][name].to_parquet(root/(name+'.output.parquet'))
    store.commit('2026-11-25',batch_complete=True)
''', encoding='utf-8')
    args = [sys.executable, str(script), str(ROOT/'ZXW因子'), str(tmp_path)]
    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    first = subprocess.run([*args, 'first'], capture_output=True, env=env)
    assert first.returncode == 27, first.stderr.decode('utf-8', errors='replace')
    assert not (tmp_path/'a.output.parquet').exists()
    assert stores_at(tmp_path)['a'].rows['A']['last_dt'] == '2026-11-24'
    second = subprocess.run([*args, 'second'], capture_output=True, env=env)
    assert second.returncode == 0, second.stderr.decode('utf-8', errors='replace')
    for name in ['a', 'b']:
        assert (tmp_path/(name+'.calls')).read_text().count('calculated') == 1
        pd.testing.assert_frame_equal(pd.read_parquet(tmp_path/(name+'.output.parquet')), result_frame())
        assert stores_at(tmp_path)[name].rows['A']['last_dt'] == '2026-11-25'


def test_restart_during_partial_official_commit_restores_remaining_state(tmp_path):
    stores = stores_at(tmp_path)
    journal = FactorResumeJournal(tmp_path, 'group', context={'day': '2026-11-25'})
    for store in stores.values(): store.stage('A', '2026-11-25', {'value': 2, 'unknown': None})
    journal.save('batch', 'input', {'factor_dfs': {'a': result_frame(), 'b': result_frame()}}, stores=stores, codes=['A'])
    stores['a'].commit('2026-11-25', batch_complete=True)
    restored = stores_at(tmp_path)
    result = journal.load('batch', 'input', stores=restored)
    assert result is not None
    assert restored['a'].pending == {}
    assert restored['b'].pending['A']['last_dt'] == '2026-11-25'


def test_mismatched_seed_refuses_whole_batch_without_partial_restore(tmp_path):
    stores = stores_at(tmp_path)
    journal = FactorResumeJournal(tmp_path, 'group', context={})
    for store in stores.values(): store.stage('A', '2026-11-25', {'value': 2})
    journal.save('batch', 'input', {'result': 1}, stores=stores, codes=['A'])
    restored = stores_at(tmp_path)
    restored['b'].rows['A'] = {'last_dt': '2026-11-24', 'payload': {'value': 99}}
    assert journal.load('batch', 'input', stores=restored) is None
    assert all(not store.pending for store in restored.values())


def test_consumed_input_only_month_append_does_not_invalidate(tmp_path):
    month = tmp_path/'month.parquet'
    old = pd.DataFrame({'date': pd.to_datetime(['2026-11-24', '2026-11-25']), 'close': [1., 2.]})
    old.to_parquet(month)
    def consumed():
        frame = pd.read_parquet(month)
        return frame[frame.date <= pd.Timestamp('2026-11-25')]
    journal = FactorResumeJournal(tmp_path, 'prices', context={'target': '2026-11-25'})
    digest = resume_input_digest(consumed())
    journal.save('batch', digest, {'x': result_frame()})
    pd.concat([old, pd.DataFrame({'date': [pd.Timestamp('2026-11-26')], 'close': [3.]})],
              ignore_index=True).to_parquet(month)
    assert journal.load('batch', resume_input_digest(consumed())) is not None
    changed = pd.read_parquet(month)
    changed.loc[1, 'close'] = 4.
    changed.to_parquet(month)
    assert journal.load('batch', resume_input_digest(consumed())) is None


@pytest.mark.parametrize('change', ['day', 'scope', 'version'])
def test_changed_run_context_cannot_reuse(tmp_path, change):
    context = {'day': '2026-11-25', 'scope': ['A'], 'version': 'v1'}
    journal = FactorResumeJournal(tmp_path, 'a', context=context)
    journal.save('slot', 'inputs', {'value': 1})
    context[change] = 'different'
    assert FactorResumeJournal(tmp_path, 'a', context=context).load('slot', 'inputs') is None


def test_corrupt_payload_is_rejected_and_retry_storage_is_bounded(tmp_path):
    journal = FactorResumeJournal(tmp_path, 'a', context={})
    for i in range(12): journal.save('slot', 'inputs', {'value': i})
    with sqlite3.connect(journal.path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM batches').fetchone() == (1,)
        conn.execute("UPDATE batches SET payload=x'00'")
    with pytest.raises(ValueError, match='损坏'): journal.load('slot', 'inputs')
    assert len(list(journal.path.parent.iterdir())) == 1


def test_killed_mid_transaction_keeps_previous_complete_record(tmp_path):
    journal = FactorResumeJournal(tmp_path, 'atomic', context={})
    journal.save('slot', 'inputs', {'value': '上次完整结果'})
    child = subprocess.run([sys.executable, '-c',
        "import sqlite3,sys,os; c=sqlite3.connect(sys.argv[1]); c.execute('BEGIN IMMEDIATE'); "
        "c.execute(\"UPDATE batches SET payload=x'00'\"); os._exit(32)", str(journal.path)], capture_output=True)
    assert child.returncode == 32
    assert journal.load('slot', 'inputs') == {'value': '上次完整结果'}


def test_failure_cannot_mark_complete_or_publish_and_subset_disables_journal(tmp_path):
    stores = stores_at(tmp_path, ('a',))
    before = stores['a'].path.read_bytes()
    def fails():
        stores['a'].stage('A', '2026-11-25', {'value': 2})
        raise RuntimeError('模拟后续步骤失败')
    with pytest.raises(RuntimeError): run_resumable_factor_batch(stores, 'a', ['A'], {}, fails)
    assert not (tmp_path/'_resume/a/current.sqlite').exists()
    assert stores['a'].path.read_bytes() == before
    stores['a'].resume_context = None
    assert run_resumable_factor_batch(stores, 'a', ['A'], {}, lambda: 123) == 123
    assert not (tmp_path/'_resume/a/current.sqlite').exists()


def test_different_factor_subsets_share_no_state_and_keep_both_batches(tmp_path):
    stores = stores_at(tmp_path)
    for key in ['a', 'b']:
        def compute():
            stores[key].stage('A', '2026-11-25', {'value': key})
            return {'value': key}
        run_resumable_factor_batch({key: stores[key]}, 'module', ['A'], {}, compute)
    restored = stores_at(tmp_path)
    for key in ['a', 'b']:
        def forbidden(): raise AssertionError('不应重算')
        assert run_resumable_factor_batch({key: restored[key]}, 'module', ['A'], {}, forbidden) == {'value': key}
        assert restored[key].pending['A']['payload']['value'] == key


def test_payload_roundtrip_preserves_null_zero_dtype_and_chinese(tmp_path):
    journal = FactorResumeJournal(tmp_path, 'roundtrip', context={})
    frame = result_frame().astype(np.float32)
    frame.index.name = '日期'
    journal.save('x', 'x', {'factor_dfs': {'因子': frame}, 'meta': (None, 0, '中文')})
    restored = journal.load('x', 'x')
    pd.testing.assert_frame_equal(frame, restored['factor_dfs']['因子'])
    assert restored['meta'] == (None, 0, '中文')


@pytest.mark.parametrize('index', [pd.date_range('2026-11-24', periods=2), pd.RangeIndex(3,5),
                                  pd.Index([10,20], name='整数日期'), pd.Index(['早','晚'], name='时间')])
@pytest.mark.parametrize('dtype', ['float32', 'float64', 'int64', 'bool', 'Int64'])
def test_fast_frame_codec_preserves_axes_and_types(tmp_path, index, dtype):
    frame = pd.DataFrame({'A': [0, 1]}, dtype=dtype, index=index)
    journal = FactorResumeJournal(tmp_path, 'codec', context={})
    journal.save('slot', 'x', {'frame': frame})
    pd.testing.assert_frame_equal(frame, journal.load('slot', 'x')['frame'])


def test_missing_field_or_invalid_values_are_not_marked_done(tmp_path):
    stores = stores_at(tmp_path)
    journal = FactorResumeJournal(tmp_path, 'a', context={})
    with pytest.raises(ValueError, match='缺少'):
        journal.save('slot', 'x', {'factor_dfs': {'a': result_frame()}}, stores=stores, codes=['A'])
    frame = result_frame()
    frame.iloc[0,0] = np.inf
    with pytest.raises(ValueError, match='不完整'):
        journal.save('slot', 'x', {'factor_dfs': {'a': frame}})
    assert not journal.path.exists()


def test_daily_dispatcher_restores_results_and_state_without_builder(tmp_path):
    source = (ROOT/'ZXW因子/ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    nodes = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)
             and node.name in {'_compute_daily_checkpoint_bundle', '_compute_daily_checkpoint_bundle_uncached'}]
    stores = stores_at(tmp_path, ('wanted',))
    calls = []
    def builder(C, initial_states, final_states):
        calls.append(1)
        final_states['A'] = {'value': 2}
        return {'factor_dfs': {'wanted': C.copy()}, 'factor_name_map': {'测试': 'wanted'}}
    ns = dict(pd=pd, np=np, _daily_checkpoint_caches={'rsi': stores},
              build_rsi_factor_bundle=builder, freeze_factor_payload=freeze_factor_payload,
              run_resumable_factor_batch=run_resumable_factor_batch)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT/'ZXW因子/ZXW策略技术因子生成.py'), 'exec'), ns)
    frame = pd.DataFrame({'A': [2.]}, index=pd.to_datetime(['2026-11-25']))
    kwargs = dict(O=frame,H=frame,L=frame,C=frame,V=frame,target_factor_keys={'wanted'})
    expected = ns['_compute_daily_checkpoint_bundle']('rsi', **kwargs)
    restored = stores_at(tmp_path, ('wanted',))
    ns['_daily_checkpoint_caches'] = {'rsi': restored}
    actual = ns['_compute_daily_checkpoint_bundle']('rsi', **kwargs)
    assert calls == [1]
    assert restored['wanted'].pending['A']['payload']['value'] == 2
    pd.testing.assert_frame_equal(expected['factor_dfs']['wanted'], actual['factor_dfs']['wanted'])


def test_chip_actual_new_process_partial_resume(tmp_path):
    script = tmp_path/'chip_worker.py'
    script.write_text('''
import sys,os
from pathlib import Path
sys.path.append(sys.argv[1])
from test_chip_single_pass import runtime_state,seed_from_state,rt,chip,daily_chip,pd
root=Path(sys.argv[2]);phase=sys.argv[3];path=root/'chip.parquet'
states={code:runtime_state(code) for code in ['600000.SH','600001.SH']}
if not path.exists():chip._save_chip_state_cache({c:seed_from_state(s) for c,s in states.items()},str(path))
quotes=pd.DataFrame([dict(htsc_code=c,open=10.,high=10.2,low=9.7,last_price=10.1,pvolume=1e6) for c in states])
original=chip._compute_chouma_cost_series_with_state
def counted(*a,**kw):
    with (root/'kernel.calls').open('a') as f:f.write('call\\n')
    return original(*a,**kw)
chip._compute_chouma_cost_series_with_state=counted
result=daily_chip.prepare_canonical_chip_bundle('2026-11-16',quotes.iloc[:1] if phase=='first' else quotes,
    states,rt,state_path=path)
if phase=='first':os._exit(29)
assert result['run_info']['calculated_codes']==1
assert result['run_info']['reused_result_codes']==1
expected=rt.recompute_close_factors(states=states,quotes=quotes.to_dict('records'),trading_day='2026-11-16',include_components=True)
for key,frame in result['factor_dfs'].items():
    pd.testing.assert_frame_equal(frame,expected['factor_dfs'][key],check_exact=False,rtol=1e-12,atol=1e-10)
daily_chip.commit_canonical_chip_state(result['pending_state'])
''', encoding='utf-8')
    args = [sys.executable, str(script), str(ROOT/'ZXW因子'), str(tmp_path)]
    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    first = subprocess.run([*args, 'first'], capture_output=True, env=env)
    assert first.returncode == 29, first.stderr.decode('utf-8', errors='replace')
    before = hashlib.sha256((tmp_path/'chip.parquet').read_bytes()).hexdigest()
    second = subprocess.run([*args, 'second'], capture_output=True, env=env)
    assert second.returncode == 0, second.stderr.decode('utf-8', errors='replace')
    # 原日更内核只对A、B各运行一次；离线V6对照使用另一份实盘筹码实现。
    assert (tmp_path/'kernel.calls').read_text().count('call') == 2
    assert hashlib.sha256((tmp_path/'chip.parquet').read_bytes()).hexdigest() != before
    assert not list((tmp_path/'_resume/chip_single_pass').glob('candidate_*.parquet'))
    assert not (tmp_path/'_resume/chip_single_pass/current.json').exists()


def test_formal_v6_entry_resumes_batches_after_failure_and_month_append(tmp_path, monkeypatch):
    from test_chip_single_pass import runtime_state, seed_from_state, rt, chip, daily_chip
    states = {code: runtime_state(code) for code in ['600000.SH', '600001.SH']}
    path = tmp_path/'chip.parquet'
    chip._save_chip_state_cache({code: seed_from_state(state) for code,state in states.items()}, str(path))
    official_before = path.read_bytes()
    state_db = tmp_path/'state.sqlite'
    state_db.write_bytes(b'isolated frozen input')
    frozen = dict(formula_version=rt.FACTOR_FORMULA_VERSION, trading_day='2026-11-16',
                  evidence='live_qmt_query', records={code: {} for code in states}, errors={})
    state_db.with_name('quote_adjustment_2026-11-16.json').write_text(json.dumps(frozen), encoding='utf-8')
    folder = tmp_path/'daily/year=2026/month=11'
    folder.mkdir(parents=True)
    quotes = pd.DataFrame([dict(htsc_code=code,open=10.,high=10.2,low=9.7,close=10.1,volume=1e6,
                               time=pd.Timestamp('2026-11-16')) for code in states])
    quotes.to_parquet(folder/'merged.parquet', index=False)
    monkeypatch.setattr(rt, '_accepted_close_replay', lambda *args: None)
    monkeypatch.setattr(rt, 'find_close_preopen_state', lambda *args: state_db)
    monkeypatch.setattr(rt, 'load_runtime_states', lambda *args: states)
    monkeypatch.setattr(rt, 'bind_effective_adjustments', lambda *args: None)
    monkeypatch.setattr(rt, 'verify_bound_adjustments', lambda *a, **kw: {'source_files': {}})
    original = rt.recompute_close_factors
    completed = []
    def first(**kwargs):
        code = kwargs['quotes'][0]['htsc_code']
        if code == '600001.SH': raise RuntimeError('模拟第二批失败')
        result = original(**kwargs)
        completed.append(code)
        return result
    monkeypatch.setattr(rt, 'recompute_close_factors', first)
    args = dict(daily_dir=tmp_path/'daily', state_db=state_db, adjustment_data_root=tmp_path,
                verify_saved_snapshot=False, batch_size=1, chip_state_path=path, allowed_codes=list(states))
    with pytest.raises(RuntimeError, match='第二批失败'): rt.load_close_factor_bundle('2026-11-16', **args)
    assert path.read_bytes() == official_before
    pd.concat([quotes, quotes.assign(time=pd.Timestamp('2026-11-17'))]).to_parquet(folder/'merged.parquet', index=False)
    def resumed(**kwargs):
        code = kwargs['quotes'][0]['htsc_code']
        assert code == '600001.SH', '已完成第一批不应重算'
        completed.append(code)
        return original(**kwargs)
    monkeypatch.setattr(rt, 'recompute_close_factors', resumed)
    result = rt.load_close_factor_bundle('2026-11-16', **args)
    assert completed == ['600000.SH', '600001.SH']
    assert result['provenance']['resumed_batches'] == 1
    assert result['provenance']['chip_calculation']['calculated_codes'] == 0
    assert path.read_bytes() == official_before
    expected = original(states=states, quotes=quotes.rename(columns={'close':'last_price','volume':'pvolume'}).to_dict('records'),
        trading_day='2026-11-16', include_components=True)
    for key, frame in result['factor_dfs'].items():
        pd.testing.assert_frame_equal(frame, expected['factor_dfs'][key], check_exact=False, rtol=1e-12, atol=1e-10)


def test_chip_crash_after_replace_is_idempotent(tmp_path):
    from test_chip_single_pass import runtime_state, seed_from_state, rt, chip, daily_chip
    states = {'600000.SH': runtime_state()}
    path = tmp_path/'latest.parquet'
    chip._save_chip_state_cache({code: seed_from_state(state) for code, state in states.items()}, str(path))
    quote = pd.DataFrame([dict(htsc_code='600000.SH', open=10., high=10.2, low=9.7, last_price=10.1, pvolume=1e6)])
    first = daily_chip.prepare_canonical_chip_bundle('2026-11-16', quote, states, rt, state_path=path)
    receipt = first['pending_state']
    os.replace(receipt['candidate'], path)
    before = path.read_bytes()
    daily_chip.commit_canonical_chip_state(receipt)
    assert path.read_bytes() == before
    assert not Path(receipt['resume_file']).exists()


def test_chip_failed_next_slot_preserves_last_complete_candidate(tmp_path, monkeypatch):
    from test_chip_single_pass import runtime_state, seed_from_state, rt, chip, daily_chip
    states = {code: runtime_state(code) for code in ['600000.SH', '600001.SH']}
    path = tmp_path/'latest.parquet'
    chip._save_chip_state_cache({code: seed_from_state(state) for code, state in states.items()}, str(path))
    quotes = pd.DataFrame([dict(htsc_code=code, open=10., high=10.2, low=9.7, last_price=10.1, pvolume=1e6)
                           for code in states])
    first = daily_chip.prepare_canonical_chip_bundle('2026-11-16', quotes.iloc[:1], states, rt, state_path=path)
    manifest = Path(first['pending_state']['resume_file'])
    before = manifest.read_bytes()
    def failed(*a, **kw): raise RuntimeError('第二批写入失败')
    with monkeypatch.context() as patch:
        patch.setattr(chip, 'build_chip_structure_factor_bundle', failed)
        with pytest.raises(RuntimeError, match='第二批写入失败'):
            daily_chip.prepare_canonical_chip_bundle('2026-11-16', quotes, states, rt, state_path=path)
    assert manifest.read_bytes() == before
    assert Path(first['pending_state']['candidate']).is_file()
    resumed = daily_chip.prepare_canonical_chip_bundle('2026-11-16', quotes, states, rt, state_path=path)
    assert resumed['run_info']['calculated_codes'] == 1
    assert resumed['run_info']['reused_result_codes'] == 1
    assert len(list(manifest.parent.glob('candidate_*.parquet'))) <= 2


def test_financial_event_result_and_state_resume_without_rebuilding(tmp_path):
    from 因子热缓存管理 import compute_financial_event_checkpoint
    stores = stores_at(tmp_path, ('a',))
    tables = [pd.DataFrame({'htsc_code': ['A'], 'report_date': ['2026-09-30'],
                           'announce_date': ['2026-11-24'], 'profit': [np.nan]})]
    calls = []
    def builder(table, *, factor_keys):
        calls.append(1)
        return {'a': pd.DataFrame({'htsc_code': ['A'], 'effective_date': [pd.Timestamp('2026-11-24')], 'value': [np.nan]})}
    expected = compute_financial_event_checkpoint(builder, tables, {'a'}, stores, target_date='2026-11-25')
    restored = stores_at(tmp_path, ('a',))
    actual = compute_financial_event_checkpoint(builder, tables, {'a'}, restored, target_date='2026-11-25')
    assert calls == [1]
    pd.testing.assert_frame_equal(expected['a'], actual['a'])
    assert restored['a'].pending['A']['payload']['quarter_events'] == [['2026-11-24', None]]


def test_composite_dispatcher_restores_states_and_lossless_results(tmp_path):
    source = (ROOT/'ZXW因子/ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)
                and n.name == '_compute_composite_checkpoint')
    stores = stores_at(tmp_path, ('hold',))
    stores['hold'].rows['A']['payload'] = {'possible_remaining': [0, 2]}
    calls = []
    def builder(*, C, hold_final_states, **kwargs):
        calls.append(1)
        hold_final_states['hold'] = {'A': [0, 1]}
        return {'factor_dfs': {'hold': C.copy()}, 'factor_name_map': {'延续': 'hold'}}
    ns = dict(pd=pd, run_resumable_factor_batch=run_resumable_factor_batch,
              _total_buy_hold_caches=stores, build_total_buy_signal_bundle=builder)
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'composite', 'exec'), ns)
    frame = pd.DataFrame({'A': [0.]}, index=pd.to_datetime(['2026-11-25']))
    kwargs = dict(O=frame,H=frame,L=frame,C=frame,V=frame,valid_bar=frame.notna(),dependencies={'source': frame})
    expected = ns['_compute_composite_checkpoint']('total_buy_signal', **kwargs)
    restored = stores_at(tmp_path, ('hold',))
    restored['hold'].rows['A']['payload'] = {'possible_remaining': [0, 2]}
    ns['_total_buy_hold_caches'] = restored
    actual = ns['_compute_composite_checkpoint']('total_buy_signal', **kwargs)
    assert calls == [1]
    pd.testing.assert_frame_equal(expected['factor_dfs']['hold'], actual['factor_dfs']['hold'])
    assert restored['hold'].pending['A']['payload']['possible_remaining'] == [0, 1]
