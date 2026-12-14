"""新旧比较必须区分缺失、0、旧库截止日和内部缺记录。"""
import math
import json

import pandas as pd
import pytest

import factor_library_compare_service as service


@pytest.fixture
def roots(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(); new.mkdir()
    monkeypatch.setattr(service, "BACKUP_ROOT", old)
    monkeypatch.setattr(service, "CURRENT_ROOT", new)
    return old, new


def write(root, rows, factor="total_buy_signal"):
    path = root / f"factor={factor}/year=2026/month=11/merged.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"htsc_code": code, "time": pd.Timestamp(day), "value": value}
                  for day, code, value in rows]).to_parquet(path, index=False)


def query(**kwargs):
    return service.query_factor_comparison(**{"code": "000001.SZ", "factor": "total_buy_signal",
                                              "start": "2026-11-01", "end": "2026-11-17", **kwargs})


def test_zero_missing_absent_and_new_date_are_separate(roots):
    old, new = roots
    write(old, [("2026-11-10", "000001.SZ", 0), ("2026-11-11", "000001.SZ", None),
                ("2026-11-12", "000001.SZ", 1), ("2026-11-13", "000002.SZ", 1)])
    write(new, [("2026-11-10", "000001.SZ", 1), ("2026-11-11", "000001.SZ", 0),
                ("2026-11-13", "000001.SZ", 1), ("2026-11-16", "000001.SZ", 1)])
    result = query(); rows = {r["date"]: r for r in result["rows"]}
    assert rows["2026-11-10"]["status"] == "changed"
    assert rows["2026-11-11"]["old_value"] is None
    assert rows["2026-11-11"]["new_value"] == 0
    assert rows["2026-11-11"]["status"] == "missing_changed"
    assert rows["2026-11-12"]["status"] == "old_only"
    assert rows["2026-11-13"]["status"] == "new_only"
    assert rows["2026-11-16"]["status"] == "new_date"
    assert result["summary"]["changed"] == 1
    assert result["summary"]["new_date"] == 1
    assert result["meta"]["old_latest_date"] == "2026-11-13"


def test_null_and_invalid_do_not_become_zero(roots):
    old, new = roots
    for root in roots:
        write(root, [("2026-11-10", "000001.SZ", None), ("2026-11-11", "000001.SZ", math.inf)])
    result = query()
    assert result["rows"][0]["status"] == "both_missing"
    assert result["rows"][1]["old_state"] == "invalid"
    assert result["rows"][1]["old_value"] is None
    assert result["summary"]["comparable"] == 0


def test_small_float_change_and_real_signal_flip(roots):
    old, new = roots
    write(old, [("2026-11-10", "000001.SZ", 1.0), ("2026-11-11", "000001.SZ", 1.0)])
    write(new, [("2026-11-10", "000001.SZ", 1.00000001), ("2026-11-11", "000001.SZ", 0.0)])
    summary = query()["summary"]
    assert summary["within_tolerance"] == 1
    assert summary["changed"] == 1
    assert summary["nonzero_to_zero"] == 1


def test_duplicate_keys_fail_instead_of_silently_picking_one(roots):
    old, new = roots
    write(old, [("2026-11-10", "000001.SZ", 0), ("2026-11-10", "000001.SZ", 1)])
    write(new, [("2026-11-10", "000001.SZ", 0)])
    with pytest.raises(RuntimeError, match="重复日记录"):
        query()


def test_finite_extremes_do_not_overflow_json(roots):
    write(roots[0], [("2026-11-10", "000001.SZ", -1e308)])
    write(roots[1], [("2026-11-10", "000001.SZ", 1e308)])
    result = query()
    assert result["rows"][0]["status"] == "changed"
    assert result["rows"][0]["delta"] is None
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("factor", ["../signal_daily", "foo/bar", r"foo\bar", "D:secret", "a\x00b"])
def test_client_cannot_choose_arbitrary_paths(roots, factor):
    with pytest.raises(ValueError):
        query(factor=factor)


@pytest.mark.parametrize("arguments", [{"start": "2026-11-18"}, {"start": "2009-01-01"},
                                      {"start": "not-a-date"}, {"code": "x';DROP TABLE x;--"}])
def test_invalid_ranges_and_codes(roots, arguments):
    write(roots[0], [("2026-11-10", "000001.SZ", 0)])
    with pytest.raises(ValueError):
        query(**arguments)


def test_missing_backup_is_explicit_error_and_never_falls_back(roots):
    old, new = roots
    write(new, [("2026-11-10", "000001.SZ", 1)])
    old.rmdir()
    with pytest.raises(FileNotFoundError, match="旧版"):
        query()


def test_empty_range_is_empty_not_zero_and_sources_unchanged(roots):
    for root in roots:
        write(root, [("2026-11-10", "000001.SZ", 1)])
    before = {str(p): p.read_bytes() for root in roots for p in root.rglob("*.parquet")}
    assert query(code="300702.SZ")["rows"] == []
    assert before == {str(p): p.read_bytes() for root in roots for p in root.rglob("*.parquet")}
