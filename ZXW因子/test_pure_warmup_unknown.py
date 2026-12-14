"""D25：预热占位零转未知，保留成熟零、真实日期和AMA已核验状态。"""
import ast
import inspect
from pathlib import Path
import sys
import textwrap

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import 纯技术面因子_bundle as pure
from 纯技术面因子.AMA import commit_ama_state_cache


def frames(count=160, start="2026-05-04"):
    dates = pd.bdate_range(start, periods=count)
    x = np.arange(count, dtype=float)
    c = 30 + .04 * x + np.sin(x / 3)
    return {key: pd.DataFrame({"A": data}, index=dates) for key, data in
            {"O": c + .1, "H": c + .6, "L": c - .6, "C": c, "V": 1000 + x}.items()}


@pytest.mark.parametrize("indicator", pure.INDICATOR_NAMES)
def test_warmup_contract_matches_existing_default_formula(indicator):
    method = getattr(pure, indicator).get_factor_matrices
    defaults = {k: v.default for k, v in inspect.signature(method).parameters.items()
                if v.default is not inspect.Parameter.empty}
    tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
    spans = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"min_period", "skip_rows", "min_valid"}:
                    defaults[target.id] = eval(compile(ast.Expression(node.value), "<warmup>", "eval"),
                                               {"__builtins__": {}, "max": max}, defaults)
                if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute) and target.value.attr == "iloc" and isinstance(target.slice, ast.Slice):
                    spans.append(eval(compile(ast.Expression(target.slice.upper), "<warmup>", "eval"),
                                      {"__builtins__": {}, "max": max}, defaults))
    assert spans and set(spans) == {pure._PURE_WARMUP_ROWS[indicator]}


@pytest.mark.parametrize("indicator", pure.INDICATOR_NAMES)
def test_only_initial_placeholder_values_change(indicator):
    data = frames()
    count = pure._PURE_WARMUP_ROWS[indicator]
    raw = pure._compute_indicator(indicator, **data, H_adj=data["H"], L_adj=data["L"], C_adj=data["C"])
    actual = next(pure.iter_pure_technical_factor_bundles(**data, selected_indicators=[indicator]))["factor_dfs"]
    mature_zero_seen = False
    for key, frame in actual.items():
        source = raw[key[len(indicator) + 1:]]
        assert frame.iloc[:count].isna().all().all(), key
        pd.testing.assert_frame_equal(frame.iloc[count:], source.iloc[count:], check_exact=True)
        mature_zero_seen |= source.iloc[count:].eq(0).to_numpy().any()
    assert mature_zero_seen


def test_absent_dates_do_not_mature_new_stock_and_damaged_bar_keeps_position():
    dates = pd.bdate_range("2026-05-04", periods=35)
    observed = pd.DataFrame({"A": True, "B": True}, index=dates)
    observed.iloc[10:20, 0] = False
    eligible = pure._pure_warmup_eligible("ADX", observed)
    assert not eligible.iloc[-1]["A"]
    assert eligible.iloc[-1]["B"]
    # 第29根真实K线开始合格；字段质量不改变“原始行存在”掩码。
    assert not eligible.iloc[27]["B"] and eligible.iloc[28]["B"]


def test_old_dates_retain_original_output_values():
    data = frames(100, "2026-04-01")
    actual = next(pure.iter_pure_technical_factor_bundles(**data, selected_indicators=["DEMA"]))["factor_dfs"]
    raw = pure.DEMA().get_factor_matrices(data["O"], data["H"], data["L"], data["C"], data["V"])
    old = data["C"].index <= pd.Timestamp("2026-04-30")
    for key, result in actual.items():
        pd.testing.assert_frame_equal(result.loc[old], raw[key[5:]].loc[old], check_exact=True)
        assert result.iloc[np.flatnonzero(~old)[0]:40].isna().all().all()


def test_ama_new_state_unknown_but_mature_cached_tail_not_rewarmed(tmp_path):
    data = frames(80)
    path = tmp_path / "ama.parquet"
    def calculate(values, cache):
        return next(pure.iter_pure_technical_factor_bundles(**values, selected_indicators=["AMA"],
                                                         ama_state_cache_path=cache))["factor_dfs"]
    initial = calculate({k: v.iloc[:40] for k, v in data.items()}, path)
    for frame in initial.values():
        assert frame.iloc[:20].isna().all().all()
    commit_ama_state_cache(path)
    state_before = path.read_bytes()
    tail = calculate({k: v.iloc[39:42] for k, v in data.items()}, path)
    expected = calculate({k: v.iloc[:42] for k, v in data.items()}, tmp_path / "full.parquet")
    assert path.read_bytes() == state_before
    for key, frame in tail.items():
        pd.testing.assert_frame_equal(frame.iloc[-2:], expected[key].iloc[-2:], check_exact=True)


@pytest.mark.parametrize("writer_path", [
    "ZXW策略技术因子生成.py",
    "纯技术面因子/将所有的技术面进行使用.py",
])
def test_warmup_unknown_is_searchable_parquet_null_not_zero(tmp_path, writer_path):
    """用真实因子输出走两个整理入口，确保SQL可检索NULL且成熟真0不丢。"""
    import duckdb
    import polars as pl

    source = Path(__file__).resolve().parent / writer_path
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_factor_month_to_long_polars")
    ns = dict(pd=pd, np=np, pl=pl, SIGNAL_KEY_COLUMNS=["time", "htsc_code"])
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), ns)
    data = frames(80)
    output = next(pure.iter_pure_technical_factor_bundles(
        **data, selected_indicators=["ADX"]))["factor_dfs"]
    frame = next(f for f in output.values() if f.iloc[28:].eq(0).to_numpy().any())
    converted = ns["_factor_month_to_long_polars"](
        frame, frame.index.min(), frame.index.max())
    path = tmp_path / "factor_values.parquet"
    converted.write_parquet(path)
    stored = pl.read_parquet(path)
    expected_null = int(frame.isna().to_numpy().sum())
    expected_zero = int(frame.eq(0).to_numpy().sum())
    assert expected_null == 28 and expected_zero > 0
    assert stored.height == len(frame)
    assert stored["value"].null_count() == expected_null
    assert stored["value"].is_nan().sum() == 0
    assert stored.filter(pl.col("value") == 0).height == expected_zero
    with duckdb.connect(config={"threads": 1}) as con:
        actual_null = con.execute(
            "SELECT COUNT(*) FROM read_parquet(?) WHERE value IS NULL", [str(path)]).fetchone()[0]
        actual_zero = con.execute(
            "SELECT COUNT(*) FROM read_parquet(?) WHERE value = 0", [str(path)]).fetchone()[0]
    assert actual_null == expected_null and actual_zero == expected_zero
