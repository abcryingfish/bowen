"""CAGR must read its disclosed quarter dependencies independently of job size."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import 股票成长原始因子 as growth


def financial_sources(tmp_path, *, missing_quarter=None, late_quarter=None):
    rows = []
    for period in pd.period_range('2019Q1', '2025Q3', freq='Q'):
        report = period.end_time.normalize()
        if str(period) == missing_quarter:
            continue
        announce = report + pd.Timedelta(days=30)
        if str(period) == late_quarter:
            announce = pd.Timestamp('2026-11-20')
        revenue = sum(100 + (period.year - 2019) * 5 + q for q in range(1, period.quarter + 1))
        rows.append(dict(htsc_code='000001.SZ', report_date=report, announce_date=announce,
                         revenue=revenue, oper_profit=revenue * .2,
                         net_profit_incl_min_int_inc_after=revenue * .12,
                         net_profit_excl_min_int_inc=revenue * .1, s_fa_eps_basic=revenue * .001,
                         research_expenses=revenue * .04, tot_shrhldr_eqy_excl_min_int=1000.,
                         net_cash_flows_oper_act=revenue * .15, sales_gross_profit=30., gross_profit=30.))
    frame = pd.DataFrame(rows)
    paths = {}
    for table in growth.DEFAULT_SOURCE_GLOBS:
        p = tmp_path / (table + '.parquet')
        frame.to_parquet(p, index=False)
        paths[table] = str(p)
    return paths


def compute(sources, dates, keys=None):
    template = pd.DataFrame(np.nan, index=pd.to_datetime(dates), columns=['000001.SZ'])
    return growth.build_stock_growth_raw_factor_bundle(
        template, stock_codes={'000001.SZ'}, source_globs=sources, target_factor_keys=keys)['factor_dfs']


def test_stale_report_cagr_same_for_long_short_and_chunked_jobs(tmp_path):
    sources = financial_sources(tmp_path)
    key = 'revenue_cagr_3y_ttm'
    wide = compute(sources, ['2025-12-12', '2026-11-12', '2026-11-13'], {key})[key]
    short = compute(sources, ['2026-11-13'], {key})[key]
    assert np.isfinite(wide.iloc[-1, 0])
    assert short.iloc[-1, 0] == wide.iloc[-1, 0]
    for day in ['2026-11-12', '2026-11-13']:
        single = compute(sources, [day], {key})[key]
        assert single.iloc[0, 0] == wide.loc[day, '000001.SZ']


@pytest.mark.parametrize('option', ['missing_quarter', 'late_quarter'])
def test_missing_or_future_required_report_stays_unknown(tmp_path, option):
    sources = financial_sources(tmp_path, **{option: '2021Q3'})
    key = 'revenue_cagr_3y_ttm'
    result = compute(sources, ['2026-11-13'], {key})[key]
    assert pd.isna(result.iloc[0, 0])


def test_cagr_extension_does_not_change_other_growth_fields(tmp_path):
    sources = financial_sources(tmp_path)
    all_fields = compute(sources, ['2026-11-13'])
    keys = set(all_fields) - {'revenue_cagr_3y_ttm'}
    without_cagr = compute(sources, ['2026-11-13'], keys)
    for key in keys:
        pd.testing.assert_frame_equal(all_fields[key], without_cagr[key], check_exact=True)
