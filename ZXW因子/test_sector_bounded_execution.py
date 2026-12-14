"""板块执行分批不能改变财报ASOF、重复成分、缺失、权重或滚动分位。"""
from pathlib import Path
import importlib.util

import numpy as np
import pandas as pd
import pytest

FIELDS = {"industry_pb_percentile_3y_mcap", "industry_pb_percentile_3y_median",
          "industry_pb_percentile_mcap", "industry_pb_percentile_median",
          "industry_profit_yoy_mcap", "industry_profit_yoy_median"}


def load_module():
    spec = importlib.util.spec_from_file_location("sector_bounded_regression", Path(__file__).with_name("板块动量策略常用因子.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("fields", [FIELDS] + [{key} for key in sorted(FIELDS)])
def test_bounded_matches_original_sql_with_missing_and_revisions(tmp_path, monkeypatch, fields):
    module = load_module()
    dates = pd.bdate_range("2015-01-02", periods=1300)
    codes = ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"]
    rows = []
    for offset, code in enumerate(codes):
        for pos in range(offset, len(dates), 37 + offset):
            date = dates[pos]
            rows.append(dict(htsc_code=code, time=date,
                income_report_date=pd.Timestamp(date.year - 1, 12, 31),
                income_announce_date=date,
                net_profit_parent_ttm=(date.year - 2017) * (offset + 1.) + (pos % 11),
                total_market_val=np.nan if pos % 17 == 0 else (pos + 100.) * (offset + 1),
                pb=np.nan if pos % 13 == 0 else (pos % 9 - 1.) / (offset + 1)))
    valuation = tmp_path / "valuation.parquet"
    pd.DataFrame(rows).to_parquet(valuation, index=False)
    snapshot = tmp_path / "snapshot.parquet"
    # 一个股票同时属于多个板块，且其中一项重复；无输入股票须保留缺失语义。
    pd.DataFrame(dict(sector_code=["881001.THS"]*5 + ["881002.THS"]*3,
        stock_code=codes + [codes[0]] + [codes[0], codes[2], "000005.SZ"],
        eligible=[True]*8)).to_parquet(snapshot, index=False)
    args = dict(dates=dates, stock_codes=pd.Index(codes + ["000005.SZ"]), snapshot_path=snapshot,
                valuation_glob=str(valuation), target_factor_keys=fields)
    monkeypatch.setenv("ZXW_SECTOR_AGG_CHUNKED", "0")
    expected = module.build_industry_factor_bundle(**args, state_cache_path=tmp_path / "original.parquet")
    monkeypatch.setenv("ZXW_SECTOR_AGG_CHUNKED", "1")
    actual = module.build_industry_factor_bundle(**args, state_cache_path=tmp_path / "bounded.parquet")
    pd.testing.assert_frame_equal(actual["aggregate_frame"], expected["aggregate_frame"], check_exact=True)
    for field in fields:
        pd.testing.assert_frame_equal(actual["factor_dfs"][field], expected["factor_dfs"][field], check_exact=True)

