# -*- coding: utf-8 -*-
"""验证聚合口径及无效数据边界，不访问生产库。"""
import importlib.util
from pathlib import Path

import duckdb
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("market_pe_curve", Path(__file__).with_name("生成市场PE曲线.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def calculate(rows):
    data = pd.DataFrame(rows, columns=["htsc_code", "total_market_val", "net_profit_parent_ttm"])
    data["time"] = pd.Timestamp("2026-09-14")
    with duckdb.connect() as con:
        con.register("v", data)
        return module.aggregate_pe(con).iloc[0]


def test_weighting_losses_zero_and_missing():
    row = calculate([("a", 100., 10.), ("b", 300., 15.), ("loss", 50., -5.),
                     ("zero", 50., 0.), ("missing", 100., None), ("invalid", -10., 1.)])
    assert row.pe_cap_weighted_positive == pytest.approx(17.5)
    assert row.pe_aggregate_including_losses == pytest.approx(25.)
    assert row.pe_aggregate_positive == pytest.approx(16.)
    assert row.earnings_yield_including_losses == pytest.approx(20 / 500)
    assert row.earnings_yield_positive == pytest.approx(25 / 400)
    assert row.profit_cap_coverage == pytest.approx(500 / 600)
    assert (row.valid_count, row.positive_count, row.loss_count, row.zero_profit_count) == (4, 2, 1, 1)


def test_nonpositive_aggregate_profit_and_nonfinite():
    row = calculate([("a", 100., -10.), ("b", 300., 0.), ("bad_cap", float("inf"), 10.),
                     ("bad_profit", 50., float("inf"))])
    assert pd.isna(row.pe_cap_weighted_positive)
    assert pd.isna(row.pe_aggregate_including_losses)
    assert row.valid_count == 2


def test_duplicate_keys_rejected():
    with pytest.raises(ValueError, match="重复键"):
        calculate([("a", 100., 10.), ("a", 100., 10.)])


def test_missing_profit_keeps_pe_empty_and_coverage_zero():
    row = calculate([("a", 100., None)])
    assert pd.isna(row.pe_cap_weighted_positive)
    assert pd.isna(row.pe_aggregate_including_losses)
    assert row.profit_cap_coverage == 0
