# -*- coding: utf-8 -*-
"""验收入口回归：只读、固定日期、坏主键及失败退出码。"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import date, datetime
from pathlib import Path

import duckdb
import polars as pl
import pytest


@pytest.fixture
def entry(monkeypatch):
    name = "data_update_entry_test"
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("全量数据更新_合并入口.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    # 入口测试不读取真实证券清单；清单文件/来源边界在独立测试中覆盖。
    monkeypatch.setattr(module, "_check_security_master", lambda *a: (True, "fixture catalog"))
    yield module
    sys.modules.pop(name, None)


def write_rows(root, rows, filename="merged.parquet", day=None):
    folder = root / "year=2026" / "month=09"
    if day is not None:
        folder /= f"day={day:02d}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    pl.DataFrame(rows, schema={"htsc_code": pl.String, "time": pl.Datetime}, orient="row").write_parquet(path)
    return path


@pytest.mark.parametrize("rows,passed", [
    ([("000001.SZ", datetime(2026, 9, 8))], True),
    ([("000001.SZ", datetime(2026, 9, 9))], False),
    ([("000001.SZ", datetime(2026, 9, 8))] * 2, False),
    ([(None, datetime(2026, 9, 8))], False),
    ([("  ", datetime(2026, 9, 8))], False),
    ([("000001.SZ", datetime(2026, 9, 8)), ("000002.SZ", None)], False),
])
def test_target_checks_real_rows(entry, tmp_path, rows, passed):
    path = write_rows(tmp_path, rows)
    before = path.read_bytes()
    check = entry.OutputCheck("stock_daily", "日线", str(tmp_path))
    with duckdb.connect() as con:
        assert entry._check_target_date(con, check, {}, date(2026, 9, 8))[0] is passed
    assert path.read_bytes() == before


def test_unmerged_part_is_not_complete(entry, tmp_path):
    write_rows(tmp_path, [("000001.SZ", datetime(2026, 9, 8))], "part_001.parquet")
    assert entry._latest_merged_path(tmp_path) is None


def test_minute_bars_keep_intraday_primary_key(entry, tmp_path):
    write_rows(tmp_path, [("000001.SZ", datetime(2026, 9, 8, 9, 31)),
                          ("000001.SZ", datetime(2026, 9, 8, 9, 32))], day=8)
    check = entry.OutputCheck("stock_mins", "分钟", str(tmp_path))
    with duckdb.connect() as con:
        assert entry._check_target_date(con, check, {}, date(2026, 9, 8))[0]


def test_suffix_filter_keeps_null_keys(entry, tmp_path):
    write_rows(tmp_path, [("881001.THS", datetime(2026, 9, 8)),
                          (None, datetime(2026, 9, 8))])
    check = entry.OutputCheck("ths_level1_index_daily", "板块", str(tmp_path), code_suffix=".THS")
    with duckdb.connect() as con:
        assert not entry._check_target_date(con, check, {}, date(2026, 9, 8))[0]


def test_each_external_factor_must_have_target(entry, tmp_path):
    write_rows(tmp_path / "factor=a", [("000001.SZ", datetime(2026, 9, 8))])
    write_rows(tmp_path / "factor=b", [("000001.SZ", datetime(2026, 9, 9))])
    check = entry.OutputCheck("stock_fans", "粉丝", str(tmp_path), factor_names=("a", "b"))
    with duckdb.connect() as con:
        assert not entry._check_target_date(con, check, {}, date(2026, 9, 8))[0]


@pytest.mark.parametrize("mode", ["--check-only", "run"])
def test_incomplete_output_returns_nonzero(entry, tmp_path, monkeypatch, mode):
    write_rows(tmp_path, [("000001.SZ", datetime(2026, 9, 7))])
    monkeypatch.setattr(entry, "OUTPUT_CHECKS", (
        entry.OutputCheck("stock_daily", "日线", str(tmp_path), align_to_stock_daily=False),))
    calls = []
    monkeypatch.setattr(entry, "run_stage", lambda *a, **kw: calls.append(a) or 0)
    argv = ["entry", "--only", "stock_daily", "--target-date", "2026-09-08"]
    if mode != "run":
        argv.append(mode)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 2
    assert len(calls) == (0 if mode == "--check-only" else 2)


def test_missing_stock_baseline_is_not_success(entry, tmp_path, monkeypatch):
    write_rows(tmp_path / "index", [("000001.SH", datetime(2026, 9, 8))])
    monkeypatch.setattr(entry, "OUTPUT_CHECKS", (
        entry.OutputCheck("stock_daily", "日线", str(tmp_path / "missing"), align_to_stock_daily=False),
        entry.OutputCheck("index_daily", "指数", str(tmp_path / "index")),))
    assert not entry.print_data_update_summary(
        selected_stages=[entry.STAGES[1]], stage_results={"index_daily": 0}, stage_args={}, dry_run=False)


def test_old_daily_command_automatically_starts_with_catalog(entry):
    args = types.SimpleNamespace(only=['stock_daily,index_daily,etf_daily'], skip=[])
    assert [s.key for s in entry._selected_stages(args)] == ['security_master', 'stock_daily', 'index_daily', 'etf_daily']
    args.only = ['security_master']
    assert [s.key for s in entry._selected_stages(args)] == ['security_master']


def test_catalog_only_check_never_reads_price_data(entry, monkeypatch):
    monkeypatch.setattr(entry, '_scan_output_latest_date', lambda *a: pytest.fail('不能读取行情'))
    stage = next(s for s in entry.STAGES if s.key == 'security_master')
    assert entry.print_data_update_summary(selected_stages=[stage], stage_results={'security_master': 0},
        stage_args={}, dry_run=False)


def test_continue_on_error_preserves_failure_exit(entry, monkeypatch):
    calls = []
    monkeypatch.setattr(entry, "run_stage", lambda stage, **kw: calls.append(stage.key) or 1)
    monkeypatch.setattr(entry, "print_data_update_summary", lambda **kw: True)
    monkeypatch.setattr(sys, "argv", ["entry", "--only", "stock_daily", "index_daily", "--continue-on-error"])
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 1
    assert calls == ["security_master", "stock_daily", "index_daily"]


@pytest.mark.parametrize("mode", ["--dry-run", "--check-only"])
def test_readonly_modes_never_create_report(entry, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(entry, "print_data_update_summary", lambda **kw: True)
    monkeypatch.setattr(entry.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    report_dir = tmp_path / "reports"
    monkeypatch.setattr(sys, "argv", ["entry", "--only", "stock_daily", mode, "--report-dir", str(report_dir)])
    entry.main()
    assert not report_dir.exists()


def test_report_preserves_execution_and_validation_failure(entry, tmp_path, monkeypatch):
    write_rows(tmp_path / "data", [("000001.SZ", datetime(2026, 9, 7))])
    monkeypatch.setattr(entry, "OUTPUT_CHECKS", (
        entry.OutputCheck("stock_daily", "日线", str(tmp_path / "data")),))
    monkeypatch.setattr(entry, "run_stage", lambda *a, **kw: 0)
    monkeypatch.setattr(sys, "argv", ["entry", "--only", "stock_daily", "--target-date", "2026-09-08",
                                      "--report-dir", str(tmp_path / "reports")])
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 2
    files = list((tmp_path / "reports").glob("run_*.json"))
    assert len(files) == 1
    report = json.loads(files[0].read_text(encoding="utf-8"))
    assert report["status"] == "validation_failed"
    assert report["stages"][0]["status"] == "succeeded"
    assert next(row for row in report["checks"] if row["stage"] == "stock_daily")["passed"] is False
    assert report["target_date"] == "2026-09-08"
    assert report["finished_at"]
    assert (tmp_path / "reports" / "latest.json").read_bytes() == files[0].read_bytes()


def test_interrupted_run_retains_unstarted_stages(entry, tmp_path, monkeypatch):
    def interrupt(*a, **kw):
        # 子进程启动前就必须有 running 清单。
        active = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
        assert active["stages"][0]["status"] == "running"
        raise KeyboardInterrupt
    monkeypatch.setattr(entry, "run_stage", interrupt)
    monkeypatch.setattr(sys, "argv", ["entry", "--only", "stock_daily,index_daily", "--report-dir", str(tmp_path)])
    with pytest.raises(KeyboardInterrupt):
        entry.main()
    report = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
    assert report["status"] == "interrupted"
    assert report["stages"][0]["status"] == "interrupted"
    assert report["stages"][1]["status"] == "not_run"


def test_launch_error_continues_and_does_not_store_exception_body(entry, tmp_path, monkeypatch):
    calls = []
    def run(stage, **kw):
        calls.append(stage.key)
        if len(calls) == 1:
            raise FileNotFoundError("secret_test_marker")
        return 0
    monkeypatch.setattr(entry, "run_stage", run)
    monkeypatch.setattr(entry, "print_data_update_summary", lambda **kw: True)
    monkeypatch.setattr(sys, "argv", ["entry", "--only", "stock_daily,index_daily", "--continue-on-error",
                                      "--report-dir", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 1
    assert calls == ["security_master", "stock_daily", "index_daily"]
    raw = (tmp_path / "latest.json").read_text(encoding="utf-8")
    assert "secret_test_marker" not in raw
    assert json.loads(raw)["stages"][0]["failure_type"] == "launch_error"
    assert len(list(tmp_path.glob("run_*.json"))) == 1


def test_report_replace_failure_keeps_previous_complete_json(entry, tmp_path, monkeypatch):
    report_path = tmp_path / "run_test.json"
    report_path.write_text('{"status":"running"}', encoding="utf-8")
    def reject(*a):
        raise PermissionError("locked")
    monkeypatch.setattr(entry.os, "replace", reject)
    with pytest.raises(PermissionError):
        entry._write_run_report(report_path, started_at="now", finished_at=None,
                                target_date=None, selected=[], stage_records={}, status="failed", checks=[])
    assert json.loads(report_path.read_text())["status"] == "running"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("raw,expected", [
    ('--base-dir "D:\\数据 目录"', ["--base-dir", "D:\\数据 目录"]),
    ('--base-dir="D:\\数据 目录"', ["--base-dir=D:\\数据 目录"]),
    ("--end 2026-09-08 --codes 000001.SH 399001.SZ",
     ["--end", "2026-09-08", "--codes", "000001.SH", "399001.SZ"]),
])
def test_windows_passthrough_arguments(entry, raw, expected):
    assert entry._split_stage_args(raw) == expected


@pytest.mark.parametrize("failed", [False, True])
def test_index_failure_exit_and_successful_partition_rebuild(tmp_path, monkeypatch, failed):
    # 完全隔离 QMT：导入/运行测试均不连接服务、不下载、不触碰生产分区。
    monkeypatch.setitem(sys.modules, "xtquant", types.SimpleNamespace(xtdata=types.SimpleNamespace()))
    spec = importlib.util.spec_from_file_location("index_exit_test", Path(__file__).with_name("获得指数日频数据.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "parse_args", lambda: types.SimpleNamespace(
        base_dir=str(tmp_path), codes=["000001.SH", "399001.SZ"], default_start="2026-09-08", end="2026-09-08"))
    monkeypatch.setattr(mod, "scan_latest_downloaded_times", lambda *a: {})
    def fetch(code, *a):
        if failed and code == "000001.SH":
            raise ConnectionError("source unavailable")
        return mod.pd.DataFrame({"htsc_code": [code], "time": [datetime(2026, 9, 8)]})
    monkeypatch.setattr(mod, "fetch_index_kline_with_retry", fetch)
    monkeypatch.setattr(mod, "save_partitioned_parquet", lambda *a: [(2026, 9)])
    monkeypatch.setattr(mod.time, "sleep", lambda *a: None)
    rebuilt = []
    monkeypatch.setattr(mod, "rebuild_merged_parquets", lambda *a, **kw: rebuilt.append(a[1]) or [])
    if failed:
        with pytest.raises(SystemExit) as exc:
            mod.main()
        assert exc.value.code == 1
    else:
        mod.main()
    assert rebuilt == [{(2026, 9)}]
