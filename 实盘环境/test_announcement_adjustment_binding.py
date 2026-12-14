# -*- coding: utf-8 -*-
"""公告修正须同时用于本地核验与QMT盘前认证，保留原始事件证据。"""
from datetime import date, datetime, timedelta
from pathlib import Path
import hashlib
import sys
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import polars as pl
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / '实盘环境/实时因子'))
import realtime_factor_core as rt


def fixture_data(root):
    raw = pd.DataFrame({'htsc_code': ['000796.SZ', '002647.SZ'],
        'time': [pd.Timestamp(day, tz='Asia/Shanghai').value // 1_000_000 for day in ['2023-12-20', '2025-03-13']],
        'dr': [2.0, 2.020338]})
    target = root / 'stock_adj_daily_raw/year=2023/month=12/merged.parquet'
    target.parent.mkdir(parents=True)
    raw.to_parquet(target, index=False)
    folder = root / 'stock_adj_daily'
    folder.mkdir()
    pl.DataFrame({'htsc_code': ['000796.SZ', '002647.SZ'],
        'begin_date': [date(2023, 12, 20), date(2025, 3, 13)],
        'xdy': [4.08 / 3.93, 5.96 / 5.25]}).write_parquet(folder / 'adj_factor_segments.parquet')
    return raw


def states_for(day):
    prior = str((pd.Timestamp(day) - pd.Timedelta(days=1)).date())
    return {code: rt.CodeRuntimeState(code, prior, [], *(np.zeros(0) for _ in range(5)), 100000.)
            for code in ['000796.SZ', '002647.SZ', '600000.SH']}


def test_local_raw_correction_is_not_misreported_as_segment_conflict(tmp_path):
    fixture_data(tmp_path)
    evidence = rt.read_effective_adjustments(['000796.SZ', '002647.SZ', '600000.SH'], '2026-11-18', data_root=tmp_path)
    assert evidence['errors'] == {}
    assert evidence['records']['000796.SZ']['factor'] == 4.08 / 3.93
    assert evidence['records']['002647.SZ']['factor'] == 5.96 / 5.25
    assert evidence['records']['600000.SH']['factor'] == 1.
    assert evidence['records']['000796.SZ']['vendor_events'] == [['2023-12-20', 2.0]]
    assert evidence['records']['000796.SZ']['announcement_corrections'][0]['source_sha256']


def test_restart_keeps_frozen_today_event_ahead_of_local_daily(tmp_path):
    raw = fixture_data(tmp_path)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = states_for(day)
    local = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    rt.bind_effective_adjustments(states, local, history_verified=True)
    def provider(code):
        if code == '600000.SH':
            return pd.DataFrame({'time': [pd.Timestamp(day, tz='Asia/Shanghai').value // 1_000_000], 'dr': [1.01]})
        return raw.loc[raw.htsc_code.eq(code), ['time', 'dr']]
    db = tmp_path / 'isolated/state.sqlite'
    frozen = rt.capture_live_adjustments(db, states, day, provider=provider, data_root=tmp_path)
    assert not frozen['errors']
    snapshot = db.with_name(f'quote_adjustment_{day}.json')
    before = snapshot.read_bytes()
    again = rt.capture_live_adjustments(db, states, day, provider=lambda _: pytest.fail('不得重取冻结事件'), data_root=tmp_path)
    assert again['records'] == frozen['records'] and snapshot.read_bytes() == before
    assert states['600000.SH'].quote_adj_factor == 1.01
    # 没有真实冻结证据时不能放行；历史指纹不符也不能放行。
    with pytest.raises(ValueError, match='冲突'):
        rt.verify_bound_adjustments(states, day, data_root=tmp_path)
    states['600000.SH'].history_adj_source_hash = 'changed'
    with pytest.raises(ValueError, match='冲突'):
        rt.verify_bound_adjustments(states, day, data_root=tmp_path, frozen_evidence=frozen)


def test_frozen_today_event_rejects_conflicting_local_event(tmp_path):
    raw = fixture_data(tmp_path)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = states_for(day)
    local = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    rt.bind_effective_adjustments(states, local, history_verified=True)
    frozen = dict(local, evidence='live_qmt_query', formula_version=rt.FACTOR_FORMULA_VERSION)
    frozen['records'] = dict(local['records'])
    frozen['records']['600000.SH'] = rt._adjustment_record('600000.SH', day, [[day, 1.01]])
    rt.bind_effective_adjustments(states, frozen)
    raw_path = tmp_path / 'stock_adj_daily_raw/year=2023/month=12/merged.parquet'
    pd.concat([raw, pd.DataFrame({'htsc_code': ['600000.SH'], 'time': [pd.Timestamp(day, tz='Asia/Shanghai').value // 1_000_000], 'dr': [1.02]})]).to_parquet(raw_path, index=False)
    segments = tmp_path / 'stock_adj_daily/adj_factor_segments.parquet'
    pd.concat([pd.read_parquet(segments), pd.DataFrame({'htsc_code': ['600000.SH'], 'begin_date': [pd.Timestamp(day)], 'xdy': [1.02]})]).to_parquet(segments,index=False)
    with pytest.raises(ValueError, match='冲突'):
        rt.verify_bound_adjustments(states, day, data_root=tmp_path, frozen_evidence=frozen)


def test_live_provider_and_local_use_same_policy_and_freeze_evidence(tmp_path):
    raw = fixture_data(tmp_path)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = states_for(day)
    local = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    rt.bind_effective_adjustments(states, local, history_verified=True)
    provider = lambda code: raw.loc[raw.htsc_code.eq(code), ['time', 'dr']]
    state_db = tmp_path / 'isolated/state.sqlite'
    result = rt.capture_live_adjustments(state_db, states, day, provider=provider, data_root=tmp_path)
    assert result['errors'] == {}
    assert result['records']['002647.SZ']['vendor_events'][0][1] == 2.020338
    assert states['002647.SZ'].quote_adj_factor == 5.96 / 5.25
    snapshot = state_db.with_name(f'quote_adjustment_{day}.json')
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    again = rt.capture_live_adjustments(state_db, states, day, provider=lambda _: pytest.fail('重复冻结不能再次请求'), data_root=tmp_path)
    assert again['records'] == result['records']
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == digest


def test_unapproved_new_revision_only_blocks_affected_stock(tmp_path):
    raw = fixture_data(tmp_path)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = states_for(day)
    local = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    rt.bind_effective_adjustments(states, local, history_verified=True)
    raw.loc[raw.htsc_code.eq('000796.SZ'), 'dr'] = 1.5
    result = rt.capture_live_adjustments(tmp_path / 'isolated/state.sqlite', states, day,
        provider=lambda code: raw.loc[raw.htsc_code.eq(code), ['time', 'dr']], data_root=tmp_path)
    assert set(result['errors']) == {'000796.SZ'}
    assert '新的来源冲突' in result['errors']['000796.SZ']
    assert np.isnan(states['000796.SZ'].quote_adj_factor)
    assert states['002647.SZ'].quote_adj_factor == 5.96 / 5.25


def test_old_state_must_not_be_certified_without_preparation(tmp_path):
    raw = fixture_data(tmp_path)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = states_for(day)
    for code, state in states.items():
        state.history_adj_source_hash = 'old-unverified-history'
    result = rt.capture_live_adjustments(tmp_path / 'isolated/state.sqlite', states, day,
        provider=lambda code: raw.loc[raw.htsc_code.eq(code), ['time', 'dr']], data_root=tmp_path)
    assert set(result['errors']) == set(states)
    assert all(np.isnan(s.quote_adj_factor) for s in states.values())
