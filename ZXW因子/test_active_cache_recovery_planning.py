"""活动路由决定恢复起点；闲置缓存不能回拉已完成日期。"""
import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import pandas as pd
import polars as pl
import pytest


SOURCE = Path(__file__).with_name("ZXW策略技术因子生成.py")


def helpers():
    wanted = {"_collect_active_cache_recovery_dates", "_extend_dependent_cache_recovery_dates",
              "build_factor_fill_plan", "_align_polars_schema", "_merge_preserve_old_values"}
    nodes = [n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    ns = dict(pd=pd, pl=pl, Optional=Optional,
              SECTOR_AGGREGATE_FACTOR_KEYS={"industry_pb_percentile_mcap"},
              _load_lookback_registry=lambda _: ({}, {}),
              _load_full_history_factor_keys=lambda _: set(),
              _get_factor_last_date=lambda **kw: kw["factor_last_dt_map"].get(kw["factor_cn_name"]))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns


def cache(day):
    return SimpleNamespace(previous_asof=day)


def collect(ns, target="2026-11-27", **overrides):
    options = dict(target_date=target,
        daily_caches={"macd": {"mac_total": cache("2026-11-23")},
                      "obv": {"obv": cache("2026-11-26")}},
        financial_caches={}, tdx_caches={}, hold_caches={},
        source_codes={"A"}, stock_codes={"A"}, aligned_keys={"mac_total"},
        alignment_start="2026-11-10",
        factor_last_dates={"mac_total": pd.Timestamp("2026-11-26"),
                           "obv": pd.Timestamp("2026-11-26")},
        allowed_factor_ids={"mac_total", "obv"}, sector_asof="2026-11-20")
    options.update(overrides)
    return ns["_collect_active_cache_recovery_dates"](**options)


@pytest.mark.parametrize("target,status,start", [
    ("2026-11-26", "up_to_date", None),
    ("2026-11-27", "stale", "2026-11-27"),
])
def test_idle_old_cache_does_not_recompute_published_dates(target, status, start):
    ns = helpers()
    recovery, inactive = collect(ns, target)
    assert "mac_total" not in recovery
    assert [(x["bundle"], x["factor"]) for x in inactive] == [("macd", "mac_total")]
    ns["_factor_cache_recovery_dates"] = recovery
    result = ns["build_factor_fill_plan"]({}, {"MAC": "mac_total", "OBV": "obv"},
        ["macd", "obv"], "2016-01-01", target, "unused", 20,
        available_factor_keys={"mac_total", "obv"},
        factor_last_dt_map={"mac_total": pd.Timestamp("2026-11-26"), "obv": pd.Timestamp("2026-11-26")})
    assert set(result.status) == {status}
    if start:
        assert set(result.write_start) == {pd.Timestamp(start)}
    else:
        assert result.write_start.isna().all()


def test_actual_uncommitted_active_states_still_restore_output_and_dependents():
    ns = helpers()
    recovery, _ = collect(ns, "2026-11-26",
        daily_caches={"obv": {"obv": cache("2026-11-25")}},
        financial_caches={"stock_growth_raw": {"growth": cache("2026-11-25")}},
        tdx_caches={"tdx_five_day_level6_no_concentration": cache("2026-11-25")},
        hold_caches={"total_buy_signal_adjusted": cache("2026-11-25")},
        allowed_factor_ids=None, sector_asof=None)
    assert set(recovery) >= {"obv", "growth", "tdx_signal_e", "tdx_signal_k", "tdx_signal_i",
                            "tdx_signal_r", "total_buy_signal", "super_strong_bottom",
                            "tdx_five_day_level6_no_concentration", "total_buy_signal_adjusted"}
    assert set(recovery.values()) == {pd.Timestamp("2026-11-25")}


@pytest.mark.parametrize("overrides", [
    {"source_codes": {"A", "ETF"}},
    {"source_codes": set()},
    {"factor_last_dates": {"mac_total": pd.Timestamp("2026-11-07")}},
    {"factor_last_dates": {}},
    {"alignment_start": None},
])
def test_legacy_or_mixed_route_caches_are_not_discarded(overrides):
    recovery, inactive = collect(helpers(), **overrides)
    assert recovery["mac_total"] == pd.Timestamp("2026-11-23")
    assert not inactive


def test_excluded_sectors_do_not_enter_recovery_but_active_sector_does():
    ns = helpers()
    recovery, _ = collect(ns)
    assert "industry_pb_percentile_mcap" not in recovery
    recovery, _ = collect(ns, allowed_factor_ids=None, source_codes={"A", "881001.THS"})
    assert recovery["industry_pb_percentile_mcap"] == pd.Timestamp("2026-11-20")


def test_aligned_name_does_not_disable_another_owner_or_internal_dependency():
    recovery, _ = collect(helpers(), daily_caches={"moving_average": {
        "ma_30": cache("2026-11-25"), "ma_60": cache("2026-11-25")}},
        allowed_factor_ids=None, sector_asof=None, aligned_keys={"mac_total", "ma_30", "ma_60"},
        factor_last_dates={key: pd.Timestamp("2026-11-26") for key in ("mac_total", "ma_30", "ma_60")},
        tdx_caches={"mac_total": cache("2026-11-25")})
    assert {"ma_30", "ma_60", "mac_total"} <= recovery.keys()


@pytest.mark.parametrize("scoped", [False, True])
def test_entry_wires_recovery_to_active_owner_and_skips_excluded_sector_file(tmp_path, scoped):
    ns = helpers()
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    start = next(i for i, n in enumerate(tree.body) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "_factor_cache_recovery_dates" for t in n.targets))
    stop = next(i for i in range(start, len(tree.body)) if isinstance(tree.body[i], ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "PREQUERY_PLAN_DF" for t in tree.body[i].targets))
    state = tmp_path / "_state"
    state.mkdir()
    # 范围外板块文件不能参与股票恢复规划，即使无法读取。
    (state / "sector_aggregate_latest_state.parquet").write_bytes(b"excluded")
    ns.update(Path=Path, SCOPED_RUN=scoped, FACTOR_LIBRARY_BASE_DIR=str(tmp_path),
        END_DATE="2026-11-26", _daily_checkpoint_caches={"macd": {"mac_total": cache("2026-11-23")}},
        _financial_event_caches={}, _tdx_state_caches={}, _total_buy_hold_caches={},
        PRODUCTION_SCOPE={"factor_ids": ["mac_total"]}, _source_code_set={"A"}, _stock_source_code_set={"A"},
        CLOSE_ALIGNED_FACTOR_KEYS={"mac_total"}, CLOSE_ALIGNMENT_START_DATE=pd.Timestamp("2026-11-10"),
        _load_factor_last_date_map=lambda _: {"mac_total": pd.Timestamp("2026-11-26")})
    exec(compile(ast.Module(body=tree.body[start:stop], type_ignores=[]), str(SOURCE), "exec"), ns)
    assert ns["_factor_cache_recovery_dates"] == {}
    assert len(ns["_inactive_recovery_checkpoints"]) == (0 if scoped else 1)


def test_ordinary_merge_preserves_existing_null_zero_and_new_security_same_day():
    ns = helpers()
    def frame(codes, values):
        return pl.DataFrame({"time": [pd.Timestamp("2026-11-26")] * len(codes),
                             "htsc_code": codes, "value": values})
    old = frame(["A", "B", "C"], [None, 0., 3.])
    new = frame(["A", "B", "C", "D"], [9., 7., None, 4.])
    actual = ns["_merge_preserve_old_values"](old, new)
    assert actual["htsc_code"].to_list() == ["A", "B", "C", "D"]
    assert actual["value"].to_list() == [None, 0., 3., 4.]
    assert ns["_merge_preserve_old_values"](actual, new).equals(actual)
