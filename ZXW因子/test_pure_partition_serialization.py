"""月分区快速整理须保留原melt的值、null、主键、精度和拒绝溢出行为。"""
from pathlib import Path
import ast

import numpy as np
import pandas as pd
import polars as pl
from polars.testing import assert_frame_equal
import pytest


def converter():
    path = Path(__file__).with_name("纯技术面因子") / "将所有的技术面进行使用.py"
    node = next(n for n in ast.parse(path.read_text(encoding="utf-8-sig")).body
                if isinstance(n, ast.FunctionDef) and n.name == "_factor_month_to_long_polars")
    ns = dict(pd=pd, np=np, pl=pl, SIGNAL_KEY_COLUMNS=["time", "htsc_code"])
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    return ns[node.name]


def reference(frame, start, end):
    dates = pd.to_datetime(frame.index).floor("D")
    mask = (dates >= start) & (dates <= end)
    if not mask.any():
        return None
    selected = frame.loc[mask].copy()
    selected.index = dates[mask]
    selected.index.name = "time"
    data = selected.reset_index().melt(id_vars="time", var_name="htsc_code", value_name="value").drop_duplicates(["time", "htsc_code"], keep="last")
    if data.empty:
        return None
    return pl.from_pandas(data, include_index=False).with_columns(
        pl.col("time").cast(pl.Datetime), pl.col("htsc_code").cast(pl.Utf8),
        pl.col("value").cast(pl.Float32)).sort(["time", "htsc_code"])


@pytest.mark.parametrize("kind", ["float64", "float32", "int64", "Float64", "str", "bool", "duplicate_dates", "duplicate_codes", "empty_rows", "empty_columns"])
def test_conversion_preserves_original_contract(kind):
    frame = pd.DataFrame([[1., -0., np.nan], [0., 2., -3.], [np.nan, 4., 5.], [6., 7., 8.]],
        index=pd.to_datetime(["2026-10-29", "2026-10-30", "2026-11-02", "2026-11-03"]),
        columns=["中文", "000001.SZ", "881001.THS"])
    if kind in {"int64", "str", "bool"}:
        frame = frame.fillna(0).astype(kind)
    elif kind in {"float32", "Float64"}:
        frame = frame.astype(kind)
    elif kind == "duplicate_dates":
        frame = frame.iloc[[2, 0, 2, 3]]
    elif kind == "duplicate_codes":
        frame = frame.iloc[:, [1, 1, 2]]
    elif kind == "empty_rows":
        frame = frame.iloc[:0]
    elif kind == "empty_columns":
        frame = frame.iloc[:, :0]
    for month in pd.date_range("2026-10-01", periods=3, freq="MS"):
        end = month + pd.offsets.MonthEnd(0)
        expected, actual = reference(frame, month, end), converter()(frame, month, end)
        if expected is None:
            assert actual is None
        else:
            assert_frame_equal(actual, expected, check_exact=True)
            np.testing.assert_array_equal(np.signbit(actual["value"].to_numpy()), np.signbit(expected["value"].to_numpy()))


@pytest.mark.parametrize("value", [np.inf, -np.inf, 1e40])
def test_conversion_rejects_nonfinite_or_float32_overflow(value):
    day = pd.Timestamp("2026-11-13")
    with pytest.raises(FloatingPointError):
        converter()(pd.DataFrame({"000001.SZ": [value]}, index=[day]), day, day)
