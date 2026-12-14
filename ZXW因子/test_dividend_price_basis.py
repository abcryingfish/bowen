"""D22：原始现金分红/未复权价、切换日期和生成器传参回归。"""
import ast
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("dividend_basis_test", ROOT / "股票红利原始因子.py")
dividend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dividend)
YIELD = "realized_dividend_yield_ttm"
ADJUSTED_CASH = "cash_dividend_per_share_ttm_adjusted"


def events(dates, cash, bonus=None):
    return pd.DataFrame({
        "effective_date": pd.to_datetime(dates),
        "interest": cash,
        "stockBonus": [0.0] * len(cash) if bonus is None else bonus,
        "stockGift": [0.0] * len(cash),
        "htsc_code": ["000001.SZ"] * len(cash),
    })


def test_cash_is_not_adjusted_and_cutover_retains_legacy_formula():
    index = pd.to_datetime(["2026-04-30", "2026-05-06"])
    source = events(["2025-06-01", "2026-04-01", "2026-05-04"], [1.0, 0.0, 0.2], [0.0, 1.0, 0.0])
    out = dividend._calculate_code_factors(source, index, pd.Series([20.0, 20.0]), pd.Series([10.0, 10.0]))
    # 旧日为(1/2)/20；新日为(1+0.2)/10，不除送转倍率2。
    np.testing.assert_allclose(out[YIELD], [2.5, 12.0])
    np.testing.assert_allclose(out[ADJUSTED_CASH], [0.5, 0.7])


def test_original_ttm_boundaries_exclude_future_and_left_endpoint():
    index = pd.to_datetime(["2026-05-01"])
    source = events(["2025-05-01", "2025-05-02", "2026-05-01", "2026-05-02"], [1.0, 2.0, 3.0, 4.0])
    out = dividend._calculate_code_factors(source, index, pd.Series([100.0]), pd.Series([10.0]))
    assert out[YIELD][0] == pytest.approx(50.0)


def test_other_six_outputs_do_not_depend_on_new_price_input():
    index = pd.to_datetime(["2026-05-06", "2026-06-01"])
    source = events(["2022-01-01", "2023-01-01", "2024-01-01", "2025-06-01", "2026-05-01"], [0.1, 0.2, 0.3, 0.4, 0.5])
    left = dividend._calculate_code_factors(source, index, pd.Series([20.0, 20.0]), pd.Series([10.0, 10.0]))
    right = dividend._calculate_code_factors(source, index, pd.Series([20.0, 20.0]), pd.Series([30.0, 30.0]))
    for key in left:
        if key != YIELD:
            np.testing.assert_equal(left[key], right[key])
    np.testing.assert_allclose(left[YIELD], right[YIELD] * 3)


@pytest.mark.parametrize("price", [np.nan, np.inf, 0.0, -1.0])
def test_bad_unadjusted_price_stays_unknown(price):
    source = events(["2026-05-01"], [1.0])
    out = dividend._calculate_code_factors(source, pd.to_datetime(["2026-05-06"]), pd.Series([10.0]), pd.Series([price]))
    assert np.isnan(out[YIELD][0])


def test_no_cash_events_is_real_zero_only_with_valid_price():
    index = pd.to_datetime(["2026-04-30", "2026-05-06", "2026-05-07"])
    out = dividend._calculate_code_factors(events([], []), index, pd.Series([20.0] * 3), pd.Series([10.0, 10.0, np.nan]))
    np.testing.assert_equal(out[YIELD], [np.nan, 0.0, np.nan])


def test_raw_prices_are_required_only_for_new_dates():
    source = events(["2025-06-01"], [1.0])
    old = dividend._calculate_code_factors(source, pd.to_datetime(["2026-04-30"]), pd.Series([20.0]))
    assert old[YIELD][0] == pytest.approx(5.0)
    with pytest.raises(ValueError, match="未复权"):
        dividend._calculate_code_factors(source, pd.to_datetime(["2026-05-06"]), pd.Series([20.0]))


def test_generator_passes_raw_prices_and_alignment_does_not_fill_missing(monkeypatch):
    source = events(["2026-05-01"], [1.0])
    monkeypatch.setattr(dividend, "_read_events", lambda *args: source)
    path = ROOT / "ZXW策略技术因子生成.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "compute_selected_bundles")
    ns = {"pd": pd, "np": np, "_stock_source_code_set": {"000001.SZ", "000002.SZ"},
          "build_stock_dividend_raw_factor_bundle": dividend.build_stock_dividend_raw_factor_bundle}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    index = pd.to_datetime(["2026-05-06", "2026-05-07"])
    adjusted = pd.DataFrame(20.0, index=index, columns=["000001.SZ", "000002.SZ"])
    # 未复权价乱序且缺一个日期、一个代码，不能位置拼接或拿复权价补缺。
    raw = pd.DataFrame({"000001.SZ": [10.0]}, index=index[1:])
    raw_before = raw.copy(deep=True)
    _, outputs = ns["compute_selected_bundles"](
        adjusted, adjusted, adjusted, adjusted, adjusted,
        selected_bundles=["stock_dividend_raw"], unadjusted_close=raw,
    )
    result = outputs[0]["factor_dfs"][YIELD]
    assert result.loc[index[1], "000001.SZ"] == pytest.approx(10.0)
    assert np.isnan(result.loc[index[0], "000001.SZ"])
    assert result["000002.SZ"].isna().all()
    pd.testing.assert_frame_equal(raw, raw_before)

