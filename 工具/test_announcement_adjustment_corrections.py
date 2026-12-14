# -*- coding: utf-8 -*-
"""公告修正必须可重复、保留raw并阻止未经核验的新冲突。"""
from datetime import date

import pandas as pd
import polars as pl
import pytest

import qmt获得股票日频复权因子 as adj


def event(code="000796.SZ", effective="2023-12-20", dr=2.0):
    t = pd.Timestamp(effective, tz="Asia/Shanghai")
    return pd.DataFrame({
        "htsc_code": [code],
        "event_date": [(t.tz_convert("UTC").tz_localize(None)).normalize()],
        "time": [t.value // 1_000_000],
        "dr": [dr],
    })


@pytest.mark.parametrize("code,day,vendor,expected", [
    ("000796.SZ", "2023-12-20", 2.0, 4.08 / 3.93),
    ("002647.SZ", "2025-03-13", 2.020338, 5.96 / 5.25),
])
def test_correct_event_without_modifying_raw(code, day, vendor, expected):
    raw = event(code, day, vendor)
    before = raw.copy(deep=True)
    for _ in range(2):
        segments = adj.raw_events_to_adj_segments(raw, date(2026, 5, 1))
        assert segments["xdy"].to_list() == [expected]
        assert segments["begin_date"].to_list() == [date.fromisoformat(day)]
    pd.testing.assert_frame_equal(raw, before)


def test_scope_does_not_change_other_event_or_other_stock():
    raw = pd.concat([event(), event("000796.SZ", "2024-01-05", 1.1),
                     event("600000.SH", "2023-12-20", 2.0)], ignore_index=True)
    result = adj.raw_events_to_adj_segments(raw, date(2024, 1, 6))
    assert result.filter(pl.col("htsc_code") == "600000.SH")["xdy"].to_list() == [2.0]
    target = result.filter(pl.col("htsc_code") == "000796.SZ")
    assert target["xdy"].to_list() == [4.08 / 3.93, 1.1]
    frames = adj.build_monthly_adj_factor_daily_frames(target, end_date=date(2024, 1, 6))
    assert frames[(2024, 1)].filter(pl.col("time") == date(2024, 1, 5))["adj_factor"][0] == (4.08 / 3.93) * 1.1


@pytest.mark.parametrize("dr", [4.08 / 3.93, 1.038168])
def test_already_fixed_vendor_value_does_not_double_apply(dr):
    assert adj.raw_events_to_adj_segments(event(dr=dr), date(2024, 1, 1))["xdy"][0] == 4.08 / 3.93


@pytest.mark.parametrize("dr", [1.5, float("nan"), 0.0, -1.0, float("inf")])
def test_new_conflict_is_not_silently_overridden(dr):
    with pytest.raises(ValueError, match="新的来源冲突"):
        adj.raw_events_to_adj_segments(event(dr=dr), date(2024, 1, 1))


def test_effective_time_and_event_date_must_agree():
    raw = event()
    raw.loc[0, "event_date"] = pd.Timestamp("2023-12-20")
    with pytest.raises(ValueError, match="生效日与转换日期冲突"):
        adj.raw_events_to_adj_segments(raw, date(2024, 1, 1))


def test_missing_registry_cannot_silently_revert_to_vendor(monkeypatch, tmp_path):
    monkeypatch.setattr(adj, "ANNOUNCEMENT_CORRECTIONS_PATH", tmp_path / "missing.json")
    with pytest.raises(FileNotFoundError):
        adj.raw_events_to_adj_segments(event(), date(2024, 1, 1))


def test_normal_conversion_keeps_correction_in_all_three_outputs(tmp_path):
    raw_root = tmp_path / "raw"
    folder = raw_root / "year=2023" / "month=12"
    folder.mkdir(parents=True)
    raw_file = folder / "merged.parquet"
    event().to_parquet(raw_file, index=False)
    raw_bytes = raw_file.read_bytes()
    final_root = tmp_path / "processed"
    for _ in range(2):
        adj.write_final_outputs_from_raw(str(raw_root), str(final_root), date(2023, 12, 22), {"000796.SZ"})
        seg = pl.read_parquet(final_root / adj.ADJ_SEGMENTS_PARQUET_NAME)
        wide = pl.read_parquet(final_root / "wide_xdy/year=2023/month=12/merged.parquet")
        daily = pl.read_parquet(final_root / "adj_factor_daily/year=2023/month=12/merged.parquet")
        assert seg["xdy"][0] == 4.08 / 3.93
        assert wide["2023/12/20"][0] == 4.08 / 3.93
        assert daily["adj_factor"].to_list() == [4.08 / 3.93] * 3
        assert raw_file.read_bytes() == raw_bytes
