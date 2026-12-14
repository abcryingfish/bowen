"""D29财报可得时点：临时输入/缓存验证，不写生产数据。"""
from pathlib import Path
import importlib.util

import numpy as np
import pandas as pd
import pytest


def load_module():
    spec = importlib.util.spec_from_file_location("sector_timing_test", Path(__file__).with_name("板块动量策略常用因子.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_inputs(tmp_path, *, availability=None, verified=True, source="reviewed:test", two_stocks=False):
    records = [
        ("2024-08-01", "2024-06-30", "2024-08-01", 50., 100.),
        ("2025-08-01", "2025-06-30", "2025-08-01", 100., 110.),
        ("2026-08-06", "2025-06-30", "2025-08-01", 100., 900.),
        ("2026-08-07", "2026-06-30", "2026-08-07", 300., 2000.),
        ("2026-08-10", "2026-06-30", "2026-08-07", 300., 2100.),
    ]
    df = pd.DataFrame(records, columns=["time", "income_report_date", "income_announce_date", "net_profit_parent_ttm", "total_market_val"])
    df["htsc_code"] = "000001.SZ"
    df["pb"] = 2.
    if two_stocks:
        other = df.copy()
        other["htsc_code"] = "000002.SZ"
        other["net_profit_parent_ttm"] = 100.
        other["total_market_val"] = [100., 100., 100., 1000., 1200.]
        other["pb"] = 4.
        df = pd.concat([df, other], ignore_index=True)
    if availability is not None:
        df["income_available_at"] = None
        df["income_available_at_verified"] = False
        df["income_available_at_source"] = None
        mask = df.time.eq("2026-08-07") & df.htsc_code.eq("000001.SZ")
        df.loc[mask, "income_available_at"] = availability
        df.loc[mask, "income_available_at_verified"] = verified
        df.loc[mask, "income_available_at_source"] = source
    for name in ("time", "income_report_date", "income_announce_date"):
        df[name] = pd.to_datetime(df[name])
    valuation, snapshot = tmp_path / "valuation.parquet", tmp_path / "snapshot.parquet"
    df.to_parquet(valuation, index=False)
    codes = sorted(df.htsc_code.unique())
    pd.DataFrame({"sector_code": ["881001.THS"] * len(codes), "stock_code": codes, "eligible": True}).to_parquet(snapshot, index=False)
    return valuation, snapshot, codes


def run(module, inputs, tmp_path, monkeypatch, chunked, dates=None, fields=None):
    monkeypatch.setenv("ZXW_SECTOR_AGG_CHUNKED", str(int(chunked)))
    valuation, snapshot, codes = inputs
    dates = dates or ["2026-08-06", "2026-08-07", "2026-08-10"]
    return module.build_industry_factor_bundle(pd.to_datetime(dates), pd.Index(codes),
        valuation_glob=str(valuation), snapshot_path=snapshot,
        state_cache_path=tmp_path / "state.parquet",
        target_factor_keys=fields or {"industry_profit_yoy_mcap", "industry_profit_yoy_median"})


@pytest.mark.parametrize("chunked", [False, True])
def test_date_only_waits_through_weekend_and_keeps_old_report(tmp_path, monkeypatch, chunked):
    mod = load_module()
    inputs = make_inputs(tmp_path)
    result = run(mod, inputs, tmp_path, monkeypatch, chunked)
    f = result["factor_dfs"]
    assert f["industry_profit_yoy_median"]["881001.THS"].tolist() == [1., 1., 2.]
    assert f["industry_profit_yoy_mcap"]["881001.THS"].tolist() == pytest.approx([2/3, 2/3, 1.])
    assert f["industry_profit_yoy_median"].index.tolist() == pd.to_datetime(["2026-08-06", "2026-08-07", "2026-08-10"]).tolist()
    single = run(mod, inputs, tmp_path, monkeypatch, chunked, dates=["2026-08-10"])
    assert single["factor_dfs"]["industry_profit_yoy_median"].iloc[0, 0] == 2.


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("available,expected", [
    ("2026-08-07 09:00:00", 2.),
    ("2026-08-07T01:00:00Z", 2.),
    ("2026-08-07 18:30:00", 1.),
])
def test_verified_clock_is_respected(tmp_path, monkeypatch, chunked, available, expected):
    mod = load_module()
    result = run(mod, make_inputs(tmp_path, availability=available), tmp_path, monkeypatch, chunked)
    f = result["factor_dfs"]["industry_profit_yoy_median"]
    assert f.at[pd.Timestamp("2026-08-07"), "881001.THS"] == expected
    assert f.at[pd.Timestamp("2026-08-10"), "881001.THS"] == 2.
    assert result["state_cache_status"] == "verified_timing_evidence_requires_isolated_state"
    assert not mod._PENDING_SECTOR_AGGREGATE_STATES


@pytest.mark.parametrize("kwargs", [
    {"availability": "2026-08-07 09:00:00", "verified": False},
    {"availability": "2026-08-07 09:00:00", "source": ""},
    {"availability": "invalid", "verified": True},
    {"availability": "2026-08-06 09:00:00", "verified": True},
])
def test_unverified_or_invalid_clock_uses_date_fallback(tmp_path, monkeypatch, kwargs):
    mod = load_module()
    result = run(mod, make_inputs(tmp_path, **kwargs), tmp_path, monkeypatch, False)
    assert result["factor_dfs"]["industry_profit_yoy_median"].at[pd.Timestamp("2026-08-07"), "881001.THS"] == 1.


@pytest.mark.parametrize("chunked", [False, True])
def test_price_weights_and_pb_are_not_delayed_with_profit(tmp_path, monkeypatch, chunked):
    mod = load_module()
    inputs = make_inputs(tmp_path, two_stocks=True)
    pb_fields = {"industry_pb_percentile_3y_mcap", "industry_pb_percentile_3y_median"}
    mixed = run(mod, inputs, tmp_path, monkeypatch, chunked,
                fields=pb_fields | {"industry_profit_yoy_mcap", "industry_profit_yoy_median"})
    # 8月7日新利润尚不可用，但应按8月6日900:100市值权重计算旧利润改善率。
    assert mixed["factor_dfs"]["industry_profit_yoy_mcap"].at[pd.Timestamp("2026-08-07"), "881001.THS"] == pytest.approx(0.6)
    pb_only = run(mod, inputs, tmp_path, monkeypatch, chunked, fields=pb_fields)
    cols = ["sector_code", "trade_date", "pb_mcap", "pb_median"]
    pd.testing.assert_frame_equal(mixed["aggregate_frame"][cols], pb_only["aggregate_frame"][cols], check_exact=True)
    value = mixed["aggregate_frame"].set_index("trade_date").loc[pd.Timestamp("2026-08-07"), "pb_mcap"]
    assert value == pytest.approx(3000 / (2000/2 + 1000/4))


def test_old_version_cache_is_rejected_and_verified_evidence_cannot_reuse_cache(tmp_path, monkeypatch):
    mod = load_module()
    inputs = make_inputs(tmp_path)
    raw = pd.DataFrame({"sector_code": ["881001.THS"], "trade_date": pd.to_datetime(["2026-08-07"]),
                       "pb_mcap": [2.], "pb_median": [2.],
                       "profit_improvement_mcap": [999.], "profit_improvement_median": [999.]})
    normalized = mod._normalize_sector_aggregate_frame(raw, snapshot=inputs[1], add_state_metadata=True)
    normalized["algorithm_version"] = "sector_aggregate_raw_v3_pit_asof"
    normalized.to_parquet(tmp_path / "state.parquet", index=False)
    old_bytes = (tmp_path / "state.parquet").read_bytes()
    result = run(mod, inputs, tmp_path, monkeypatch, False, dates=["2026-08-07"])
    assert result["factor_dfs"]["industry_profit_yoy_median"].iloc[0, 0] == 1.
    assert (tmp_path / "state.parquet").read_bytes() == old_bytes
    # 切换有独立证据的计算后，不能误提交刚才排队的仅日期结果。
    precise = make_inputs(tmp_path, availability="2026-08-07 09:00:00")
    result = run(mod, precise, tmp_path, monkeypatch, False, dates=["2026-08-07"])
    assert result["factor_dfs"]["industry_profit_yoy_median"].iloc[0, 0] == 2.
    assert not mod._PENDING_SECTOR_AGGREGATE_STATES
    assert (tmp_path / "state.parquet").read_bytes() == old_bytes


def test_without_prior_report_unknown_is_not_zero(tmp_path, monkeypatch):
    mod = load_module()
    inputs = make_inputs(tmp_path)
    d = pd.read_parquet(inputs[0])
    d = d[d.income_report_date.ne(pd.Timestamp("2024-06-30"))]
    d.to_parquet(inputs[0], index=False)
    result = run(mod, inputs, tmp_path, monkeypatch, False)
    f = result["factor_dfs"]["industry_profit_yoy_median"]
    assert np.isnan(f.at[pd.Timestamp("2026-08-07"), "881001.THS"])
    assert f.at[pd.Timestamp("2026-08-10"), "881001.THS"] == 2.


@pytest.mark.parametrize("chunked", [False, True])
def test_ttm_dependency_revision_waits_for_its_own_availability(tmp_path, monkeypatch, chunked):
    mod = load_module()
    inputs = make_inputs(tmp_path)
    df = pd.read_parquet(inputs[0])
    # 当前报告原公告日很早，8月7日只是它依赖的旧报告更正，不能提前使用新TTM。
    df["income_ttm_asof_date"] = df.income_announce_date
    mask = df.income_report_date.eq(pd.Timestamp("2026-06-30"))
    df.loc[mask, "income_announce_date"] = pd.Timestamp("2026-08-03")
    df.to_parquet(inputs[0], index=False)
    result = run(mod, inputs, tmp_path, monkeypatch, chunked)
    assert result["factor_dfs"]["industry_profit_yoy_median"]["881001.THS"].tolist() == [1., 1., 2.]


def test_verified_original_report_clock_cannot_make_later_revision_available_early(tmp_path, monkeypatch):
    mod = load_module()
    inputs = make_inputs(tmp_path, availability="2026-08-03 09:00:00")
    df = pd.read_parquet(inputs[0])
    df["income_ttm_asof_date"] = df.income_announce_date
    mask = df.income_report_date.eq(pd.Timestamp("2026-06-30"))
    df.loc[mask, "income_announce_date"] = pd.Timestamp("2026-08-03")
    df.to_parquet(inputs[0], index=False)
    result = run(mod, inputs, tmp_path, monkeypatch, False)
    assert result["factor_dfs"]["industry_profit_yoy_median"]["881001.THS"].tolist() == [1., 1., 2.]


def test_legacy_rows_with_null_ttm_event_date_still_use_report_announcement(tmp_path, monkeypatch):
    mod = load_module()
    inputs = make_inputs(tmp_path)
    df = pd.read_parquet(inputs[0])
    df["income_ttm_asof_date"] = pd.NaT
    df.to_parquet(inputs[0], index=False)
    result = run(mod, inputs, tmp_path, monkeypatch, False)
    assert result["factor_dfs"]["industry_profit_yoy_median"]["881001.THS"].tolist() == [1., 1., 2.]
