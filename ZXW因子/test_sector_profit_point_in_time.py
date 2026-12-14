"""板块利润同比只使用观察日已出现的上年同期财报，不依赖重算终点或550日截断。"""
from pathlib import Path
import importlib.util

import numpy as np
import pandas as pd
import pytest


def module():
    path = Path(__file__).with_name("板块动量策略常用因子.py")
    spec = importlib.util.spec_from_file_location("sector_profit_pit_test", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def compute(tmp_path, rows, dates, monkeypatch, chunked):
    monkeypatch.setenv("ZXW_SECTOR_AGG_CHUNKED", str(int(chunked)))
    values = pd.DataFrame(rows, columns=["time", "income_report_date", "income_announce_date", "net_profit_parent_ttm"])
    for key in ("time", "income_report_date", "income_announce_date"):
        values[key] = pd.to_datetime(values[key])
    values = values.assign(htsc_code="000001.SZ", total_market_val=1000., pb=2.)
    path, snapshot = tmp_path / "valuation.parquet", tmp_path / "snapshot.parquet"
    values.to_parquet(path, index=False)
    pd.DataFrame({"sector_code": ["881001.THS"], "stock_code": ["000001.SZ"], "eligible": [True]}).to_parquet(snapshot, index=False)
    return module().build_industry_factor_bundle(pd.DatetimeIndex(dates), pd.Index(["000001.SZ"]),
        snapshot_path=snapshot, valuation_glob=str(path), state_cache_path=tmp_path / "uncommitted.parquet",
        target_factor_keys={"industry_profit_yoy_mcap", "industry_profit_yoy_median"})["factor_dfs"]


@pytest.mark.parametrize("chunked", [True, False])
def test_later_report_cannot_change_earlier_result(tmp_path, monkeypatch, chunked):
    rows = [("2019-03-11", "2018-12-31", "2019-03-11", 200.),
            ("2019-03-12", "2018-12-31", "2019-03-11", 200.),
            ("2020-01-02", "2017-12-31", "2020-01-02", 100.)]
    day = pd.Timestamp("2019-03-12")
    short = compute(tmp_path, rows, [day], monkeypatch, chunked)
    long = compute(tmp_path, rows, pd.date_range(day, "2020-05-30"), monkeypatch, chunked)
    for field in short:
        assert np.isnan(short[field].at[day, "881001.THS"])
        assert np.isnan(long[field].at[day, "881001.THS"])


def test_previous_report_is_not_cut_off_by_550_days(tmp_path, monkeypatch):
    rows = [("2015-01-02", "2014-12-31", "2015-01-02", 100.),
            ("2020-01-02", "2015-12-31", "2020-01-02", 200.),
            ("2020-01-03", "2015-12-31", "2020-01-02", 200.)]
    day = pd.Timestamp("2020-01-03")
    result = compute(tmp_path, rows, [day], monkeypatch, False)
    assert result["industry_profit_yoy_median"].at[day, "881001.THS"] == 1.
    assert result["industry_profit_yoy_mcap"].at[day, "881001.THS"] == pytest.approx(2/3)


def test_latest_known_revision_replaces_maximum_profit(tmp_path, monkeypatch):
    rows = [("2018-04-01", "2017-12-31", "2018-04-01", 100.),
            ("2018-06-01", "2017-12-31", "2018-06-01", 80.),
            ("2019-03-11", "2018-12-31", "2019-03-11", 200.),
            ("2019-03-12", "2018-12-31", "2019-03-11", 200.)]
    day = pd.Timestamp("2019-03-12")
    result = compute(tmp_path, rows, [day], monkeypatch, False)
    assert result["industry_profit_yoy_median"].at[day, "881001.THS"] == 1.5


@pytest.mark.parametrize("chunked", [True, False])
def test_stale_valuation_keeps_asof_and_prior_weight(tmp_path, monkeypatch, chunked):
    rows = [("2017-01-03", "2016-12-31", "2017-01-03", 100.),
            ("2018-01-02", "2017-12-31", "2018-01-02", 200.)]
    day = pd.Timestamp("2022-01-04")
    dates = pd.date_range(day, periods=400) if chunked else [day]
    result = compute(tmp_path, rows, dates, monkeypatch, chunked)
    assert result["industry_profit_yoy_median"].at[day, "881001.THS"] == 1.
    assert result["industry_profit_yoy_mcap"].at[day, "881001.THS"] == pytest.approx(2/3)
