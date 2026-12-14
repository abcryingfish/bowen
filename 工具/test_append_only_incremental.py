"""只使用临时分区和伪接口验证逐证券增量；不连接行情源或生产库。"""
from datetime import date, datetime, timedelta
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import polars as pl
import pytest


@lru_cache(None)
def module(name):
    path = Path(__file__).with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('append_only_' + name, path)
    obj = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = obj
    spec.loader.exec_module(obj)
    return obj


@pytest.mark.parametrize('name,minute', [('获得股票日频数据', False), ('获得股票分钟级数据', True)])
def test_per_security_plan_uses_own_last_bar(name, minute):
    m = module(name)
    end = datetime(2026, 11, 26, 15) if minute else datetime(2026, 11, 26)
    step = timedelta(minutes=1) if minute else timedelta(days=1)
    latest = {'000001.SZ': end, '000002.SZ': end - step * 2}
    plan, stats = m.build_download_plan(list(latest) + ['000003.SZ'], latest, datetime(2026, 11, 1), end)
    assert plan[end - step] == ['000002.SZ']
    assert plan[datetime(2026, 11, 1)] == ['000003.SZ']
    assert all('000001.SZ' not in codes for codes in plan.values())
    assert stats == {'up_to_date': 1, 'incremental': 1, 'full_new': 1}


def test_etf_plan_does_not_skip_lagging_security():
    m = module('获得ETF日频数据')
    plan = m.build_download_plan(['510300.SH', '510500.SH'],
        {'510300.SH': datetime(2026, 11, 26), '510500.SH': datetime(2026, 11, 24)},
        datetime(2010, 1, 1), datetime(2026, 11, 26))
    assert plan == {datetime(2026, 11, 25): ['510500.SH']}


@pytest.mark.parametrize('name', ['获得股票日频数据', '获得ETF日频数据', '获得指数日频数据', '获得股票分钟级数据', '获得股票日频换手率'])
def test_append_keeps_old_null_and_does_not_fill_internal_gap(name):
    m = module(name)
    old = pl.DataFrame({'htsc_code': ['000001.SZ', '000001.SZ'],
        'time': [datetime(2026, 11, 23), datetime(2026, 11, 25)], 'close': [1., None]})
    new = pl.DataFrame({'htsc_code': ['000001.SZ'] * 4 + ['000002.SZ'],
        'time': [datetime(2026, 11, day) for day in [23, 24, 25, 26, 24]],
        'close': [8., 9., 10., 11., 12.]})
    out = m.append_daily_rows(old, new).sort(['htsc_code', 'time'])
    assert out['close'].to_list() == [1., None, 11., 12.]
    assert out.height == 4
    assert m.append_daily_rows(out, new).sort(['htsc_code', 'time']).equals(out)


@pytest.mark.parametrize('name', ['获得股票日频数据', '获得指数日频数据'])
def test_stock_scan_ignores_metadata_and_detects_corrupt_history(tmp_path, name):
    m = module(name)
    meta = tmp_path / '_meta'
    meta.mkdir()
    pl.DataFrame({'metadata': ['no time column']}).write_parquet(meta / 'universe.parquet')
    folder = tmp_path / 'year=2026/month=11'
    folder.mkdir(parents=True)
    path = folder / 'merged.parquet'
    pl.DataFrame({'htsc_code': ['000001.SZ'], 'time': [datetime(2026, 11, 25)]}).write_parquet(path)
    assert m.scan_latest_downloaded_times(str(tmp_path)) == {'000001.SZ': datetime(2026, 11, 25)}
    path.write_bytes(b'not parquet')
    with pytest.raises(RuntimeError, match='水位读取失败'):
        m.scan_latest_downloaded_times(str(tmp_path))


def test_company_requests_each_table_from_its_own_date(monkeypatch, tmp_path):
    m = module('qmt公司数据获取')
    monkeypatch.setattr(sys, 'argv', ['qmt', '--tables', 'Income,Capital', '--end', '2026-11-26',
        '--no-derive-valuation', '--base-dir', str(tmp_path), '--sleep-sec', '0'])
    args = m.parse_args()
    monkeypatch.setattr(m, 'resolve_codes', lambda *a: ['000001.SZ', '000002.SZ'])
    monkeypatch.setattr(m, 'load_xtquant_name', lambda code: 'fixture')
    watermarks = {'Income': {'000001.SZ': datetime(2026, 9, 30), '000002.SZ': datetime(2026, 6, 30)},
                  'Capital': {'000001.SZ': datetime(2026, 11, 25), '000002.SZ': datetime(2026, 11, 26)}}
    monkeypatch.setattr(m, 'scan_latest_report_dates', lambda root, table: watermarks[table])
    requests = []
    monkeypatch.setattr(m, 'fetch_batch_tables', lambda codes, tables, start, end, names:
        requests.append((tuple(codes), tuple(tables), start)) or {})
    m.run_download(args)
    assert set(requests) == {
        (('000001.SZ',), ('Income',), datetime(2026, 10, 1)),
        (('000002.SZ',), ('Income',), datetime(2026, 7, 1)),
        (('000001.SZ',), ('Capital',), datetime(2026, 11, 26))}


def test_company_up_to_date_factor_stage_does_not_use_undefined_derive_dates(monkeypatch):
    m = module('qmt公司数据获取')
    monkeypatch.setattr(m, 'scan_latest_daily_factor_times', lambda *a: {'000001.SZ': datetime(2026, 11, 26)})
    args = SimpleNamespace(probe_factor_tables=False, base_dir='unused', overlap_days=0, derive_valuation=True)
    m.run_daily_factor_download(args, ['factor_metrics'], ['000001.SZ'], {}, datetime(2010, 1, 1), datetime(2026, 11, 26))


@pytest.mark.parametrize('column', ['time', 'report_date'])
def test_company_append_preserves_prior_date_and_null(column):
    m = module('qmt公司数据获取')
    old = pl.DataFrame({'htsc_code': ['000001.SZ'], column: [datetime(2026, 11, 25)], 'value': [None]}, schema_overrides={'value': pl.Float64})
    new = pl.DataFrame({'htsc_code': ['000001.SZ'] * 2, column: [datetime(2026, 11, 25), datetime(2026, 11, 26)], 'value': [100., 200.]})
    assert m.append_partition_rows(old, new, column)['value'].to_list() == [None, 200.]


def test_valuation_read_filters_per_security_before_calculation(tmp_path):
    m = module('qmt公司数据获取')
    p = tmp_path / 'year=2026/month=11/merged.parquet'
    p.parent.mkdir(parents=True)
    pl.DataFrame({'htsc_code': ['000001.SZ', '000001.SZ', '000002.SZ', '000002.SZ'],
        'time': [datetime(2026, 11, d) for d in [25, 26, 25, 26]], 'close': [1., 2., 3., 4.]}).write_parquet(p)
    frame = m._load_daily_frame(str(tmp_path), datetime(2010, 1, 1), datetime(2026, 11, 26),
        latest_map={'000001.SZ': datetime(2026, 11, 25), '000002.SZ': datetime(2026, 11, 24)})
    assert sorted(zip(frame.htsc_code, frame.time.dt.day)) == [('000001.SZ', 26), ('000002.SZ', 25), ('000002.SZ', 26)]


def test_adjustment_append_preserves_old_daily_and_wide_nulls(tmp_path):
    m = module('qmt获得股票日频复权因子')
    daily = tmp_path / 'adj_factor_daily/year=2026/month=11/merged.parquet'
    wide = tmp_path / 'wide_xdy/year=2026/month=11/merged.parquet'
    daily.parent.mkdir(parents=True)
    wide.parent.mkdir(parents=True)
    pl.DataFrame({'htsc_code': ['000001.SZ'], 'time': [date(2026, 11, 25)], 'adj_factor': [None]}, schema_overrides={'adj_factor': pl.Float64}).write_parquet(daily)
    pl.DataFrame({'htsc_code': ['000001.SZ'], '2026/11/25': [None]}, schema_overrides={'2026/11/25': pl.Float64}).write_parquet(wide)
    m.write_monthly_adj_factor_daily_frames({(2026, 11): pl.DataFrame({'htsc_code': ['000001.SZ'] * 2,
        'time': [date(2026, 11, 25), date(2026, 11, 26)], 'adj_factor': [2., 3.]})}, base_dir=str(tmp_path), append_only=True)
    m.write_monthly_xdy_wide_frames({(2026, 11): pl.DataFrame({'htsc_code': ['000001.SZ'],
        '2026/11/25': [2.], '2026/11/26': [3.]})}, base_dir=str(tmp_path), append_only=True)
    assert pl.read_parquet(daily).sort('time')['adj_factor'].to_list() == [None, 3.]
    assert pl.read_parquet(wide)['2026/11/25'].item() is None
    assert pl.read_parquet(wide)['2026/11/26'].item() == 3.


def test_adjustment_query_progress_is_per_security_and_excludes_failed_codes(monkeypatch, tmp_path):
    m = module('qmt获得股票日频复权因子')
    args = SimpleNamespace(raw_base_dir=str(tmp_path/'raw'), final_base_dir=str(tmp_path/'final'),
        adj_end='2026-11-26', default_start='2010-01-01', codes='000001.SZ,000002.SZ', sector_name='',
        max_codes=0, convert_only=False, no_incremental=False, raw_only=True, overlap_days=0, sleep_sec=0)
    monkeypatch.setattr(m, 'parse_args', lambda: args)
    monkeypatch.setattr(m, 'resolve_codes', lambda *a: ['000001.SZ', '000002.SZ'])
    monkeypatch.setattr(m, 'scan_raw_latest_event_dates', lambda *a: {'000001.SZ': datetime(2026, 6, 30)})
    monkeypatch.setattr(m, 'scan_processed_dates', lambda *a: {'000001.SZ': datetime(2026, 11, 25), '000002.SZ': datetime(2026, 11, 24)})
    requests = []
    def fetch(codes, start, end, sleep, *, completed_codes):
        requests.append((codes, start))
        completed_codes.update(code for code in codes if code == '000001.SZ')
        return pd.DataFrame()
    monkeypatch.setattr(m, 'fetch_qmt_divid_factors', fetch)
    with pytest.raises(RuntimeError, match='复权查询失败 1 只'):
        m.main()
    assert requests == [(['000002.SZ'], datetime(2026, 11, 25)), (['000001.SZ'], datetime(2026, 11, 26))]
    cursor = json.loads((tmp_path/'raw/_meta/incremental_checked_until.json').read_text(encoding='utf-8'))
    assert cursor['checked_until'] == {'000001.SZ': '2026-11-26'}


def test_legacy_overlap_is_rejected_before_fetch():
    m = module('qmt公司数据获取')
    with pytest.raises(ValueError, match='必须为0'):
        m.build_download_plan(['000001.SZ'], {}, datetime(2010, 1, 1), datetime(2026, 11, 26), 7)


def test_adjustment_failed_query_keeps_all_layers_at_previous_date(monkeypatch, tmp_path):
    m = module('qmt获得股票日频复权因子')
    raw_root, final_root = tmp_path/'raw', tmp_path/'final'
    raw = pd.DataFrame({'htsc_code': ['000001.SZ', '000002.SZ'],
        'event_date': [datetime(2026, 11, 20)] * 2, 'dr': [1.2, 1.3]})
    touched = set(m.save_raw_partitioned_parquet(raw, str(raw_root)))
    m.rebuild_raw_merged_parquets(str(raw_root), touched)
    m.write_final_outputs_from_raw(str(raw_root), str(final_root), date(2026, 11, 25))
    args = SimpleNamespace(raw_base_dir=str(raw_root), final_base_dir=str(final_root),
        adj_end='2026-11-26', default_start='2010-01-01', codes='', sector_name='', max_codes=0,
        convert_only=False, no_incremental=False, raw_only=False, overlap_days=0, sleep_sec=0)
    monkeypatch.setattr(m, 'parse_args', lambda: args)
    monkeypatch.setattr(m, 'resolve_codes', lambda *a: ['000001.SZ', '000002.SZ'])
    requests = []
    def fetch(codes, start, end, sleep, *, completed_codes):
        requests.append((codes, start))
        completed_codes.update(set(codes) & {'000001.SZ'})
        return pd.DataFrame()
    monkeypatch.setattr(m, 'fetch_qmt_divid_factors', fetch)
    with pytest.raises(RuntimeError, match='000002.SZ'):
        m.main()
    assert m.scan_processed_dates(str(final_root)) == {
        '000001.SZ': datetime(2026, 11, 26), '000002.SZ': datetime(2026, 11, 25)}
    seg = m.load_segments_for_codes(str(final_root)).to_dicts()
    assert {r['htsc_code']: r['end_date'] for r in seg} == {
        '000001.SZ': date(2026, 11, 26), '000002.SZ': date(2026, 11, 25)}
    with pytest.raises(RuntimeError, match='000002.SZ'):
        m.main()
    assert requests[-1] == (['000002.SZ'], datetime(2026, 11, 26))


def test_adjustment_empty_events_cursor_skips_repeated_download(monkeypatch, tmp_path):
    m = module('qmt获得股票日频复权因子')
    args = SimpleNamespace(raw_base_dir=str(tmp_path/'raw'), final_base_dir=str(tmp_path/'final'),
        adj_end='2026-11-26', default_start='2010-01-01', codes='000001.SZ', sector_name='',
        max_codes=0, convert_only=False, no_incremental=False, raw_only=False, overlap_days=0, sleep_sec=0)
    monkeypatch.setattr(m, 'parse_args', lambda: args)
    monkeypatch.setattr(m, 'resolve_codes', lambda *a: ['000001.SZ'])
    requests = []
    def fetch(codes, start, end, sleep, *, completed_codes):
        requests.append(start)
        completed_codes.update(codes)
        return pd.DataFrame()
    monkeypatch.setattr(m, 'fetch_qmt_divid_factors', fetch)
    m.main()
    m.main()
    assert requests == [datetime(2010, 1, 1)]
    assert m.load_raw_events(args.raw_base_dir).is_empty()
    assert not list(tmp_path.rglob('*.parquet'))


def test_adjustment_append_segments_keeps_old_multipliers_and_unselected_codes(tmp_path):
    m = module('qmt获得股票日频复权因子')
    path = tmp_path / m.ADJ_SEGMENTS_PARQUET_NAME
    pl.DataFrame({'htsc_code': ['000001.SZ', '000002.SZ'],
        'begin_date': [date(2026, 11, 1)] * 2, 'end_date': [date(2026, 11, 25)] * 2,
        'xdy': [1.2, None]}, schema_overrides={'xdy': pl.Float64}).write_parquet(path)
    new = pl.DataFrame({'htsc_code': ['000001.SZ'] * 2,
        'begin_date': [date(2026, 11, 1), date(2026, 11, 26)],
        'end_date': [date(2026, 11, 25), date(2026, 11, 27)], 'xdy': [9., 1.5]})
    m.merge_and_write_adj_segments_parquet(new, str(tmp_path), segment_end_cap=date(2026, 11, 27), append_only=True)
    out = pl.read_parquet(path).sort(['htsc_code', 'begin_date'])
    assert out['xdy'].to_list() == [1.2, 1.5, None]
    assert out['end_date'].to_list() == [date(2026, 11, 25), date(2026, 11, 27), date(2026, 11, 25)]


@pytest.mark.parametrize('name,fetch,normalizer', [
    ('获得股票日频数据', 'fetch_batch_with_retry', '_normalize_xtquant_daily_dataframe'),
    ('获得ETF日频数据', 'fetch_batch_after_download', 'normalize_xtquant_etf_daily_dataframe'),
    ('获得指数日频数据', 'fetch_index_kline_with_retry', 'normalize_xtquant_index_daily_dataframe'),
])
def test_daily_fetch_excludes_out_of_range_source_rows(monkeypatch, name, fetch, normalizer):
    m = module(name)
    raw = pd.DataFrame({'htsc_code': ['000001.SZ'] * 3,
        'time': [datetime(2026, 10, 30), datetime(2026, 11, 26), datetime(2026, 11, 27)],
        'close': [1., 2., 3.]})
    monkeypatch.setattr(m, 'xtdata', SimpleNamespace(download_history_data2=lambda **kw: None,
        get_market_data_ex=lambda **kw: {'000001.SZ': raw}))
    monkeypatch.setattr(m, normalizer, lambda frame, code: frame)
    if name == '获得股票日频数据':
        monkeypatch.setattr(m, '_fetch_qmt_batch_with_timeout',
                            lambda codes, start, end, timeout: m._fetch_qmt_daily_batch(codes, start, end))
    codes = '000001.SZ' if name == '获得指数日频数据' else ['000001.SZ']
    out = getattr(m, fetch)(codes, datetime(2026, 11, 26), datetime(2026, 11, 26, 23, 59))
    assert out['close'].tolist() == [2.]


def test_stock_qmt_timeout_can_kill_blocked_worker(monkeypatch, tmp_path):
    m = module('获得股票日频数据')
    worker = tmp_path / 'blocked.py'
    worker.write_text('import time\ntime.sleep(30)\n', encoding='utf-8')
    monkeypatch.setattr(m, '__file__', str(worker))
    with pytest.raises(TimeoutError, match='批次超时'):
        m._fetch_qmt_batch_with_timeout(['000001.SZ'], datetime(2026, 12, 3), datetime(2026, 12, 3), 1)


def test_stock_daily_timeout_preserves_other_batches(monkeypatch, tmp_path):
    m = module('获得股票日频数据')
    codes = ['000001.SZ', '000002.SZ']
    target = datetime(2026, 12, 3)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(m, 'BATCH_SIZE', 1)
    monkeypatch.setattr(m, 'REQUEST_SLEEP_SECONDS', 0)
    monkeypatch.setattr(m, 'parse_args', lambda: SimpleNamespace(
        base_dir=str(tmp_path), sector_name='test', default_start='2010-01-01', end='2026-12-03'))
    monkeypatch.setattr(m, 'load_xtquant_sector_universe', lambda _: codes)
    monkeypatch.setattr(m, 'build_universe_df', lambda _: pd.DataFrame())
    monkeypatch.setattr(m, 'scan_latest_downloaded_times',
                        lambda _: {code: target - timedelta(days=1) for code in codes})
    monkeypatch.setattr(m, 'export_stock_universe', lambda **kw: None)

    calls = []

    def fetch(batch, start, end, timeout):
        calls.append((batch, start.date(), end.date(), timeout))
        if batch == codes[:1]:
            raise TimeoutError('QMT 股票日线批次超时')
        return pd.DataFrame({'htsc_code': batch, 'time': [target], 'close': [2.]})

    monkeypatch.setattr(m, '_fetch_qmt_batch_with_timeout', fetch)
    assert m.main() == 1
    assert calls == [([code], target.date(), target.date(), 90) for code in codes]
    report, = tmp_path.glob('failed_batches_*.txt')
    assert '000001.SZ' in report.read_text(encoding='utf-8')
    assert '000002.SZ' not in report.read_text(encoding='utf-8')
    result = pl.read_parquet(tmp_path / 'year=2026/month=12/merged.parquet')
    assert result['htsc_code'].to_list() == ['000002.SZ']


def test_company_new_observations_respect_date_and_security_range():
    m = module('qmt公司数据获取')
    frame = pd.DataFrame({'htsc_code': ['000001.SZ'] * 3 + ['000002.SZ'],
        'time': [datetime(2026, 11, d) for d in [25, 26, 27, 26]]})
    out = m.filter_new_observations(frame, {}, 'time', start=datetime(2026, 11, 26),
        end=datetime(2026, 11, 26), codes=['000001.SZ'])
    assert out.index.tolist() == [1]


def test_turnover_read_filters_per_security_before_calculation(tmp_path):
    m = module('获得股票日频换手率')
    daily = tmp_path/'daily/year=2026/month=11/merged.parquet'
    capital = tmp_path/'company/table=Capital/year=2026/month=11/merged.parquet'
    daily.parent.mkdir(parents=True)
    capital.parent.mkdir(parents=True)
    pl.DataFrame({'htsc_code': ['000001.SZ', '000002.SZ'] * 2,
        'time': [datetime(2026, 11, d) for d in [25, 25, 26, 26]],
        **{col: [1.] * 4 for col in ['open', 'high', 'low', 'close', 'volume', 'value']}}).write_parquet(daily)
    pl.DataFrame({'htsc_code': ['000001.SZ'], 'report_date': [datetime(2026, 11, 1)],
        'announce_date': [datetime(2026, 11, 1)], 'total_capital': [100.],
        'circulating_capital': [90.], 'freeFloatCapital': [80.]}).write_parquet(capital)
    frame, _ = m.load_source_frames(str(tmp_path/'daily'), str(tmp_path/'company'),
        '2010-01-01', '2026-11-26', [], latest_map={'000001.SZ': datetime(2026, 11, 25)})
    assert sorted(zip(frame.htsc_code, frame.time.dt.day)) == [('000001.SZ', 26), ('000002.SZ', 25), ('000002.SZ', 26)]


@pytest.mark.parametrize('name', ['获得股票日频数据', '获得ETF日频数据', '获得指数日频数据', '获得股票分钟级数据', '获得股票日频换手率'])
def test_partition_merge_keeps_old_values_and_nulls_on_disk(name, tmp_path):
    m = module(name)
    minute = name == '获得股票分钟级数据'
    folder = tmp_path/'year=2026/month=11'
    if minute:
        folder /= 'day=26'
    folder.mkdir(parents=True)
    before = datetime(2026, 11, 26, 9, 31) if minute else datetime(2026, 11, 25)
    after = before + (timedelta(minutes=1) if minute else timedelta(days=1))
    old = pl.DataFrame({'htsc_code': ['000001.SZ', '000002.SZ'], 'time': [before] * 2,
        'close': [1.1, None]}, schema_overrides={'close': pl.Float64})
    new = pl.DataFrame({'htsc_code': ['000001.SZ', '000002.SZ', '000001.SZ'],
        'time': [before, before, after], 'close': [99., 88., 2.2]})
    old.write_parquet(folder/'merged.parquet')
    new.write_parquet(folder/'new.parquet')
    touched = {(2026, 11, 26)} if minute else {(2026, 11)}
    m.rebuild_merged_parquets(str(tmp_path), touched)
    result = pl.read_parquet(folder/'merged.parquet').sort(['time', 'htsc_code'])
    assert result['close'].to_list() == [1.1, None, 2.2]
    assert not (folder/'new.parquet').exists()


def test_raw_adjustment_merge_keeps_old_event_and_ignores_internal_gap(tmp_path):
    m = module('qmt获得股票日频复权因子')
    old = pd.DataFrame({'htsc_code': ['000001.SZ'] * 2,
        'event_date': [datetime(2026, 11, d) for d in [23, 25]], 'dr': [1.1, 1.2]})
    m.rebuild_raw_merged_parquets(str(tmp_path), set(m.save_raw_partitioned_parquet(old, str(tmp_path))))
    new = pd.DataFrame({'htsc_code': ['000001.SZ'] * 4,
        'event_date': [datetime(2026, 11, d) for d in [23, 24, 25, 26]], 'dr': [8., 9., 10., 1.3]})
    m.rebuild_raw_merged_parquets(str(tmp_path), set(m.save_raw_partitioned_parquet(new, str(tmp_path))))
    out = m.load_raw_events(str(tmp_path)).sort('event_date')
    assert out['dr'].to_list() == [1.1, 1.2, 1.3]


def test_minute_fetch_ignores_source_bars_outside_requested_window(monkeypatch):
    m = module('获得股票分钟级数据')
    monkeypatch.setattr(m, 'download_xtquant_history', lambda *a: None)
    monkeypatch.setattr(m, 'read_xtquant_history', lambda *a, **kw: pl.DataFrame({
        'time': [datetime(2026, 11, 26, 9, i) for i in [31, 32, 33]], 'close': [1., 2., 3.]}))
    out = m.fetch_codes_with_retry(['000001.SZ'], datetime(2026, 11, 26, 9, 32), datetime(2026, 11, 26, 9, 32))
    assert out['close'].to_list() == [2.]


def test_latest_valuation_does_not_recompute_statement_history(monkeypatch):
    m = module('qmt公司数据获取')
    monkeypatch.setattr(m, '_existing_table_paths', lambda *a: ['fixture.parquet'])
    monkeypatch.setattr(m, 'scan_latest_daily_factor_times', lambda *a: {'000001.SZ': datetime(2026, 11, 26)})
    monkeypatch.setattr(m, '_load_daily_frame', lambda *a, **kw: pd.DataFrame())
    def unexpected(*a, **kw):
        pytest.fail('没有新日K时不应读取/重算财报历史')
    monkeypatch.setattr(m, '_load_table_frame', unexpected)
    monkeypatch.setattr(m, 'build_fundamental_valuation_frame', unexpected)
    m.run_fundamental_valuation_derivation(SimpleNamespace(base_dir='unused', daily_base_dir='unused'),
        datetime(2010, 1, 1), datetime(2026, 11, 26))
