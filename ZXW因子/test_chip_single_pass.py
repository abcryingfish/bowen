"""盘后筹码单次续算：仅使用临时文件，覆盖结果复用和失败提交边界。"""
import ast
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / '实盘环境/实时因子'))
import realtime_factor_core as rt
import 筹码结构因子 as chip
import 筹码日更增量 as daily_chip


def runtime_state(code='600000.SH'):
    dates = pd.bdate_range(end='2026-11-13', periods=1300)
    close = 10 + np.sin(np.arange(1300) / 20)
    return rt.CodeRuntimeState(
        htsc_code=code, state_date='2026-11-13', history_dates=dates.strftime('%Y-%m-%d').tolist(),
        open_history=close, high_history=close+.2, low_history=close-.2, close_history=close,
        volume_history=np.full(124, 1e6), float_shares=1e8,
        chip=np.ones(100), chip_base_low=9., chip_n_bins=100,
        recent_abs_concentration=np.linspace(10, 40, 1199), cum_high=12., cum_low=8.,
        prior_super_strong_no_concentration=np.array([0., 1., 0., 0.]),
        chip_origin_date='2021-11-22',
        quote_adj_factor=1., quote_adj_day='2026-11-16', quote_adj_source_hash='isolated_test')


def seed_from_state(state):
    return dict(last_dt=pd.Timestamp(state.state_date), chip=state.chip.copy(),
        base_low=state.chip_base_low, n_bins=state.chip_n_bins,
        cum_high=state.cum_high, cum_low=state.cum_low,
        abs_conc_tail=state.recent_abs_concentration.copy(),
        min_d=chip.CHOUMA_MIN_D, ac=chip.CHOUMA_AC,
        algorithm_version=chip.CHIP_STATE_ALGORITHM_VERSION,
        origin_date=state.chip_origin_date, invalid_since=state.chip_invalid_since)


@pytest.fixture
def case(tmp_path):
    states = {code: runtime_state(code) for code in ['600000.SH', '600001.SH', '600002.SH']}
    path = tmp_path / 'latest.parquet'
    chip._save_chip_state_cache({code: seed_from_state(state) for code,state in states.items()}, str(path))
    quotes = pd.DataFrame([dict(htsc_code=code, open=10., high=10.2, low=9.7,
                               last_price=10.1, pvolume=1e6) for code in list(states)[:2]])
    return states, path, quotes


def run(case, *, day='2026-11-16', pending=None):
    states, path, quotes = case
    return daily_chip.prepare_canonical_chip_bundle(
        day, quotes, states, rt, state_path=path, pending_receipt=pending)


def fail_if_called(*args, **kwargs):
    raise AssertionError('不应再次执行筹码计算')


def assert_equal(left, right):
    assert set(left) == set(right)
    for name in left:
        pd.testing.assert_frame_equal(left[name], right[name], check_exact=False, rtol=1e-12, atol=1e-10)


def test_one_call_feeds_all_components_and_keeps_official_state_unchanged(case, monkeypatch):
    states, path, quotes = case
    before = path.read_bytes()
    expected = rt.recompute_close_factors(states=states, quotes=quotes.to_dict('records'),
        trading_day='2026-11-16', include_components=True)
    original = chip._compute_chouma_cost_series_with_state
    counts = []
    def counted(*args, **kwargs):
        counts.append(len(args[0]))
        return original(*args, **kwargs)
    monkeypatch.setattr(chip, '_compute_chouma_cost_series_with_state', counted)
    prepared = run(case)
    assert counts == [1, 1]
    assert path.read_bytes() == before
    monkeypatch.setattr(rt, '_compute_selected_chip_outputs', fail_if_called)
    monkeypatch.setattr(rt, 'default_chip_provider_factory', fail_if_called)
    actual = rt.recompute_close_factors(states=states, quotes=quotes.to_dict('records'),
        trading_day='2026-11-16', include_components=True, chip_factor_dfs=prepared['factor_dfs'])
    assert_equal(actual['factor_dfs'], expected['factor_dfs'])
    assert counts == [1, 1]
    assert path.read_bytes() == before
    cached = chip._load_chip_state_cache(prepared['pending_state']['candidate'])
    assert cached['600002.SH']['last_dt'] == pd.Timestamp('2026-11-13')
    np.testing.assert_array_equal(cached['600002.SH']['chip'], states['600002.SH'].chip)


def test_same_day_before_and_after_commit_never_recalculates(case, monkeypatch):
    _, path, _ = case
    first = run(case)
    monkeypatch.setattr(chip, 'build_chip_structure_factor_bundle', fail_if_called)
    repeated = run(case, pending=first['pending_state'])
    assert_equal(first['factor_dfs'], repeated['factor_dfs'])
    assert repeated['pending_state'] == first['pending_state']
    daily_chip.commit_canonical_chip_state(first['pending_state'])
    committed = path.read_bytes()
    repeated = run(case)
    assert repeated['pending_state'] is None
    assert repeated['run_info']['calculated_codes'] == 0
    assert_equal(first['factor_dfs'], repeated['factor_dfs'])
    assert path.read_bytes() == committed


def test_partial_resume_calculates_only_unfinished_stock(case, monkeypatch):
    states, path, quotes = case
    first = run((states, path, quotes.iloc[:1]))
    original = chip._compute_chouma_cost_series_with_state
    count = []
    def counted(*args, **kwargs):
        count.append(len(args[0]))
        return original(*args, **kwargs)
    monkeypatch.setattr(chip, '_compute_chouma_cost_series_with_state', counted)
    second = run(case, pending=first['pending_state'])
    assert count == [1]
    assert second['run_info']['reused_result_codes'] == 1
    assert second['run_info']['calculated_codes'] == 1
    for name,frame in first['factor_dfs'].items():
        pd.testing.assert_frame_equal(frame, second['factor_dfs'][name].loc[:,frame.columns])


@pytest.mark.parametrize('problem', ['missing', 'version', 'date_gap', 'duplicate', 'broken_grid', 'empty_seed', 'missing_date'])
def test_bad_seed_fails_without_history_fallback(case, monkeypatch, problem):
    states, path, quotes = case
    frame = pd.read_parquet(path)
    if problem == 'missing':
        frame = frame.iloc[1:]
    elif problem == 'version':
        frame.loc[0,'algorithm_version'] = 'old'
    elif problem == 'date_gap':
        frame.loc[0,'last_dt'] = pd.Timestamp('2026-11-12')
    elif problem == 'duplicate':
        frame = pd.concat([frame, frame.iloc[:1]])
    elif problem == 'broken_grid':
        frame.loc[0,'n_bins'] = 100000
    elif problem == 'empty_seed':
        frame.loc[0,'n_bins'] = 0
        frame.loc[0,'origin_date'] = ''
    else:
        frame.loc[0,'last_dt'] = pd.NaT
    frame.to_parquet(path, index=False)
    before = path.read_bytes()
    monkeypatch.setattr(chip, 'build_chip_structure_factor_bundle', fail_if_called)
    with pytest.raises(ValueError):
        run(case)
    assert path.read_bytes() == before
    assert not list(path.parent.glob('.chip_daily_pending*'))


def test_missing_file_does_not_initialize(case, monkeypatch):
    states, path, quotes = case
    monkeypatch.setattr(chip, 'build_chip_structure_factor_bundle', fail_if_called)
    with pytest.raises(ValueError, match='缺少日更筹码缓存'):
        run((states, path.with_name('missing.parquet'), quotes))


def test_failed_calculation_or_failed_cache_write_cannot_publish(case, monkeypatch):
    _, path, _ = case
    before = path.read_bytes()
    original_path = chip.CHIP_STATE_CACHE_PATH
    with monkeypatch.context() as m:
        m.setattr(chip, 'build_chip_structure_factor_bundle', fail_if_called)
        with pytest.raises(AssertionError):
            run(case)
    assert path.read_bytes() == before
    assert chip.CHIP_STATE_CACHE_PATH == original_path
    assert not list(path.parent.glob('.chip_daily_pending*'))
    with monkeypatch.context() as m:
        m.setattr(chip, '_save_chip_state_cache', lambda *a, **kw: None)
        with pytest.raises(ValueError, match='未成功保存'):
            run(case)
    assert path.read_bytes() == before
    assert not list(path.parent.glob('.chip_daily_pending*'))


def test_same_day_changed_inputs_are_not_overwritten(case, monkeypatch):
    states, path, quotes = case
    first = run(case)
    before = path.read_bytes()
    quotes.loc[0,'last_price'] += .1
    monkeypatch.setattr(chip, 'build_chip_structure_factor_bundle', fail_if_called)
    with pytest.raises(ValueError, match='输入已改变'):
        run(case, pending=first['pending_state'])
    assert path.read_bytes() == before


def test_result_tail_write_failure_cannot_certify_new_state(case, monkeypatch):
    _, path, _ = case
    before = path.read_bytes()
    original = chip._save_chip_state_cache
    def save_without_results(new_states, *args, **kwargs):
        original({code:{key:value for key,value in state.items() if key != 'result_tail'}
                  for code,state in new_states.items()}, *args, **kwargs)
    monkeypatch.setattr(chip, '_save_chip_state_cache', save_without_results)
    with pytest.raises(ValueError, match='结果缓存不完整'):
        run(case)
    assert path.read_bytes() == before
    assert not list(path.parent.glob('.chip_daily_pending*'))


def test_multi_day_stages_continue_candidate_until_final_commit(case):
    states, path, quotes = case
    before = path.read_bytes()
    first = run(case)
    saved = chip._load_chip_state_cache(first['pending_state']['candidate'])
    next_states = copy.deepcopy(states)
    for code in quotes.htsc_code:
        state, cached = next_states[code], saved[code]
        state.state_date = '2026-11-16'
        state.quote_adj_day = '2026-11-17'
        state.chip = cached['chip'].copy()
        state.chip_n_bins = cached['n_bins']
        state.chip_base_low = cached['base_low']
        state.cum_high, state.cum_low = cached['cum_high'], cached['cum_low']
        state.recent_abs_concentration = cached['abs_conc_tail'][-1199:]
    second = run((next_states,path,quotes), day='2026-11-17', pending=first['pending_state'])
    assert path.read_bytes() == before
    assert second['pending_state']['source'] == str(path)
    assert second['pending_state']['source_sha256'] == first['pending_state']['source_sha256']
    daily_chip.commit_canonical_chip_state(second['pending_state'])
    assert not Path(first['pending_state']['candidate']).exists()
    final = chip._load_chip_state_cache(str(path))
    assert all(final[code]['last_dt'] == pd.Timestamp('2026-11-17') for code in quotes.htsc_code)
    assert final['600002.SH']['last_dt'] == pd.Timestamp('2026-11-13')


def test_unknown_state_keeps_nulls_without_reinitializing(case):
    states, path, quotes = case
    state = states['600000.SH']
    state.chip = np.array([], dtype=float)
    state.chip_n_bins = 0
    state.chip_invalid_since = '2026-11-12'
    chip._save_chip_state_cache({'600000.SH':seed_from_state(state)}, str(path))
    prepared = run(case)
    assert all(np.isnan(frame.at[pd.Timestamp('2026-11-16'),'600000.SH']) for frame in prepared['factor_dfs'].values())
    candidate = chip._load_chip_state_cache(prepared['pending_state']['candidate'])
    assert candidate['600000.SH']['invalid_since'] == '2026-11-12'
    assert candidate['600000.SH']['n_bins'] == 0


@pytest.mark.parametrize('problem', ['missing_field','wrong_date','missing_stock','infinity'])
def test_consumers_reject_incomplete_reused_outputs(case, problem):
    states, _, quotes = case
    factors = run(case)['factor_dfs']
    key = next(iter(factors))
    if problem == 'missing_field':
        factors.pop(key)
    elif problem == 'wrong_date':
        factors[key].index = pd.DatetimeIndex(['2026-11-17'])
    elif problem == 'missing_stock':
        factors[key] = factors[key].iloc[:,:1]
    else:
        factors[key].iloc[0,0] = np.inf
    with pytest.raises(ValueError, match='筹码结果'):
        rt.recompute_close_factors(states=states, quotes=quotes.to_dict('records'),
            trading_day='2026-11-16', include_components=True, chip_factor_dfs=factors)


def test_formal_entry_filters_scope_and_never_calls_legacy_chip(case, tmp_path, monkeypatch):
    states, path, quotes = case
    state_db = tmp_path / 'state.sqlite'
    state_db.write_bytes(b'isolated input placeholder')
    frozen = dict(formula_version=rt.FACTOR_FORMULA_VERSION, trading_day='2026-11-16',
                  evidence='live_qmt_query', records={code:{} for code in states}, errors={})
    state_db.with_name('quote_adjustment_2026-11-16.json').write_text(json.dumps(frozen),encoding='utf-8')
    folder = tmp_path / 'daily/year=2026/month=11'
    folder.mkdir(parents=True)
    daily = quotes.rename(columns={'last_price':'close','pvolume':'volume'}).assign(time=pd.Timestamp('2026-11-16'))
    daily.to_parquet(folder/'merged.parquet',index=False)
    monkeypatch.setattr(rt, '_accepted_close_replay', lambda *args: None)
    monkeypatch.setattr(rt, 'find_close_preopen_state', lambda *args: state_db)
    monkeypatch.setattr(rt, 'load_runtime_states', lambda *args: states)
    monkeypatch.setattr(rt, 'bind_effective_adjustments', lambda *args: None)
    monkeypatch.setattr(rt, 'verify_bound_adjustments', lambda *args, **kwargs: {'source_files':{}})
    monkeypatch.setattr(rt, '_compute_selected_chip_outputs', fail_if_called)
    monkeypatch.setattr(rt, 'default_chip_provider_factory', fail_if_called)
    monkeypatch.setattr(rt, 'verify_close_factor_snapshot', fail_if_called)
    result = rt.load_close_factor_bundle('2026-11-16', daily_dir=tmp_path/'daily',state_db=state_db,
        adjustment_data_root=tmp_path, verify_saved_snapshot=False, batch_size=1,
        chip_state_path=path, allowed_codes=['600000.SH'])
    assert result['provenance']['chip_calculation']['calculated_codes'] == 1
    assert all(list(frame.columns) == ['600000.SH'] for frame in result['factor_dfs'].values())
    saved = chip._load_chip_state_cache(result['pending_chip_state']['candidate'])
    assert saved['600001.SH']['last_dt'] == pd.Timestamp('2026-11-13')


def test_generator_passes_pending_seed_and_reuses_bundle_once():
    source = (ROOT/'ZXW因子/ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name == '_load_aligned_close_bundle')
    calls = []
    def load(day, **kwargs):
        calls.append((day,kwargs))
        return {'provenance':{}, 'pending_chip_state':{'target':day}}
    module = SimpleNamespace(load_close_factor_bundle=load)
    namespace = dict(pd=pd,Path=Path,sys=SimpleNamespace(modules={'_zxw_after_close_realtime_core':module}),
        SCOPED_RUN=False,_daily_checkpoint_source_contract={'verified':True},
        FACTOR_LIBRARY_BASE_DIR='isolated',PRODUCTION_SCOPE={'stock_codes':['600000.SH']})
    exec(compile(ast.Module(body=[node],type_ignores=[]),'generator','exec'),namespace)
    one = namespace['_load_aligned_close_bundle']('2026-11-16')
    assert namespace['_load_aligned_close_bundle']('2026-11-16') is one
    namespace['_load_aligned_close_bundle']('2026-11-17')
    assert len(calls) == 2
    assert calls[0][1]['verify_saved_snapshot'] is False
    assert calls[0][1]['allowed_codes'] == ['600000.SH']
    assert calls[1][1]['chip_pending_receipt'] == {'target':'2026-11-16'}
