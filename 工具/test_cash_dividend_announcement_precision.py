# -*- coding: utf-8 -*-
"""普通现金公告保持中间小数、跨入口一致，并拒绝条款变化后沿用旧覆盖值。"""
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import sys

import numpy as np
import pandas as pd
import polars as pl
import pytest

import qmt获得股票日频复权因子 as adj

sys.path.append(str(Path(__file__).resolve().parents[1] / '实盘环境/实时因子'))
import realtime_factor_core as rt


@pytest.fixture
def cash_policy(tmp_path, monkeypatch):
    records = []
    for day, price, cash, reference in [('2020-07-17', '2.04', '0.005', '2.035'),
                                         ('2021-07-16', '1.73', '0.003', '1.727')]:
        records.append(dict(htsc_code='000882.SZ', effective_date=day,
            reference_kind='cash_dividend_theoretical_unrounded', previous_close=price,
            cash_dividend_per_share=cash, calculated_reference_price=reference,
            known_vendor_dr=1., source_decimal_places=6, approved_at='2026-11-19',
            source_url='fixture_cash_notice', source_sha256='fixture_notice_digest'))
    p = tmp_path / 'policy.json'
    p.write_text(json.dumps(dict(schema_version=1, records=records)), encoding='utf-8')
    monkeypatch.setattr(adj, 'ANNOUNCEMENT_CORRECTIONS_PATH', p)
    monkeypatch.setattr(rt, 'ANNOUNCEMENT_ADJUSTMENT_POLICY', p)
    return p


def cash_raw():
    dates = pd.to_datetime(['2020-07-17', '2021-07-16']).tz_localize('Asia/Shanghai')
    return pd.DataFrame(dict(htsc_code=['000882.SZ'] * 2,
        event_date=dates.tz_convert('UTC').tz_localize(None).normalize(),
        time=[d.value // 1_000_000 for d in dates], dr=[1., 1.], interest=[.005, .003],
        stockBonus=[0., 0.], stockGift=[0., 0.], allotNum=[0., 0.], gugai=[0., 0.]))


def expected_ratios():
    return [float(Decimal('2.04') / Decimal('2.035')), float(Decimal('1.73') / Decimal('1.727'))]


def test_precision_and_two_events_accumulate_without_rewriting_raw(cash_policy):
    raw = cash_raw()
    before = raw.copy(deep=True)
    segments = adj.raw_events_to_adj_segments(raw, date(2021, 7, 18))
    expected = expected_ratios()
    assert segments['xdy'].to_list() == expected
    daily = adj.build_monthly_adj_factor_daily_frames(segments, end_date=date(2021, 7, 18))
    assert daily[(2021, 7)].filter(pl.col('time') == date(2021, 7, 16))['adj_factor'][0] == expected[0] * expected[1]
    raw['dr'] = expected
    assert adj.raw_events_to_adj_segments(raw, date(2021, 7, 18)).equals(segments)
    pd.testing.assert_frame_equal(cash_raw(), before)


@pytest.mark.parametrize('field,value', [('interest', .004), ('interest', np.nan),
    ('stockBonus', .1), ('stockGift', .2), ('allotNum', .1), ('gugai', 1.)])
def test_cash_terms_change_is_rejected_even_if_vendor_dr_stays_one(cash_policy, field, value):
    raw = cash_raw()
    raw.loc[0, field] = value
    with pytest.raises(ValueError, match='来源条款冲突或缺失'):
        adj.raw_events_to_adj_segments(raw, date(2021, 7, 18))
    policy = rt._read_announcement_adjustment_policy()
    with pytest.raises(ValueError, match='来源条款冲突或缺失'):
        rt._apply_announcement_adjustment_events('000882.SZ',
            rt._effective_adjustment_events(raw, '2021-07-18'), policy, raw)


def test_cash_missing_fields_are_unknown_not_assumed_zero(cash_policy):
    raw = cash_raw().drop(columns=['interest'])
    with pytest.raises(ValueError, match='来源条款冲突或缺失'):
        adj.raw_events_to_adj_segments(raw, date(2021, 7, 18))
    with pytest.raises(ValueError, match='来源条款冲突或缺失'):
        rt._apply_announcement_adjustment_events('000882.SZ',
            rt._effective_adjustment_events(raw, '2021-07-18'), rt._read_announcement_adjustment_policy(), raw)


def test_local_and_live_share_cash_precision_and_preserve_source_evidence(cash_policy, tmp_path):
    raw = cash_raw()
    path = tmp_path / 'stock_adj_daily_raw/year=2020/month=07/merged.parquet'
    path.parent.mkdir(parents=True)
    raw.to_parquet(path, index=False)
    segpath = tmp_path / 'stock_adj_daily/adj_factor_segments.parquet'
    segpath.parent.mkdir()
    adj.raw_events_to_adj_segments(raw, date(2026, 11, 18)).write_parquet(segpath)
    day = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    states = {code: rt.CodeRuntimeState(code, '2026-05-06', [], *(np.zeros(0) for _ in range(5)), 100000.)
              for code in ('000882.SZ', '600000.SH')}
    local = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    assert not local['errors']
    assert local['records']['000882.SZ']['factor'] == np.prod(expected_ratios())
    assert local['records']['600000.SH']['factor'] == 1.
    rt.bind_effective_adjustments(states, local, history_verified=True)
    live = rt.capture_live_adjustments(tmp_path / 'state/factor.sqlite', states, day,
        provider=lambda c: raw[raw.htsc_code.eq(c)], data_root=tmp_path)
    assert not live['errors']
    assert live['records']['000882.SZ'] == local['records']['000882.SZ']
    assert live['records']['000882.SZ']['vendor_events'] == [['2020-07-17', 1.], ['2021-07-16', 1.]]
    assert all(r['reference_kind'] == 'cash_dividend_theoretical_unrounded'
               for r in live['records']['000882.SZ']['announcement_corrections'])
    raw.loc[0, 'interest'] = .009
    raw.to_parquet(path, index=False)
    changed = rt.read_effective_adjustments(states, day, data_root=tmp_path)
    assert set(changed['errors']) == {'000882.SZ'}
    assert changed['records']['600000.SH']['factor'] == 1.


def test_invalid_theoretical_price_does_not_pass_as_official_quote(cash_policy):
    policy = json.loads(cash_policy.read_text())
    policy['records'][0]['calculated_reference_price'] = '2.04'
    cash_policy.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match='理论参考价不正确'):
        adj.raw_events_to_adj_segments(cash_raw(), date(2021, 7, 18))
    with pytest.raises(ValueError, match='理论参考价不正确'):
        rt._read_announcement_adjustment_policy()
