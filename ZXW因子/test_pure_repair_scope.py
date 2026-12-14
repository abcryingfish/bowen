"""定向历史修复必须保留范围外股票、日期及原始分片。"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Sequence
import ast
import hashlib
import os
import re
import time
import uuid

import pandas as pd
import polars as pl
from polars.testing import assert_frame_equal
import pytest


def source_path():
    return Path(os.environ.get("PURE_REPAIR_TEST_SOURCE", str(
        Path(__file__).with_name("纯技术面因子") / "将所有的技术面进行使用.py")))


def functions():
    path = source_path()
    names = {"_normalize_date", "_factor_root", "_read_signal_parquet", "_write_parquet_atomic",
             "_compact_month", "compact_signal_daily_parts"}
    nodes = [n for n in ast.parse(path.read_text(encoding="utf-8-sig")).body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == names
    ns = dict(Path=Path, Sequence=Sequence, pd=pd, pl=pl, os=os, time=time, uuid=uuid,
              ThreadPoolExecutor=ThreadPoolExecutor, as_completed=as_completed,
              SIGNAL_KEY_COLUMNS=["time", "htsc_code"], FACTOR_PATH_INVALID_CHARS=re.compile(r'[\\/:*?"<>|]'))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns


def fixture(folder, month=11, new_value=30.):
    folder.mkdir(parents=True)
    dates = pd.to_datetime([f"2026-{month:02}-11", f"2026-{month:02}-12", f"2026-{month:02}-13"])
    rows = [(day.to_pydatetime(), code, float(i + 1))
            for code in ["000001.SZ", "000002.SZ"] for i, day in enumerate(dates)]
    before = pl.DataFrame(rows, schema=[("time", pl.Datetime), ("htsc_code", pl.String), ("value", pl.Float32)], orient="row").sort(["time", "htsc_code"])
    part = pl.DataFrame({"time": [dates[1].to_pydatetime()], "htsc_code": ["000001.SZ"], "value": [new_value]},
                        schema={"time": pl.Datetime, "htsc_code": pl.String, "value": pl.Float32})
    before.write_parquet(folder / "merged.parquet")
    part.write_parquet(folder / "part_test.parquet")
    return before, part, dates[1]


@pytest.mark.parametrize("new_value", [30., None])
def test_target_repair_preserves_other_stocks_and_dates(tmp_path, new_value):
    before, part, day = fixture(tmp_path / "month", new_value=new_value)
    functions()["_compact_month"](tmp_path / "month", overwrite=True, replace_start=day,
                                  replace_end=day, replace_codes=["000001.SZ"])
    expected = pl.concat([before.filter(~((pl.col("time") == day) & (pl.col("htsc_code") == "000001.SZ"))), part]).sort(["time", "htsc_code"])
    assert_frame_equal(pl.read_parquet(tmp_path / "month/merged.parquet"), expected, check_exact=True)


@pytest.mark.parametrize("workers", [1, 2])
def test_parallel_and_serial_compaction_keep_code_scope(tmp_path, workers):
    expected = []
    for month in [10, 11]:
        folder = tmp_path / f"factor=sample/year=2026/month={month:02}"
        before, part, _ = fixture(folder, month)
        expected.append((folder, pl.concat([before.filter(pl.col("htsc_code") != "000001.SZ"), part]).sort(["time", "htsc_code"])))
    touched, parts = functions()["compact_signal_daily_parts"](
        tmp_path, factor_names=["sample"], workers=workers, overwrite=True,
        replace_start=pd.Timestamp("2026-10-01"), replace_end=pd.Timestamp("2026-11-30"),
        replace_codes=["000001.SZ"])
    assert (touched, parts) == (2, 2)
    for folder, wanted in expected:
        assert_frame_equal(pl.read_parquet(folder / "merged.parquet"), wanted, check_exact=True)


def test_global_repair_keeps_original_date_scope(tmp_path):
    before, part, day = fixture(tmp_path / "month")
    functions()["_compact_month"](tmp_path / "month", overwrite=True, replace_start=day, replace_end=day)
    expected = pl.concat([before.filter(pl.col("time") != day), part]).sort(["time", "htsc_code"])
    assert_frame_equal(pl.read_parquet(tmp_path / "month/merged.parquet"), expected, check_exact=True)


@pytest.mark.parametrize("codes", [[], ["000002.SZ"]])
def test_bad_scope_stops_before_changing_files(tmp_path, codes):
    folder = tmp_path / "month"
    _, _, day = fixture(folder)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.parquet")}
    with pytest.raises(ValueError):
        functions()["_compact_month"](folder, overwrite=True, replace_start=day, replace_end=day, replace_codes=codes)
    assert before == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.parquet")}


def test_cli_repair_forwards_explicit_codes_and_global_default():
    tree = ast.parse(source_path().read_text(encoding="utf-8-sig"))
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run")
    repair = [n for n in ast.walk(run) if isinstance(n, ast.Call)
              and isinstance(n.func, ast.Name) and n.func.id == "compact_signal_daily_parts"
              and any(k.arg == "overwrite" and isinstance(k.value, ast.Name)
                      and k.value.id == "repair_mode" for k in n.keywords)]
    assert len(repair) == 3  # 原入口，以及独立增量的提前完成和混合AMA收尾。
    for call in repair:
        keyword = next(k for k in call.keywords if k.arg == "replace_codes")
        expr = compile(ast.Expression(keyword.value), str(source_path()), "eval")
        assert eval(expr, {"repair_mode": True, "target_codes": ["000001.SZ"]}) == ["000001.SZ"]
        assert eval(expr, {"repair_mode": True, "target_codes": []}) is None
        assert eval(expr, {"repair_mode": False, "target_codes": ["000001.SZ"]}) is None
