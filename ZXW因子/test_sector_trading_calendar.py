"""行业聚合必须使用真实股票日期，不能沿用指数异常日或工作日猜日历。"""
from pathlib import Path
import ast

import duckdb
import numpy as np
import pandas as pd
import pytest


SOURCE = Path(__file__).with_name("ZXW策略技术因子生成.py")


def test_aggregate_query_reads_stock_calendar_only(tmp_path):
    stocks = pd.DataFrame({"htsc_code": ["000001.SZ"] * 2,
                           "time": pd.to_datetime(["2022-12-30", "2023-01-03"])})
    path = tmp_path / "stock.parquet"
    stocks.to_parquet(path, index=False)
    mixed = pd.concat([stocks, pd.DataFrame({"htsc_code": ["881001.THS"] * 2,
        "time": pd.to_datetime(["2022-12-31", "2023-01-02"])})], ignore_index=True)
    tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
    node = next(n for n in tree.body if isinstance(n, ast.If)
                and isinstance(n.test, ast.Name) and n.test.id == "_aggregate_plan_starts")
    with duckdb.connect() as con:
        con.register("mixed", mixed)
        ns = {"pd": pd, "con": con, "VIEW_NAME": "mixed", "BASE_PATH": str(tmp_path),
              "END_DATE": "2023-01-03", "_aggregate_plan_starts": [pd.Timestamp("2022-12-30")],
              "_existing_market_daily_globs": lambda roots: [str(path)]}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), ns)
    assert ns["EXECUTION_AGGREGATE_DATE_INDEX"].tolist() == stocks.time.tolist()


def run_bundle(valid, stock_codes):
    names = {"compute_selected_bundles", "_merge_bundle_output"}
    nodes = [n for n in ast.parse(SOURCE.read_text(encoding="utf-8-sig")).body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    calls = []
    def build(dates, stock_codes, **kwargs):
        calls.append((pd.DatetimeIndex(dates), list(stock_codes)))
        return {"factor_dfs": {"industry_pb_percentile_mcap":
                pd.DataFrame(0.5, index=dates, columns=["881001.THS"])}, "factor_name_map": {}}
    ns = {"pd": pd, "np": np, "_stock_source_code_set": stock_codes,
          "_momentum_compute_paths": lambda targets: (False, True), "build_industry_factor_bundle": build}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
    close = pd.DataFrame(1., index=valid.index, columns=valid.columns)
    result = ns["compute_selected_bundles"](O=close, H=close, L=close, C=close, V=close,
        selected_bundles=["momentum_common"], valid_bar=valid,
        target_factor_keys={"industry_pb_percentile_mcap"})
    return calls, result[1][0]["factor_dfs"]


def test_mixed_axis_keeps_only_real_stock_observations():
    dates = pd.to_datetime(["2022-12-30", "2022-12-31", "2023-01-02", "2023-01-03"])
    valid = pd.DataFrame({"000001.SZ": [True, False, False, True],
                          "881001.THS": [True, True, True, True]}, index=dates)
    calls, factors = run_bundle(valid, {"000001.SZ"})
    assert calls[0][0].tolist() == dates[[0, 3]].tolist()
    assert calls[0][1] == ["000001.SZ"]
    assert factors["industry_pb_percentile_mcap"].loc[dates[1:3]].isna().all().all()


def test_no_valid_stock_observation_does_not_fabricate_aggregates():
    valid = pd.DataFrame({"000001.SZ": [False], "881001.THS": [True]}, index=pd.to_datetime(["2022-12-31"]))
    calls, factors = run_bundle(valid, {"000001.SZ"})
    assert not calls
    assert not factors


def test_unknown_stock_universe_fails_explicitly():
    valid = pd.DataFrame({"000001.SZ": [True]}, index=pd.to_datetime(["2022-12-30"]))
    with pytest.raises(ValueError, match="股票"):
        run_bundle(valid, set())
