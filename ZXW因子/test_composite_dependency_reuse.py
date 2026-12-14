"""组合依赖已由同版历史/收盘值覆盖时，不再重复计算基础链路。"""
import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from 因子热缓存管理 import run_resumable_factor_batch


def load_compute(*, stocks, align, dependency_builder):
    source = Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    nodes = [n for n in ast.parse(source).body
             if isinstance(n, ast.FunctionDef) and n.name in
             {"_compute_selected_bundles_raw", "_compute_composite_checkpoint"}]
    ns = dict(pd=pd, np=np, _stock_source_code_set=set(stocks),
              CLOSE_ALIGNMENT_START_DATE=pd.Timestamp("2026-11-13"),
              _align_close_dependencies=align, run_resumable_factor_batch=run_resumable_factor_batch)
    def merge(output, frames, names):
        frames.update(output["factor_dfs"])
        names.update(output.get("factor_name_map", {}))
    ns["_merge_bundle_output"] = merge
    for name in ("build_d_class_factor_bundle", "build_kdj_factor_bundle",
                 "build_bottom_fishing_factor_bundle", "build_chip_structure_factor_bundle",
                 "build_moving_average_factor_bundle"):
        ns[name] = dependency_builder
    def composite(**kwargs):
        return {"factor_dfs": kwargs["precomputed_factors"].copy(), "factor_name_map": {}}
    ns.update(build_total_buy_signal_bundle=composite, build_tdx_bottom_alert_bundle=composite)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "generator_composite", "exec"), ns)
    return ns["_compute_selected_bundles_raw"]


@pytest.mark.parametrize("bundles", [["total_buy_signal"], ["tdx_bottom_alert"],
                                   ["total_buy_signal", "tdx_bottom_alert"]])
def test_stock_composite_uses_aligned_dependencies_without_recomputation(bundles):
    dates = pd.bdate_range("2026-11-12", periods=7)
    frame = pd.DataFrame(10., index=dates, columns=["000001.SZ", "000002.SZ"])
    calls = []
    def align(factors, **kwargs):
        calls.append(kwargs)
        for value in factors.values():
            value.iloc[:] = 2.
            value.iloc[2, 1] = np.nan
    def forbidden(**kwargs):
        raise AssertionError("重复计算了已被覆盖的基础依赖")
    compute = load_compute(stocks=frame.columns, align=align, dependency_builder=forbidden)
    selected, outputs = compute(frame, frame, frame, frame, frame, bundles,
                                alignment_dates={code: dates for code in frame},
                                target_factor_keys={"total_buy_signal"})
    assert selected == set(bundles)
    assert len(calls) == 1 and len(outputs) == len(bundles)
    assert calls[0]["target_factor_keys"] == {"total_buy_signal"}
    assert all(output["factor_dfs"]["mac_total"].iloc[0, 0] == 2 for output in outputs)
    assert all(pd.isna(output["factor_dfs"]["mac_total"].iloc[2, 1]) for output in outputs)


@pytest.mark.parametrize("columns,day,bundles,provide_dates", [
    (["000001.SH"], "2026-11-20", ["total_buy_signal"], True),
    (["000001.SZ", "000001.SH"], "2026-11-20", ["total_buy_signal"], True),
    (["000001.SZ"], "2026-11-12", ["total_buy_signal"], True),
    (["000001.SZ"], "2026-11-20", ["macd", "total_buy_signal"], True),
    (["000001.SZ"], "2026-11-20", ["total_buy_signal"], False),
])
def test_other_scopes_keep_original_dependency_path(columns, day, bundles, provide_dates):
    dates = pd.DatetimeIndex([day])
    frame = pd.DataFrame(10., index=dates, columns=columns)
    def original(**kwargs):
        raise RuntimeError("original_dependency_path")
    compute = load_compute(stocks=["000001.SZ"], align=lambda *a, **k: None,
                           dependency_builder=original)
    with pytest.raises(RuntimeError, match="original_dependency_path"):
        compute(frame, frame, frame, frame, frame, bundles,
                alignment_dates={code: dates for code in columns} if provide_dates else None)
