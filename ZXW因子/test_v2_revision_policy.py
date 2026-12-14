"""D28：事后标签可更新，发布截止日、真实空值及展示用途保持明确。"""
import ast
import json
import os
from pathlib import Path
import sys
import time
from typing import Any
import uuid

import numpy as np
import pandas as pd
import polars as pl
import pytest

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE))
from peak_valley_expost_annotation_v2 import V2_FACTOR_NAME_MAP
from V2信号波峰波谷 import build_v2_peak_valley_signal_bundle
import generate_peak_valley_v2_labels as standalone


def helpers():
    source = HERE / "ZXW策略技术因子生成.py"
    wanted = {"_sanitize_factor_dir_name", "_write_factor_month_incremental_part",
              "_build_factor_save_tasks", "_normalize_signal_part_schema",
              "_signal_part_compact_month_partition", "_merge_preserve_old_values"}
    nodes = [n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
             if isinstance(n, ast.FunctionDef) and n.name in wanted]
    scope = dict(pd=pd, np=np, pl=pl, Path=Path, os=os, time=time, uuid=uuid, Any=Any,
                 V2_FACTOR_NAME_MAP=V2_FACTOR_NAME_MAP, REPAIR_MODE=False,
                 SIGNAL_PART_KEY_COLS=["time", "htsc_code"],
                 _write_parquet_atomic_with_retry=lambda df, path, **kwargs: df.write_parquet(path),
                 _read_existing_partition=lambda path: pl.read_parquet(path, hive_partitioning=False)
                 if Path(path).exists() else None)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), scope)
    return scope


def long_frame(dates, values, codes=None):
    return pl.DataFrame({"time": pd.to_datetime(dates),
                         "htsc_code": codes or ["A"] * len(dates),
                         "value": values}).with_columns(pl.col("value").cast(pl.Float32))


@pytest.mark.parametrize("factor", ["v2_signal_peak_valley", *V2_FACTOR_NAME_MAP.values()])
def test_all_v2_writers_preserve_protected_partitions(factor, tmp_path):
    ns = helpers()
    folder = tmp_path / f"factor={factor}/year=2026/month=04"
    folder.mkdir(parents=True)
    old = folder / "merged.parquet"
    long_frame(["2026-04-30"], [1.]).write_parquet(old)
    before = old.read_bytes()
    result = ns["_write_factor_month_incremental_part"](
        str(tmp_path), factor, 2026, 4, long_frame(["2026-04-30"], [0.]))
    assert result == ("", 0) and old.read_bytes() == before
    assert list(folder.glob("part_*.parquet")) == []


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize("factor", ["v2_signal_peak_valley", "peak_strength_ex_post"])
def test_planner_clips_publish_range_but_keeps_historical_context(factor, repair):
    ns = helpers()
    ns.update(REPAIR_MODE=repair, REPAIR_START_DATE="2026-04-01", REPAIR_END_DATE="2026-05-07")
    frame = pd.DataFrame({"A": [1., 0.]}, index=pd.to_datetime(["2026-04-30", "2026-05-06"]))
    tasks = ns["_build_factor_save_tasks"](
        ch_name=factor, eng_name=factor, factor_df=frame, base_dir="unused",
        start_dt=frame.index[0], end_dt=frame.index[-1], existing_last_dt=None,
        rewrite_existing_range=True)
    assert len(tasks) == 1 and tasks[0]["start_dt"] == pd.Timestamp("2026-05-01")
    assert tasks[0]["factor_df"] is frame
    assert ns["_build_factor_save_tasks"](
        ch_name=factor, eng_name=factor, factor_df=frame, base_dir="unused",
        start_dt=frame.index[0], end_dt=frame.index[0], existing_last_dt=None) == []


@pytest.mark.parametrize("overwrite", [False, True])
def test_compaction_does_not_replay_protected_parts(tmp_path, overwrite):
    ns = helpers()
    folder = tmp_path / "factor=v2_signal_peak_valley/year=2026/month=04"
    folder.mkdir(parents=True)
    old = folder / "merged.parquet"
    part = folder / "part_old.parquet"
    long_frame(["2026-04-30"], [1.]).write_parquet(old)
    long_frame(["2026-04-30"], [0.]).write_parquet(part)
    before = old.read_bytes()
    assert ns["_signal_part_compact_month_partition"](folder, overwrite=overwrite) == (0, 0)
    assert old.read_bytes() == before and part.exists()


def test_later_prices_can_revise_label_and_publish_after_cutoff(tmp_path):
    ns = helpers()
    days = pd.to_datetime(["2026-04-28", "2026-04-29", "2026-04-30", "2026-05-06", "2026-05-07"])
    close = pd.DataFrame({"A": [100., 110., 120., 130., 140.]}, index=days)
    earlier = build_v2_peak_valley_signal_bundle(close.iloc[:-1])["factor_dfs"]["v2_signal_peak_valley"]
    later = build_v2_peak_valley_signal_bundle(close)["factor_dfs"]["v2_signal_peak_valley"]
    assert earlier.loc[days[-2], "A"] == 1 and later.loc[days[-2], "A"] == 0
    folder = tmp_path / "factor=v2_signal_peak_valley/year=2026/month=05"
    folder.mkdir(parents=True)
    long_frame(["2026-05-06", "2026-05-06"], [1., -1.], ["A", "B"]).write_parquet(folder / "merged.parquet")
    part, rows = ns["_write_factor_month_incremental_part"](
        str(tmp_path), "v2_signal_peak_valley", 2026, 5,
        long_frame(days, later.A.to_list()))
    assert rows == 2 and pl.read_parquet(part)["time"].min() == days[-2]
    ns["_signal_part_compact_month_partition"](
        folder, overwrite=True, replace_start=days[0], replace_end=days[-1], replace_codes={"A"})
    result = pl.read_parquet(folder / "merged.parquet")
    assert result.filter(pl.col("htsc_code") == "A")["value"].to_list() == [0., 1.]
    assert result.filter(pl.col("htsc_code") == "B")["value"].to_list() == [-1.]


def test_standalone_writer_freezes_old_dates(tmp_path, monkeypatch):
    key = next(iter(V2_FACTOR_NAME_MAP.values()))
    dates = pd.to_datetime(["2026-04-30", "2026-05-06"])
    frame = pd.DataFrame({"A": [1., 2.]}, index=dates)
    assert standalone._write_batch_parts({key: frame}, output_path=str(tmp_path),
        start_date=dates[0], end_date=dates[-1]) == 1
    files = list(tmp_path.rglob("*.parquet"))
    assert len(files) == 1 and pl.read_parquet(files[0])["time"].to_list() == [dates[-1]]
    monkeypatch.setattr(standalone, "_load_market_frame", lambda *a, **k: pytest.fail("不应读取受保护单独请求"))
    assert standalone.generate_labels(start_date="2016-01-01", end_date="2026-04-30")["rows"] == 0


def test_standalone_keeps_unknown_observed_labels_not_matrix_padding(tmp_path):
    key = next(iter(V2_FACTOR_NAME_MAP.values()))
    dates = pd.to_datetime(["2026-05-06", "2026-05-07"])
    frame = pd.DataFrame({"A": [np.nan, 0.], "B": [np.nan, np.nan]}, index=dates)
    observed = pd.MultiIndex.from_tuples([(dates[0], "A"), (dates[1], "A"), (dates[1], "B")],
                                        names=["time", "htsc_code"])
    assert standalone._write_batch_parts({key: frame}, output_path=str(tmp_path),
        start_date=dates[0], end_date=dates[-1], observed_keys=observed) == 3
    result = pl.read_parquet(next(tmp_path.rglob("*.parquet")))
    assert result["value"].null_count() == 2
    assert result.filter(pl.col("value") == 0).height == 1
    assert result.filter(pl.col("time") == dates[0])["htsc_code"].to_list() == ["A"]


def test_standalone_rejects_unknown_without_observation_keys(tmp_path):
    key = next(iter(V2_FACTOR_NAME_MAP.values()))
    day = pd.Timestamp("2026-05-06")
    frame = pd.DataFrame({"A": [np.nan]}, index=[day])
    with pytest.raises(ValueError, match="observed_keys"):
        standalone._write_batch_parts({key: frame}, output_path=str(tmp_path), start_date=day, end_date=day)
    assert list(tmp_path.rglob("*.parquet")) == []


def test_api_display_warning_overrides_old_identity_label():
    source = HERE.parent / "可视化/market_data_service.py"
    node = next(n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
                if isinstance(n, ast.FunctionDef) and n.name == "list_signal_factors")
    ids = ["v2_signal_peak_valley", "ordinary_factor"]
    scope = dict(Any=Any, Optional=__import__("typing").Optional, os=os, time=time,
        SIGNAL_DAILY_BASE_PATH=str(HERE), SIGNAL_DAILY_LABEL_BASE_PATH="absent-test-root",
        FACTOR_CATALOG_PATH=HERE.parent / "因子分类/factor_catalog.json",
        MarketDataValidationError=ValueError, MarketDataNotFoundError=ValueError,
        _get_sector_model_factor_map=lambda **kw: {}, _get_cached_factor_names=lambda *a, **kw: ids,
        _load_factor_catalog=lambda *a, **kw: {"factor_labels": {"v2_signal_peak_valley": "旧名称", "ordinary_factor": "普通因子"}},
        _build_factor_display_label_map=lambda names: dict.fromkeys(names, "旧名称"))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), scope)
    result = scope["list_signal_factors"](base_path=str(HERE))
    assert result["factors"] == ids
    assert "含后续行情" in result["factor_labels"][ids[0]]
    assert result["factor_labels"][ids[1]] == "普通因子"
    catalog = json.loads((HERE.parent / "因子分类/factor_catalog.json").read_text(encoding="utf-8-sig"))
    group = next(g for g in catalog["groups"] if g["group_id"] == "v2_peak_valley_signal_class")
    assert "事后" in group["group_name"] and group["children"] == ["V2信号波峰波谷"]
