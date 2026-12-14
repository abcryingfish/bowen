"""Mixed Parquet datetime units must preserve dates and as-of financial values."""
from datetime import datetime
import importlib.util
from pathlib import Path
import sys

import pandas as pd
import polars as pl
import pytest

spec = importlib.util.spec_from_file_location("ths_datetime_unit_test", Path(__file__).with_name("获得同花顺板块和成分股.py"))
ths = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ths
spec.loader.exec_module(ths)


@pytest.mark.parametrize("units", [("ns", "us"), ("us", "ns")])
def test_mixed_datetime_units_preserve_yoy_and_future_cutoff(tmp_path, monkeypatch, units):
    for number, (year, revenue, profit, unit) in enumerate(zip([2025, 2026], [100., 150.], [10., 30.], units)):
        frame = pl.DataFrame({
            "htsc_code": ["000001.SZ", "000002.SZ"],
            "income_report_date": [datetime(year, 9, 30)] * 2,
            "income_announce_date": [datetime(year, 10, 25), datetime(2026, 11, 21)],
            "time": [datetime(2026, 11, 19+number)] * 2,
            "revenue_ttm": [revenue, 900.], "net_profit_parent_ttm": [profit, 700.],
            "roe": [10., 80.], "net_roe": [12., 90.],
        }).with_columns(pl.col("income_report_date", "income_announce_date", "time").cast(pl.Datetime(unit)))
        frame.write_parquet(tmp_path/f"{number}.parquet")
    monkeypatch.setattr(ths, "VALUATION_GLOB", str(tmp_path/"*.parquet"))
    members = pd.DataFrame({"指数代码": ["881101", "881101"], "股票代码": ["000001.SZ", "000002.SZ"]})
    result = ths.load_fundamental_features(members, "2026-11-20").iloc[0]
    assert result["median_revenue_yoy_pct"] == pytest.approx(50.)
    assert result["median_profit_yoy_pct"] == pytest.approx(200.)
    assert result["median_net_margin_pct"] == pytest.approx(20.)
    assert result["median_roe_pct"] == pytest.approx(12.)
    assert result["fundamental_covered_members"] == 1
