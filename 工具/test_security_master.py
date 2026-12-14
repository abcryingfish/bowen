"""证券清单的分类、范围、原子发布及日更接入；全部使用临时目录/伪接口。"""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import polars as pl
import pytest


@pytest.fixture
def catalog():
    spec = importlib.util.spec_from_file_location('security_catalog_test', Path(__file__).with_name('更新证券清单.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture_lists():
    return {'沪深A股': ['000001.SZ', '000002.SZ'],
            '沪深京A股': ['000001.SZ', '000002.SZ', '920001.BJ'],
            '沪深指数': ['000001.SH'], '沪深ETF': ['510300.SH']}


def fixture_frame(catalog):
    return catalog.build_rows(fixture_lists(), {'881001.THS': '测试板块'}, {'000001.SZ': '已有股票'},
        {'000001.SZ', '000003.SZ'}, pl.DataFrame(), '2026-11-26T18:00:00+08:00')


def test_source_categories_do_not_expand_factor_or_download_scope(catalog):
    frame = fixture_frame(catalog)
    rows = {r['htsc_code']: r for r in frame.to_dicts()}
    assert rows['000001.SZ']['factor_request_eligible']
    assert rows['000002.SZ']['security_type'] == 'stock'
    assert rows['000002.SZ']['base_download_eligible']
    assert not rows['000002.SZ']['factor_approved']
    assert not rows['920001.BJ']['base_download_eligible']
    assert not rows['510300.SH']['factor_approved']
    assert rows['000003.SZ']['factor_approved']
    assert not rows['000003.SZ']['is_current']
    assert not rows['000003.SZ']['factor_request_eligible']


def test_classification_conflict_is_rejected(catalog):
    lists = fixture_lists()
    lists['沪深ETF'].append('000001.SZ')
    with pytest.raises(ValueError, match='交叉'):
        catalog.build_rows(lists, {'881001.THS': '测试'}, {}, set(), pl.DataFrame(), '2026-11-26T18:00:00')


def test_missing_security_retains_history_without_declaring_delisting(catalog):
    before = fixture_frame(catalog)
    lists = fixture_lists()
    for k in ['沪深A股', '沪深京A股']:
        lists[k].remove('000002.SZ')
        lists[k].append('000004.SZ')
    after = catalog.build_rows(lists, {'881001.THS': '测试'}, {}, {'000001.SZ'}, before, '2026-11-27T18:00:00+08:00')
    rows = {r['htsc_code']: r for r in after.to_dicts()}
    assert not rows['000002.SZ']['is_current']
    assert rows['000002.SZ']['last_seen_at'] == '2026-11-26T18:00:00+08:00'
    assert rows['000001.SZ']['first_seen_at'] == '2026-11-26T18:00:00+08:00'
    assert not rows['000004.SZ']['factor_approved']


@pytest.mark.parametrize('data', [{}, {'schema_version': 1, 'mode': 'existing_stocks', 'stock_codes': [], 'factor_ids': ['a']},
    {'schema_version': 1, 'mode': 'existing_stocks', 'stock_codes': ['000001.SZ'] * 2, 'factor_ids': ['a']}])
def test_invalid_approval_never_falls_back_to_full_pool(catalog, tmp_path, data):
    path = tmp_path/'scope.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError):
        catalog.read_scope(path)


def test_publish_is_readable_and_failed_commit_keeps_previous(catalog, tmp_path, monkeypatch):
    frame = fixture_frame(catalog)
    manifest = catalog.publish(tmp_path, frame, pl.DataFrame(), observed_at='2026-11-26T18:00:00+08:00',
        scope_sha256='fixture', sources={}, name_fallbacks=[])
    read, _ = catalog.read_latest(tmp_path)
    assert read.equals(frame)
    assert (tmp_path/manifest['csv']).read_bytes().startswith(b'\xef\xbb\xbf')
    original = (tmp_path/'latest.json').read_bytes()
    def fail_replace(*args):
        raise PermissionError('fixture locked')
    monkeypatch.setattr(catalog.os, 'replace', fail_replace)
    with pytest.raises(PermissionError):
        catalog.publish(tmp_path, frame, frame, observed_at='2026-11-27T18:00:00+08:00',
            scope_sha256='fixture', sources={}, name_fallbacks=[])
    assert (tmp_path/'latest.json').read_bytes() == original
    assert not list(tmp_path.glob('*.tmp'))


def test_main_fetches_metadata_only_and_keeps_approved_scope(catalog, tmp_path, monkeypatch):
    scope = tmp_path/'scope.json'
    scope.write_text(json.dumps({'schema_version': 1, 'mode': 'existing_stocks',
        'stock_codes': ['000001.SZ'], 'factor_ids': ['factor_a']}), encoding='utf-8')
    ths = tmp_path/'names.txt'
    ths.write_bytes('881001=测试板块\n'.encode('gb18030'))
    lists = fixture_lists()
    calls = []
    api = SimpleNamespace(download_sector_data=lambda: calls.append('sector_list'),
        get_sector_list=lambda: list(lists), get_stock_list_in_sector=lambda name: lists[name],
        get_instrument_detail=lambda code: {'InstrumentName': '测试名称'})
    monkeypatch.setitem(sys.modules, 'xtquant', SimpleNamespace(xtdata=api))
    monkeypatch.setattr(catalog, 'ROOT', tmp_path)
    monkeypatch.setattr(sys, 'argv', ['catalog', '--base-dir', str(tmp_path/'out'),
        '--scope-path', str(scope), '--ths-names', str(ths)])
    before = scope.read_bytes()
    catalog.main()
    assert calls == ['sector_list']
    assert scope.read_bytes() == before
    frame, manifest = catalog.read_latest(tmp_path/'out')
    assert manifest['factor_scope_path'] == str(scope)
    assert manifest['market_or_finance_downloaded'] is False
    assert frame['factor_approved'].sum() == 1


def test_empty_source_rejects_publication(catalog):
    lists = fixture_lists()
    lists['沪深A股'] = []
    api = SimpleNamespace(download_sector_data=lambda: None, get_sector_list=lambda: list(lists),
                          get_stock_list_in_sector=lambda name: lists[name])
    with pytest.raises(ValueError, match='为空'):
        catalog.fetch_qmt_lists(api)


def test_corrupt_snapshot_is_rejected(catalog, tmp_path):
    manifest = catalog.publish(tmp_path, fixture_frame(catalog), pl.DataFrame(),
        observed_at='2026-11-26T18:00:00+08:00', scope_sha256='fixture', sources={}, name_fallbacks=[])
    (tmp_path/manifest['parquet']).write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='不完整'):
        catalog.read_latest(tmp_path)
