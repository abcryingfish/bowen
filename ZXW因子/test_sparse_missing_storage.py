"""验证稀疏输出保留真实未知值及旧V2分区格式，不运行主生成器。"""
import ast
import os
import time
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
import pytest


SOURCE = Path(__file__).with_name("ZXW策略技术因子生成.py")


def functions():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
    wanted = {"_factor_month_to_long_polars", "_write_factor_month_incremental_part"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    ns = dict(pd=pd, np=np, pl=pl, Path=Path, os=os, time=time, uuid=uuid,
              _sanitize_factor_dir_name=lambda name: name,
              _write_parquet_atomic_with_retry=lambda df, path, **kwargs: df.write_parquet(path))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns, tree


def test_all_missing_month_is_explicit_not_empty():
    ns, _ = functions()
    frame = pd.DataFrame({"000001.SZ": [np.nan, np.nan], "000002.SZ": [0.0, 2.0]},
                         index=pd.to_datetime(["2010-01-04", "2010-01-05"]))
    actual = ns["_factor_month_to_long_polars"](frame, pd.Timestamp("2010-01-01"), pd.Timestamp("2010-01-31"))
    assert len(actual) == 4
    assert actual["value"].null_count() == 2
    assert actual.filter(pl.col("htsc_code") == "000002.SZ")["value"].to_list() == [0.0, 2.0]


@pytest.mark.parametrize("name", ["_run_stock_momentum_style_post_write",
    "_run_stock_liquidity_composite_post_write", "_run_stock_low_volatility_style_post_write",
    "_run_stock_growth_industry_normalized_post_write", "_run_stock_value_model_industry_normalized_post_write",
    "_run_stock_growth_multi_board_normalized_post_write", "_run_stock_value_model_multi_board_normalized_post_write"])
def test_style_native_dispatch_preserves_unknown(name):
    _, tree = functions()
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    calls = [n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "save_factor_dfs_to_factor_partitioned_parquet"]
    assert len(calls) == 1
    arg = next(k.value for k in calls[0].keywords if k.arg == "drop_null_factor_keys")
    assert isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "set" and not arg.args


def test_v2_keeps_only_observed_missing_rows():
    ns, tree = functions()
    frame = pd.DataFrame({"000001.SZ": [np.nan], "000002.SZ": [np.nan]}, index=pd.to_datetime(["2026-06-09"]))
    frame.attrs["observed_keys"] = [("000001.SZ", pd.Timestamp("2026-06-09"))]
    frame.attrs["observed_key_names"] = ["htsc_code", "time"]
    actual = ns["_factor_month_to_long_polars"](frame, pd.Timestamp("2026-06-01"), pd.Timestamp("2026-06-30"), True)
    assert actual["htsc_code"].to_list() == ["000001.SZ"] and actual["value"].null_count() == 1
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_attach_observed_factor_keys')
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), ns)
    observed = pd.MultiIndex.from_tuples([('000001.SZ',pd.Timestamp('2026-06-09'))], names=['htsc_code','time'])
    frame.attrs = {}
    ns['_attach_observed_factor_keys']([frame], observed)
    assert frame.attrs['observed_keys'].equals(observed)
    actual = ns['_factor_month_to_long_polars'](frame, pd.Timestamp('2026-06-01'), pd.Timestamp('2026-06-30'), True)
    assert actual['htsc_code'].to_list() == ['000001.SZ'] and actual['value'].null_count() == 1


def test_size_score_missing_capital_keeps_null_but_suspension_has_no_row():
    import duckdb
    ns, tree = functions()
    wanted = {'_run_stock_size_style_pure_post_write', '_attach_observed_factor_keys'}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    date = pd.Timestamp('2026-11-09')
    frame = pd.DataFrame({'001389.SZ': [np.nan], '000001.SZ': [0.0], '000002.SZ': [np.nan]}, index=[date])
    con = duckdb.connect()
    bars = pd.DataFrame({'htsc_code': ['001389.SZ', '000001.SZ'], 'time': [date, date]})
    con.register('market_bars', bars)
    captured = []
    def save(frames, names, base, start, end, **kwargs):
        captured.append(ns['_factor_month_to_long_polars'](frames['large_cap_style_score_pure'], date, date, True))
    ns.update(con=con, VIEW_NAME='market_bars', SIZE_STYLE_PURE_FACTOR_NAME_MAP={'大市值': 'large_cap_style_score_pure'},
              _month_start_range=lambda start, end: [pd.Timestamp('2026-11-01')],
              build_stock_size_style_pure_bundle=lambda **kwargs: {'bundle_id': 'stock_size_style_pure', 'factor_dfs': {'large_cap_style_score_pure': frame}},
              save_factor_dfs_to_factor_partitioned_parquet=save)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), ns)
    plan = pd.DataFrame([{'factor_en': 'large_cap_style_score_pure', 'status': 'stale', 'plan_start': date, 'plan_end': date}])
    try:
        ns['_run_stock_size_style_pure_post_write'](base_dir='unused', plan_df=plan, factor_last_dt_map=None)
    finally:
        con.close()
    actual = captured[0].to_pandas().set_index('htsc_code').value
    assert set(actual.index) == {'001389.SZ', '000001.SZ'}
    assert pd.isna(actual['001389.SZ']) and actual['000001.SZ'] == 0


def test_v2_old_schema_is_retained(tmp_path):
    ns, _ = functions()
    folder = tmp_path / "factor=v2_signal_peak_valley/year=2026/month=05"
    folder.mkdir(parents=True)
    prior = pl.DataFrame({"time": [pd.Timestamp("2026-05-06")], "htsc_code": ["000001.SZ"],
                          "value": [1.0], "factor": ["v2_signal_peak_valley"], "month": ["05"], "year": [2026]})
    prior.write_parquet(folder / "merged.parquet")
    new = prior.select("time", "htsc_code", pl.col("value").cast(pl.Float32))
    path, count = ns["_write_factor_month_incremental_part"](str(tmp_path), "v2_signal_peak_valley", 2026, 5, new)
    actual = pl.read_parquet(path, hive_partitioning=False)
    assert count == 1 and actual.schema == prior.schema and actual.equals(prior)


def test_v2_unknown_extra_column_is_rejected(tmp_path):
    ns, _ = functions()
    folder = tmp_path / "factor=v2_signal_peak_valley/year=2026/month=05"
    folder.mkdir(parents=True)
    prior = pl.DataFrame({"time": [pd.Timestamp("2026-05-06")], "htsc_code": ["000001.SZ"],
                          "value": [1.0], "unexplained": [3.0]})
    prior.write_parquet(folder / "merged.parquet")
    with pytest.raises(ValueError, match="无法确认"):
        ns["_write_factor_month_incremental_part"](str(tmp_path), "v2_signal_peak_valley", 2026, 5,
                                                  prior.select("time", "htsc_code", "value"))
