# -*- coding: utf-8 -*-
import copy
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("sw2", Path(__file__).with_name("申万二级行业选股.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def fixture(n=6):
    return pd.DataFrame({"行业": ["样本"] * n, "一级行业": ["工业"] * n,
                         "代码": [f"{i:06d}.SZ" for i in range(n)], "名称": ["样本股"] * n,
                         "total_market_val": [100.] * n, "net_profit_parent_ttm": [10.] * n,
                         "PE_TTM": list(range(1, n + 1)), "PB": list(range(n, 0, -1)),
                         "PS_TTM": [2.] * n, "经营现金流加速度": [.1] * n,
                         "资产负债率": [.5] * n, "扣非净利润同比增速（TTM）": [.2] * n})


def config(**kwargs):
    result = copy.deepcopy(m.DEFAULTS)
    result.update(kwargs)
    return result


@pytest.mark.parametrize("n,expected", [(1, 1), (2, 2), (3, 2), (4, 3), (6, 4), (7, 5)])
def test_drop_third(n, expected):
    selected, audit, _ = m.screen(fixture(n), config())
    assert len(selected) == expected
    assert len(audit) == n
    assert selected["PE_TTM"].tolist() == list(range(1, expected + 1))


@pytest.mark.parametrize("metric", ["PB", "PS_TTM"])
def test_loss_industry(metric):
    df = fixture()
    df["net_profit_parent_ttm"] = -10.
    selected, _, summary = m.screen(df, config(fallback_metric=metric))
    assert set(selected["使用的估值指标"]) == {metric}
    assert summary.iloc[0]["行业PE_TTM"] == -10
    if metric == "PB":
        assert selected["PB"].tolist() == [1, 2, 3, 4]


def test_industry_not_arithmetic_pe_mean():
    df = fixture(3)
    df["net_profit_parent_ttm"] = [-100, 10, 10]
    _, _, summary = m.screen(df, config())
    assert summary.iloc[0]["使用的估值指标"] == "PB"


def test_threshold_then_final_trim():
    selected, _, _ = m.screen(fixture(), config(valuation_mode="absolute", absolute_thresholds={"PE_TTM": 3, "PB": 2, "PS_TTM": 2}))
    assert selected["PE_TTM"].tolist() == [1, 2]
    selected, _, _ = m.screen(fixture(), config(valuation_ratio=.5))
    assert selected["PE_TTM"].tolist() == [1, 2]


@pytest.mark.parametrize("column,value", [("资产负债率", .8), ("经营现金流加速度", 0),
                                           ("扣非净利润同比增速（TTM）", 0), ("PE_TTM", -1),
                                           ("PE_TTM", np.inf), ("资产负债率", np.nan)])
def test_invalid_or_boundary_rejected(column, value):
    df = fixture(1)
    df[column] = value
    selected, audit, _ = m.screen(df, config())
    assert selected.empty and audit.iloc[0]["剔除原因"]


def test_bank_exemption_and_override():
    df = fixture(1)
    df["一级行业"], df["资产负债率"] = "银行", .95
    assert len(m.screen(df, config())[0]) == 1
    assert m.screen(df, config(debt_overrides={"银行": .9}))[0].empty


def test_missing_industry_input_blocks_guess():
    df = fixture()
    df.loc[0, "net_profit_parent_ttm"] = np.nan
    assert m.screen(df, config())[0].empty


def test_zero_profit_policy():
    df = fixture(1)
    df["net_profit_parent_ttm"] = 0.
    assert len(m.screen(df, config())[0]) == 1
    assert m.screen(df, config(zero_industry_profit="exclude"))[0].empty


def test_growth_negative_zero_missing():
    assert m.growth(20, 10, "positive") == 1
    assert np.isnan(m.growth(10, -10, "positive"))
    assert m.growth(10, -10, "absolute") == 2
    assert np.isnan(m.growth(10, 0, "absolute"))
    assert np.isnan(m.growth(np.nan, 10, "positive"))


def test_ttm_exact_periods_no_gap_fill():
    vals = {pd.Timestamp("2025-09-30"): 20, pd.Timestamp("2024-12-31"): 40,
            pd.Timestamp("2024-09-30"): 10}
    assert m.ttm(vals, pd.Timestamp("2025-09-30")) == 50
    del vals[pd.Timestamp("2024-09-30")]
    assert np.isnan(m.ttm(vals, pd.Timestamp("2025-09-30")))


def test_point_in_time_disclosure(tmp_path):
    d = tmp_path / "table=Income/year=2025/month=12"
    d.mkdir(parents=True)
    pd.DataFrame({"htsc_code": ["000001.SZ"] * 2, "report_date": ["2025-12-31"] * 2,
                  "announce_date": ["2026-03-01", "2026-12-01"], "profit": [10., 99.]}).to_parquet(d / "merged.parquet")
    con = m.duckdb.connect()
    try:
        out = m.read_table(con, tmp_path, "Income", ["profit"], pd.Timestamp("2026-11-27"), pd.Timestamp("2025-01-01"), [])
        assert out.profit.tolist() == [10.]
    finally:
        con.close()


@pytest.mark.parametrize("v,expected", [("000001", "000001.SZ"), ("600000", "600000.SH"), ("920001", "920001.BJ")])
def test_code(v, expected):
    assert m.normalize_code(v) == expected


def test_growth_policy_cannot_silently_override_snapshot():
    with pytest.raises(ValueError, match="不支持"):
        m.validate_config(config(industry_overrides={"样本": {"growth_denominator": "absolute"}}))


def test_input_zero_is_not_filled_as_missing():
    assert m.growth(0., 10., "positive") == -1
    assert m.ttm({pd.Timestamp("2025-12-31"): 0.}, pd.Timestamp("2025-12-31")) == 0
