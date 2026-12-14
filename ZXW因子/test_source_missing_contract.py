"""真实异常输入不得被停牌补齐、删除或解释为零。"""
import ast
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import pytest


def helpers():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py")
    wanted = {"_build_execution_plan_market_frames", "_mask_technical_input_errors"}
    nodes = [n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    ns = {"np": np, "pd": pd, "Sequence": Sequence}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), ns)
    return ns


def test_observed_bad_price_stays_real_row_and_does_not_forward_fill():
    h = helpers()
    dates = pd.bdate_range("2026-11-02", periods=3)
    rows = [{"htsc_code": code, "time": day, "open": price, "high": price,
             "low": price, "close": price, "close_unadjusted": price, "volume": volume}
            for code, day, price, volume in [("A", dates[0], 10., 100.),
                ("A", dates[1], 0., np.nan), ("A", dates[2], np.nan, 50.),
                ("B", dates[0], 20., 100.), ("B", dates[2], 21., 100.)]]
    source = pd.DataFrame(rows).set_index(["htsc_code", "time"]).sort_index()
    result = h["_build_execution_plan_market_frames"](source, codes=["A", "B"],
                                                     query_start=dates[0], plan_end=dates[-1])
    assert result["valid_bar"]["A"].all()
    assert result["C"].loc[dates[1:], "A"].isna().all()
    assert pd.isna(result["V"].at[dates[1], "A"])
    assert not result["valid_bar"].at[dates[1], "B"]
    assert result["C"].at[dates[1], "B"] == 20.


def test_missing_price_is_unknown_but_valid_zero_signal_and_volume_are_preserved():
    h = helpers()
    dates = pd.bdate_range("2026-11-02", periods=3)
    C = pd.DataFrame([10., np.nan, 12.], index=dates, columns=["A"])
    V = pd.DataFrame(100., index=dates, columns=["A"])
    observed = pd.DataFrame(True, index=dates, columns=["A"])
    signals = pd.DataFrame(0., index=dates, columns=["A"])
    args = dict(C=C, H=C, L=C, V=V, valid_bar=observed)
    result = h["_mask_technical_input_errors"]("rsi_6", signals, owners=["rsi"], **args)
    assert result.iloc[0, 0] == 0.
    assert result.iloc[1:, 0].isna().all()
    volume = h["_mask_technical_input_errors"]("volume_ratio_20", signals, owners=["volume_drop"], **args)
    pd.testing.assert_frame_equal(volume, signals)
    fundamental = h["_mask_technical_input_errors"]("pb", signals, owners=["stock_fundamental_raw"], **args)
    pd.testing.assert_frame_equal(fundamental, signals)


@pytest.mark.parametrize("indicator", ["BOLL", "RSI", "AMA", "MFI"])
def test_pure_real_builders_keep_source_errors_unknown(indicator):
    import sys
    root = Path(__file__).resolve().parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from 纯技术面因子_bundle import iter_pure_technical_factor_bundles
    dates = pd.bdate_range("2025-01-02", periods=265)
    C = pd.DataFrame(10.+np.arange(len(dates))[:, None]*0.01, index=dates, columns=["A"])
    C.iloc[260] = 0.
    frames = dict(O=C.copy(), H=C*1.01, L=C*0.99, C=C, V=pd.DataFrame(100., index=dates, columns=["A"]))
    result = next(iter_pure_technical_factor_bundles(**frames, selected_indicators=[indicator],
        valid_bar=pd.DataFrame(True, index=dates, columns=["A"])))
    for frame in result["factor_dfs"].values():
        assert frame.iloc[260:].isna().all().all()


@pytest.mark.parametrize("factor", ["industry_pb_percentile_3y_mcap",
    "industry_pb_percentile_3y_median", "industry_pb_percentile_mcap",
    "industry_pb_percentile_median", "industry_profit_yoy_mcap", "industry_profit_yoy_median"])
def test_industry_aggregates_do_not_require_placeholder_prices(factor):
    dates = pd.bdate_range("2026-11-02", periods=3)
    prices = pd.DataFrame(np.nan, index=dates, columns=["881001.THS"])
    values = pd.DataFrame([0.1, 0.2, 0.0], index=dates, columns=prices.columns)
    result = helpers()["_mask_technical_input_errors"](factor, values,
        C=prices, H=prices, L=prices, V=prices,
        valid_bar=prices.notna(), owners=["momentum_common"])
    pd.testing.assert_frame_equal(result, values)


def test_price_mask_preserves_independent_output_columns():
    dates = pd.bdate_range("2026-11-02", periods=2)
    prices = pd.DataFrame([10., np.nan], index=dates, columns=["A"])
    values = pd.DataFrame({"A": [0., 0.], "881001.THS": [1., 2.]}, index=dates)
    result = helpers()["_mask_technical_input_errors"]("sector_return_20d", values,
        C=prices, H=prices, L=prices, V=prices,
        valid_bar=pd.DataFrame(True, index=dates, columns=prices.columns),
        owners=["momentum_common"])
    assert result.at[dates[0], "A"] == 0.
    assert pd.isna(result.at[dates[1], "A"])
    pd.testing.assert_series_equal(result["881001.THS"], values["881001.THS"])
