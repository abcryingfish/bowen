"""D24按真实根数补读：日期/股票隔离、坏字段保留、分块一致性。"""
import ast
import copy
from pathlib import Path
from typing import Optional

import duckdb
import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parent


@pytest.fixture
def api():
    path = ROOT / "ZXW策略技术因子生成.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    names = {"_extend_execution_plans_for_real_bars", "_build_execution_code_windows",
             "_group_execution_plans_for_compute", "_split_execution_batches_by_window",
             "_load_lookback_registry", "_compute_required_lookback_days"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {"pd": pd, "Optional": Optional, "MAX_COMPUTE_WINDOW_YEARS": 1, "LOOKBACK_BUFFER_DAYS": 20}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns


def test_registry_uses_topup_for_registered_fields_and_keeps_other_guards(api):
    api["BUNDLE_LOOKBACK_LOADERS"] = {"momentum_common": lambda: {
        "bundle_lookback_days": 380,
        "factor_lookback_days": {"pure_momentum_252d": 380, "momentum_20d": 32},
        "factor_lookback_bars": {"pure_momentum_252d": 253},
    }}
    _, fields = api["_load_lookback_registry"](["momentum_common"])
    assert fields["pure_momentum_252d"] == 380
    assert fields["momentum_20d"] == 50000
    assert api["_compute_required_lookback_days"](["momentum_common"], ["pure_momentum_252d"]) == 400
    assert api["_compute_required_lookback_days"](["momentum_common"], ["momentum_20d"]) == 50020
    api["END_DATE"] = "2026-04-30"
    _, protected = api["_load_lookback_registry"](["momentum_common"])
    assert protected["pure_momentum_252d"] == 50000


def plan(codes, start="2026-11-13", query="2026-11-09", end=None, **kwargs):
    return {"bundle": "momentum_common", "scope": "all_market", "target_keys": ["pure_momentum_252d"],
            "codes": codes, "query_start": pd.Timestamp(query), "plan_start": pd.Timestamp(start),
            "plan_end": pd.Timestamp(end or start), "lookback_days": 380, **kwargs}


def run(api, plans, data, bars=5):
    with duckdb.connect() as con:
        con.register("market", data)
        result = api["_extend_execution_plans_for_real_bars"](
            plans, connection=con, market_view="market", stock_codes={"A", "B", "C"},
            lookback_loaders={"momentum_common": lambda: {"factor_lookback_bars": {"pure_momentum_252d": bars}}},
        )
        assert con.execute("SELECT count(*) FROM duckdb_views() WHERE view_name LIKE '_zxw_real_bar_%'").fetchone()[0] == 0
    return result


def rows(code, dates, close=10.0):
    return pd.DataFrame({"htsc_code": code, "time": pd.to_datetime(dates), "close": close})


def test_extend_only_deficient_stock_and_leave_unrelated_plan(api):
    data = pd.concat([rows("A", ["2026-11-02", "2026-11-04", "2026-11-09", "2026-11-12", "2026-11-13"]),
                      rows("B", pd.bdate_range("2026-11-09", "2026-11-13")),
                      rows("INDEX", ["2026-11-01", "2026-11-13"])])
    original = [plan(["A", "B", "INDEX"]), plan(["A"], bundle="unrelated", target_keys=["other"])]
    snapshot = copy.deepcopy(original)
    updated = run(api, original, data)
    assert updated[0]["query_start"] == pd.Timestamp("2010-01-01")
    assert updated[0]["real_bar_query_start_by_code"] == {"A": pd.Timestamp("2026-11-02"), "INDEX": pd.Timestamp("2010-01-01")}
    windows = api["_build_execution_code_windows"](updated).set_index("htsc_code").query_start
    assert windows["B"] == pd.Timestamp("2026-11-09")
    assert windows["INDEX"] == pd.Timestamp("2010-01-01")
    assert updated[1] == original[1]
    assert original == snapshot


def test_do_not_filter_damaged_kline_to_find_older_valid_price(api):
    data = rows("A", pd.bdate_range("2026-11-02", "2026-11-13"))
    data.loc[data.time.eq(pd.Timestamp("2026-11-10")), "close"] = np.nan
    updated = run(api, [plan(["A"], query="2026-11-11")], data)[0]
    assert updated["query_start"] == pd.Timestamp("2026-11-09")
    assert pd.Timestamp("2026-11-10") in set(data.time)


def test_real_history_shortage_remains_a_shortage(api):
    data = rows("A", ["2026-11-06", "2026-11-12", "2026-11-13"])
    updated = run(api, [plan(["A", "C"])], data)[0]
    assert updated["query_start"] == pd.Timestamp("2026-11-06")
    assert updated["real_bar_history_short"]["A"] == {"available_prior": 2, "required_prior": 4}
    assert updated["real_bar_history_short"]["C"]["available_prior"] == 0


@pytest.mark.parametrize('scope',['daily_checkpoint:momentum_common','stock_composite_incremental'])
def test_verified_checkpoint_does_not_expand_nonstock_to_full_history(api,scope):
    original=plan(['INDEX'],scope=scope,query='2026-11-12')
    updated=run(api,[original],rows('INDEX',['2026-11-12','2026-11-13']),bars=253)
    assert updated==[original]
    assert 'real_bar_query_start_by_code' not in updated[0]


def test_future_and_duplicate_rows_do_not_satisfy_history(api):
    data = rows("A", ["2026-11-06", "2026-11-06", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17"])
    updated = run(api, [plan(["A"])], data)[0]
    assert updated["real_bar_history_short"]["A"]["available_prior"] == 2


@pytest.mark.parametrize("kwargs", [
    {"start": "2026-04-30", "query": "2026-04-25"},
    {"requires_full_history": True},
    {"scope": "ths_aggregate"},
    {"target_keys": ["momentum_5d"]},
])
def test_protected_or_unrelated_plans_are_not_extended(api, kwargs):
    original = plan(["A"], **kwargs)
    result = run(api, [original], rows("A", ["2026-01-01", "2026-11-13"]))
    assert result == [original]


def test_chunk_rechecks_window_and_same_day_is_idempotent(api):
    dates = pd.bdate_range("2023-01-02", "2026-11-13")
    dates = dates[~((dates >= "2025-10-01") & (dates < "2026-04-01"))]
    data = rows("A", dates)
    base = plan(["A"], start="2025-11-13", query="2024-10-09", end="2026-11-13")
    once = run(api, [base], data, bars=253)
    assert run(api, once, data, bars=253) == once
    grouped = api["_group_execution_plans_for_compute"](once)
    chunks = api["_split_execution_batches_by_window"](grouped, max_years=1)
    adjusted_chunks = run(api, chunks, data, bars=253)
    for chunk in adjusted_chunks:
        prior = data.loc[data.time < chunk["plan_start"], "time"].sort_values()
        assert chunk["query_start"] <= prior.iloc[-252]



def test_nonstock_only_preserves_full_input_before_and_after_chunking(api):
    api["FULL_HISTORY_START_DATE"] = "2010-01-01"
    data = rows("INDEX", ["2012-01-04", "2025-10-10", "2026-11-13"])
    initial = plan(["INDEX"], start="2025-11-13", query="2024-10-09", end="2026-11-13")
    expanded = run(api, [initial], data)
    assert expanded[0]["query_start"] == pd.Timestamp("2010-01-01")
    assert run(api, expanded, data) == expanded
    grouped = api["_group_execution_plans_for_compute"](expanded)
    chunks = api["_split_execution_batches_by_window"](grouped, max_years=1)
    for chunk in run(api, chunks, data):
        assert chunk["query_start"] == pd.Timestamp("2010-01-01")
        assert chunk["real_bar_query_start_by_code"]["INDEX"] == pd.Timestamp("2010-01-01")
