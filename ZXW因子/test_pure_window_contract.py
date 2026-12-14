"""纯技术全历史读取与增量写入边界的回归。"""
import ast
from pathlib import Path
from typing import Sequence

import pandas as pd
import numpy as np
import pytest


def test_pure_registry_and_incremental_plan_keep_fixed_calculation_origin():
    root = Path(__file__).resolve().parent
    source = root / "纯技术面因子_bundle.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body if
             (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and
              t.id in {"BUNDLE_ID", "DEFAULT_LOOKBACK_DAYS"} for t in node.targets))
             or (isinstance(node, ast.FunctionDef) and node.name == "get_factor_lookback_config")]
    ns = {"get_factor_catalog": lambda: {"factor_name_map": {"a": "MACD_signal", "b": "BOLL_signal", "c": "AMA_signal"}}}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), ns)
    config = ns["get_factor_lookback_config"]()
    assert set(config["factor_lookback_days"].values()) == {50000}
    planner = root / "纯技术面因子/将所有的技术面进行使用.py"
    nodes = [n for n in ast.parse(planner.read_text(encoding="utf-8-sig")).body
             if isinstance(n, ast.FunctionDef) and n.name in {"_normalize_date", "build_incremental_plan"}]
    ns = {"pd": pd, "Sequence": Sequence}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(planner), "exec"), ns)
    keys = list(config["factor_lookback_days"])
    result = ns["build_incremental_plan"](factor_ids=keys,
        storage_summary={key: {"last_dt": "2026-11-12", "codes": {"600519.SH"},
                              "coverage_codes": {"600519.SH"}} for key in keys},
        available_codes={"600519.SH"}, start_date="2010-01-01", end_date="2026-11-13",
        lookback_config=config, required_end_date_codes={"600519.SH"})
    assert result.compute_start.eq(pd.Timestamp("2010-01-01")).all()
    assert result.save_start.eq(pd.Timestamp("2026-11-13")).all()


def test_technical_registry_cannot_confuse_calendar_budget_with_real_bars():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py")
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8-sig")).body
             if isinstance(node, ast.FunctionDef) and node.name == "_load_lookback_registry"]
    technical = ["donchian_lower", "boll_strategy", "moving_average", "volume_drop",
                 "momentum_common", "low_volatility", "liquidity", "hong_bottom_fishing"]
    loaders = {key: (lambda key=key: {"bundle_lookback_days": 30,
               "factor_lookback_days": {key+"_value": 20}}) for key in technical}
    loaders["stock_market_data"] = lambda: {"bundle_lookback_days": 0,
                                           "factor_lookback_days": {"turnover_rate": 0}}
    ns = {"BUNDLE_LOOKBACK_LOADERS": loaders, "pd": pd}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), ns)
    bundles, fields = ns["_load_lookback_registry"]([*technical, "stock_market_data"])
    for key in technical:
        assert bundles[key] == fields[key+"_value"] == 50000
    assert bundles["stock_market_data"] == fields["turnover_rate"] == 0


def test_explicit_factor_repair_does_not_rebuild_unrelated_label_library():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py")
    assignment = next(n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
                      if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name)
                      and t.id == "_PEAK_VALLEY_V2_NEEDS_REFRESH" for t in n.targets))
    code = compile(ast.Module(body=[assignment], type_ignores=[]), str(source), "exec")
    for repair, targets, needed, expected in [(True, ["rsi_6"], True, False),
            (False, None, True, True), (True, None, True, False), (False, None, False, False)]:
        ns = {"REPAIR_MODE": repair, "TARGET_FACTORS": targets,
              "SCOPED_RUN": repair,
              "_peak_valley_v2_refresh_plan": {"needs_refresh": needed}}
        exec(code, ns)
        assert ns["_PEAK_VALLEY_V2_NEEDS_REFRESH"] == expected


def test_segment_batch_preserves_order_index_pre_event_and_no_event_prices():
    source=Path(__file__).with_name("纯技术面因子")/"将所有的技术面进行使用.py"
    node=next(n for n in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(n,ast.FunctionDef) and n.name=="_apply_segment_backward")
    factors={"A":pd.Series([2.,3.],index=pd.to_datetime(["2026-11-12","2026-11-16"]))}
    ns=dict(Path=Path,pd=pd,np=np,_load_segment_factor_series=lambda *_:factors)
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),"exec"),ns)
    data=pd.DataFrame(dict(htsc_code=["A","B","A","A"],
        time=pd.to_datetime(["2026-11-16","2026-11-16","2026-11-10","2026-11-13"]),
        open=[10.,20.,30.,np.nan],high=[11.,21.,31.,41.],low=[9.,19.,29.,39.],
        close=[10.5,20.5,30.5,40.5],volume=[1.,2.,3.,4.]),index=[9,3,25,17])
    expected=data.copy();expected[["open","high","low","close"]]=expected[["open","high","low","close"]].mul([3.,1.,1.,2.],axis=0)
    result,count=ns["_apply_segment_backward"](data,Path("unused"),pd.Timestamp("2010-01-01"),pd.Timestamp("2026-11-16"))
    pd.testing.assert_frame_equal(result,expected,check_exact=True);assert count==3
    data.loc[9,"high"]=1e308
    with pytest.raises(FloatingPointError,match="价格溢出"):
        ns["_apply_segment_backward"](data,Path("unused"),pd.Timestamp("2010-01-01"),pd.Timestamp("2026-11-16"))
