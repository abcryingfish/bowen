"""增量窗口、重复计算与状态倒退的回归验证。"""
import ast
import importlib
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent
sys.path.append(str(ROOT))
spec = importlib.util.spec_from_file_location("ama_replay_test_module", ROOT / "纯技术面因子/AMA.py")
ama = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ama)


def prices(rows=240):
    x = np.arange(rows)
    return pd.DataFrame({"000001.SZ": 100 + x * .07 + 3 * np.sin(x / 7)},
                        index=pd.bdate_range("2025-01-02", periods=rows))


def test_ama_same_day_returns_cached_result_without_advancing(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    expected = ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    before = path.read_bytes()
    actual = ama.build_ama_factor_matrices_with_state(close.iloc[-40:], state_cache_path=path)
    for key in expected:
        np.testing.assert_allclose(actual[key].iloc[-1], expected[key].iloc[-1], atol=1e-12)
    ama.commit_ama_state_cache(path)
    assert path.read_bytes() == before


def test_date_batches_never_publish_preheat_rows():
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [n for n in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef) and n.name == "_split_execution_batches_by_window"]
    namespace = {"pd": pd, "MAX_COMPUTE_WINDOW_YEARS": 2, "LOOKBACK_BUFFER_DAYS": 35,
                 "START_DATE": "2010-01-01", "FULL_HISTORY_START_DATE": "2010-01-01"}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    plan = dict(plan_start=pd.Timestamp("2010-01-01"), plan_end=pd.Timestamp("2016-03-01"),
                write_start=pd.Timestamp("2010-01-01"), lookback_days=400)
    chunks = namespace["_split_execution_batches_by_window"]([plan])
    for previous, current in zip(chunks, chunks[1:]):
        assert current["write_start"] == previous["plan_end"] + pd.Timedelta(days=1)
        assert current["query_start"] < current["write_start"]
    dates = [d for chunk in chunks for d in pd.date_range(chunk["write_start"], chunk["plan_end"])]
    assert pd.DatetimeIndex(dates).equals(pd.date_range(plan["write_start"], plan["plan_end"]))


@pytest.mark.parametrize("scope,read_start", [
    ("stock_canonical_close", "2026-11-21"),
    ("stock_composite_incremental", "2026-11-18"),
    ("daily_checkpoint:macd", "2026-11-21"),
    ("daily_checkpoint:moving_average", "2025-03-01"),
])
def test_weekend_split_preserves_verified_state_read_boundary(scope, read_start):
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [n for n in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef) and n.name == "_split_execution_batches_by_window"]
    namespace = dict(pd=pd, MAX_COMPUTE_WINDOW_YEARS=2, LOOKBACK_BUFFER_DAYS=20,
                     START_DATE="2010-01-01")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    plan = dict(plan_start=pd.Timestamp("2026-11-21"), plan_end=pd.Timestamp("2026-11-23"),
                write_start=pd.Timestamp("2026-11-21"), query_start=pd.Timestamp(read_start),
                scope=scope, lookback_days=0, requires_full_history=False)
    chunks = namespace["_split_execution_batches_by_window"]([plan])
    assert len(chunks) == 1
    assert chunks[0]["query_start"] == pd.Timestamp(read_start)
    assert chunks[0]["write_start"] == pd.Timestamp("2026-11-21")
    assert plan["query_start"] == pd.Timestamp(read_start)


def test_ama_overlap_anchor_and_new_day_equal_full(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    ama.build_ama_factor_matrices_with_state(close.iloc[:-1], state_cache_path=path)
    ama.commit_ama_state_cache(path)
    actual = ama.build_ama_factor_matrices_with_state(close.iloc[-40:], state_cache_path=path)
    expected = ama.build_ama_factor_matrices_with_state(close, state_cache_path=tmp_path / "full.parquet")
    for key in expected:
        np.testing.assert_allclose(actual[key].iloc[-2:], expected[key].iloc[-2:], atol=1e-12)


def test_ama_historical_replay_cannot_regress_state(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    before = path.read_bytes()
    ama.build_ama_factor_matrices_with_state(close.iloc[:-40], state_cache_path=path)
    ama.commit_ama_state_cache(path)
    assert path.read_bytes() == before


def test_ama_changed_overlap_rejected(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    ama.build_ama_factor_matrices_with_state(close.iloc[:-1], state_cache_path=path)
    ama.commit_ama_state_cache(path)
    revised = close.iloc[-40:].copy()
    revised.iloc[-3, 0] += 5
    with pytest.raises(ValueError, match="历史输入"):
        ama.build_ama_factor_matrices_with_state(revised, state_cache_path=path)


@pytest.mark.parametrize("module,keys", [
    ("OBV因子", ["obv", "obv_position_ratio", "obv_volatility", "obv_total_score"]),
    ("RSI", ["rsi_120", "rsi_6_cross_up_rsi_12"]),
    ("KDJ因子", ["k_value", "r_condition"]),
    ("卖出MACD", ["green_bar", "mac_sell_total"]),
    ("洪抄底", ["hong_historical_bottom", "hong_bottom_fishing_score"]),
    ("动态波动率通道", ["dynamic_vol_channel", "dynamic_vol_break_down"]),
])
def test_long_memory_factors_use_fixed_origin(module, keys):
    config = importlib.import_module(module).get_factor_lookback_config()
    for key in keys:
        assert config["factor_lookback_days"][key] >= 10000
        assert key in config["full_history_factor_keys"]


def test_composite_registry_inherits_dependency_history():
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name == "_load_lookback_registry"]
    loaders = {"kdj": importlib.import_module("KDJ因子").get_factor_lookback_config,
               "rsi": importlib.import_module("RSI").get_factor_lookback_config}
    for bundle in ("total_buy_signal", "tdx_bottom_alert", "sell_factor_volume", "total_sell_pair_test"):
        loaders[bundle] = lambda: {"bundle_lookback_days": 1300, "factor_lookback_days": {"result": 1300}}
    namespace = {"BUNDLE_LOOKBACK_LOADERS": loaders, "pd": pd}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    for bundle in ("total_buy_signal", "tdx_bottom_alert", "sell_factor_volume", "total_sell_pair_test"):
        groups, factors = namespace["_load_lookback_registry"]([bundle])
        assert groups[bundle] == factors["result"] == 50000


def test_ama_history_gap_routes_to_full_replay():
    source = ROOT / "纯技术面因子/将所有的技术面进行使用.py"
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name == "_ama_requires_full_replay"]
    namespace = {"pd": pd}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    plan = pd.DataFrame([{"indicator": "AMA", "status": "stale", "save_start": "2026-11-13", "missing_codes": ()}])
    states = {"000001.SZ": {"last_dt": "2026-11-13"}}
    assert namespace["_ama_requires_full_replay"](plan, states)
    plan.loc[0, "save_start"] = "2026-11-16"
    assert not namespace["_ama_requires_full_replay"](plan, states)


def test_total_sell_registry_keeps_two_layer_high_low_warmup():
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name == "_load_lookback_registry"]
    loaders = {key: importlib.import_module(module).get_factor_lookback_config
               for key, module in [("total_sell_signal", "总卖出信号"),
                                   ("new_hl_ratio", "新HL占比"), ("boll_strategy", "布林带策略")]}
    namespace = {"BUNDLE_LOOKBACK_LOADERS": loaders, "pd": pd}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    groups, factors = namespace["_load_lookback_registry"](["total_sell_signal"])
    assert groups["total_sell_signal"] >= 120
    assert factors["total_sell_signal"] >= 120


def test_ama_uniform_price_scale_keeps_signals(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    expected = ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    actual = ama.build_ama_factor_matrices_with_state(close.iloc[-40:] * 1.2, state_cache_path=path)
    for key in expected:
        np.testing.assert_allclose(actual[key].iloc[-1], expected[key].iloc[-1], atol=1e-12)


@pytest.mark.parametrize("rows", [1, 5, 11, 20, 21, 24])
def test_ama_new_stock_repeated_day(tmp_path, rows):
    close = prices(rows)
    path = tmp_path / "ama.parquet"
    expected = ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    actual = ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    for key in expected:
        np.testing.assert_allclose(actual[key].iloc[-1], expected[key].iloc[-1], atol=1e-12)


def test_ama_invalid_version_can_rebuild_same_day(tmp_path):
    close = prices()
    path = tmp_path / "ama.parquet"
    ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    stored = pd.read_parquet(path)
    stored["algorithm_version"] = "old_invalid_version"
    stored.to_parquet(path, index=False)
    ama.build_ama_factor_matrices_with_state(close, state_cache_path=path)
    ama.commit_ama_state_cache(path)
    assert ama.load_ama_state_cache(path)["000001.SZ"]["algorithm_version"] == ama.AMA_STATE_ALGORITHM_VERSION


def test_full_history_read_does_not_create_empty_old_write_batches():
    from typing import Optional
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name == "build_factor_fill_plan"]
    namespace = {"pd": pd, "Optional": Optional,
                 "_load_lookback_registry": lambda _: ({"obv": 50000}, {"obv": 50000}),
                 "_load_full_history_factor_keys": lambda _: {"obv"},
                 "_get_factor_last_date": lambda **_: pd.Timestamp("2026-11-12")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    plan = namespace["build_factor_fill_plan"](
        {"obv": pd.DataFrame()}, {"OBV": "obv"}, ["obv"], "2016-01-01", "2026-11-13", "unused", 20)
    assert plan.loc[0, "plan_start"] == plan.loc[0, "write_start"] == pd.Timestamp("2026-11-13")
    namespace['_get_factor_last_date']=lambda **_:pd.Timestamp('2026-11-23')
    namespace['_factor_cache_recovery_dates']={'obv':pd.Timestamp('2026-11-20')}
    resumed=namespace['build_factor_fill_plan'](
        {'obv':pd.DataFrame()},{'OBV':'obv'},['obv'],'2016-01-01','2026-11-23','unused',20)
    assert resumed.loc[0,'status']=='stale'
    assert resumed.loc[0,'write_start']==pd.Timestamp('2026-11-21')


def test_full_history_origin_survives_write_window_split():
    source = ROOT / "ZXW策略技术因子生成.py"
    nodes = [node for node in ast.parse(source.read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name == "_split_execution_batches_by_window"]
    namespace = {"pd": pd, "START_DATE": "2016-01-01", "FULL_HISTORY_START_DATE": "2010-01-01",
                 "MAX_COMPUTE_WINDOW_YEARS": 2, "LOOKBACK_BUFFER_DAYS": 20}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    result = namespace["_split_execution_batches_by_window"]([
        {"plan_start": pd.Timestamp("2025-01-01"), "plan_end": pd.Timestamp("2026-11-13"),
         "lookback_days": 50000}])
    assert result[0]["query_start"] == pd.Timestamp("2010-01-01")
    assert result[0]["plan_start"] == pd.Timestamp("2025-01-01")


def test_stoch_smoothing_is_independent_of_prefix():
    from 纯技术面因子.STOCH import STOCH
    rng = np.random.default_rng(25)
    frame = pd.DataFrame(rng.uniform(0, 100, size=(900, 3)))
    actual = STOCH._window_mean(frame.iloc[700:], 3)
    expected = STOCH._window_mean(frame, 3).iloc[702:]
    pd.testing.assert_frame_equal(actual.iloc[2:], expected, check_exact=True)
    np.testing.assert_allclose(expected, frame.rolling(3).mean().iloc[702:], atol=1e-12)


def test_boll_stagnation_uses_equivalent_local_slope():
    from 纯技术面因子.BOLL import BOLL
    c = prices(900)
    analyzer = BOLL()
    outputs = []
    for data in (c, c.iloc[600:]):
        _, middle, _, width, _ = analyzer.get_boll_components(data)
        outputs.append(analyzer.volatility_signals(width, middle, price_matrix=data)["stagnation"])
    pd.testing.assert_frame_equal(outputs[0].iloc[-30:], outputs[1].iloc[-30:], check_exact=True)


def test_ma_cross_rechecks_roundoff_without_changing_threshold():
    from 均线因子 import _cross_down_ma_pair
    c = pd.DataFrame({"A": [2.] * 10 + [1., 3.]})
    short, long = c.rolling(5, min_periods=1).mean(), c.rolling(10, min_periods=1).mean()
    expected = _cross_down_ma_pair(c, short, long, 5, 10)
    perturbed = long + np.finfo(float).eps
    actual = _cross_down_ma_pair(c, short, perturbed, 5, 10)
    pd.testing.assert_frame_equal(expected, actual)


def test_hong_new_listing_does_not_count_prelisting_rows():
    from 洪抄底 import build_bottom_fishing_factor_bundle
    index = pd.RangeIndex(1200)
    close = pd.DataFrame({"OLD": np.linspace(20., 10., 1200),
                          "NEW": [np.nan] * 1170 + list(np.linspace(15., 10., 30))}, index=index)
    batch = build_bottom_fishing_factor_bundle(close, close * 1.01, close * .99, close)["factor_dfs"]
    one = close.loc[1170:, ["NEW"]]
    expected = build_bottom_fishing_factor_bundle(one, one * 1.01, one * .99, one)["factor_dfs"]
    for key in expected:
        pd.testing.assert_frame_equal(batch[key].loc[one.index, one.columns], expected[key])
    assert not batch["hong_historical_bottom"]["NEW"].any()
    assert not batch["hong_near_historical_bottom"]["NEW"].any()
    assert not batch["hong_major_bottom"]["NEW"].any()
    assert batch["hong_small_bottom"].loc[1199, "NEW"]


@pytest.mark.parametrize("module, function, fields", [
    ("KDJ因子", "build_kdj_factor_bundle", "OHLC"),
    ("OBV因子", "build_obv_factor_bundle", "CV"),
    ("新HL占比", "build_new_hl_ratio_factor_bundle", "C"),
    ("抄底因子", "build_bottom_fishing_factor_bundle", "OHLC"),
])
def test_stateless_real_bars_ignore_prelisting_padding(module, function, fields):
    from valid_bar_utils import compute_bundles_with_valid_bar
    c = prices(160).rename(columns={"000001.SZ": "OLD"})
    c["NEW"] = c.OLD.where(np.arange(len(c)) >= 80)
    frames = dict(O=c, H=c*1.01, L=c*.99, C=c, V=c*100)
    fn = getattr(importlib.import_module(module), function)
    def raw(O,H,L,C,V,selected_bundles,T=None,enable_bottom_cache=True,valid_bar=None):
        data = dict(O=O,H=H,L=L,C=C,V=V)
        return {module}, [fn(**{key:data[key] for key in fields})]
    _, bundles = compute_bundles_with_valid_bar(raw, **frames, selected_bundles=[module],
        valid_bar=c.notna(), compact_leading=True)
    one = {key:value.iloc[80:][["NEW"]] for key,value in frames.items() if key in fields}
    expected = fn(**one)["factor_dfs"]
    for key, frame in expected.items():
        pd.testing.assert_frame_equal(bundles[0]["factor_dfs"][key].loc[frame.index, frame.columns].astype(float),
                                      frame.astype(float), atol=1e-10, rtol=1e-10)


@pytest.mark.parametrize("rows", [0, 1, 5, 10])
def test_ama_uncached_short_listing_returns_warmup(rows):
    components = ama.AMA().get_ama_components(prices(rows))
    assert len(components["ama_line"]) == rows
    assert components["ama_line"].eq(0).all().all()
