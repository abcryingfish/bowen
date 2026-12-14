"""D27外部人气结果取最新；冻结截止日，仅在临时目录验证。"""
from datetime import datetime
import importlib.util
from pathlib import Path
import sys

import polars as pl
import pytest


def load_writer(kind):
    filename = "获得股票历史趋势排名.py" if kind == "trend" else "获得股票粉丝特征.py"
    name = "external_revision_test_" + kind
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return kind, module


@pytest.fixture(params=["trend", "fans"])
def writer(request):
    return load_writer(request.param)


def write(writer, folder, observations):
    kind, module = writer
    data = pl.DataFrame([
        {"htsc_code": code, "time": stamp, **{field: value for field in module.FACTOR_FIELDS.values()}}
        for code, stamp, value in observations
    ])
    if kind == "trend":
        module.write_records(data, folder, "test", 1, tuple(module.FACTOR_IDS.values()))
    else:
        module.flush_batch(data, folder, "test", 1)


def file_for(folder, factor="history_rank", month=5):
    return folder / f"factor={factor}/year=2026/month={month:02d}/merged.parquet"


def seed(path, observations):
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "htsc_code": [row[0] for row in observations],
        "time": [row[1] for row in observations],
        "value": [row[2] for row in observations],
    }, schema={"htsc_code": pl.String, "time": pl.Datetime("us"), "value": pl.Float64}).write_parquet(path)


def test_protected_only_request_does_not_create_files(writer, tmp_path):
    write(writer, tmp_path, [("000001.SZ", datetime(2026, 4, 30, 23, 59), 999.)])
    assert list(tmp_path.rglob("*")) == []


def test_cross_cutoff_keeps_protected_file_and_refreshes_new_keys(writer, tmp_path):
    old_path = file_for(tmp_path, month=4)
    seed(old_path, [("000001.SZ", datetime(2026, 4, 30), 50.)])
    protected = old_path.read_bytes()
    new_path = file_for(tmp_path)
    seed(new_path, [("000001.SZ", datetime(2026, 5, 6), 422.),
                    ("000002.SZ", datetime(2026, 5, 6), 7.)])
    write(writer, tmp_path, [("000001.SZ", datetime(2026, 4, 30), 999.),
                            ("000003.SZ", datetime(2026, 4, 29), 888.),
                            ("000001.SZ", datetime(2026, 5, 6), 453.)])
    assert old_path.read_bytes() == protected
    result = pl.read_parquet(new_path).sort("htsc_code")
    assert result["value"].to_list() == [453., 7.]
    assert result["htsc_code"].to_list() == ["000001.SZ", "000002.SZ"]


def test_latest_duplicate_wins_and_null_and_real_zero_stay_distinct(writer, tmp_path):
    day = datetime(2026, 5, 6)
    write(writer, tmp_path, [("000001.SZ", day, 422.), ("000001.SZ", day, 453.),
                            ("000002.SZ", day, None), ("000003.SZ", day, 0.)])
    result = pl.read_parquet(file_for(tmp_path)).sort("htsc_code")
    assert result["value"].to_list() == [453., None, 0.]
    assert result["value"].null_count() == 1


def test_repeat_run_is_value_idempotent(writer, tmp_path):
    rows = [("000001.SZ", datetime(2026, 5, 6), 453.)]
    write(writer, tmp_path, rows)
    before = pl.read_parquet(file_for(tmp_path))
    write(writer, tmp_path, rows)
    assert pl.read_parquet(file_for(tmp_path)).equals(before)


def test_fans_merge_does_not_replay_old_protected_part(tmp_path):
    _, module = load_writer("fans")
    path = file_for(tmp_path, month=4)
    seed(path, [("000001.SZ", datetime(2026, 4, 30), 50.)])
    before = path.read_bytes()
    part = path.with_name("part_legacy.parquet")
    seed(part, [("000001.SZ", datetime(2026, 4, 30), 999.)])
    module.rebuild_merged({("history_rank", 2026, 4): [part]})
    assert path.read_bytes() == before and part.is_file()


def test_fans_merge_filters_protected_rows_inside_new_part(tmp_path):
    _, module = load_writer("fans")
    path = file_for(tmp_path)
    part = path.with_name("part_legacy.parquet")
    seed(part, [("000001.SZ", datetime(2026, 4, 30), 999.),
                ("000001.SZ", datetime(2026, 5, 6), 453.)])
    module.rebuild_merged({("history_rank", 2026, 5): [part]})
    result = pl.read_parquet(path)
    assert result["time"].to_list() == [datetime(2026, 5, 6)]
    assert result["value"].to_list() == [453.]
