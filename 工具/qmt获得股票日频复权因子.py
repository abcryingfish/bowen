#!/usr/bin/python3
# -*- coding: utf-8 -*-
r"""QMT 日频复权因子下载与转换。

原始事件表写入 D:\database\stock_adj_daily_raw，处理后的分段与 wide_xdy 仍写入
D:\database\stock_adj_daily，保持下游读取格式不变。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

try:
    from 证券增量索引 import latest_times, refresh_used_indexes
except ModuleNotFoundError as exc:
    if exc.name != "证券增量索引":
        raise
    from 工具.证券增量索引 import latest_times, refresh_used_indexes
from typing import Any

import pandas as pd
import polars as pl
from xtquant import xtdata

RAW_BASE_DIR_DEFAULT = r"D:\database\stock_adj_daily_raw"
FINAL_BASE_DIR_DEFAULT = r"D:\database\stock_adj_daily"
RAW_MERGED_FILE_NAME = "merged.parquet"
ADJ_SEGMENTS_PARQUET_NAME = "adj_factor_segments.parquet"
WIDE_XDY_DIR_NAME = "wide_xdy"
ADJ_FACTOR_DAILY_DIR_NAME = "adj_factor_daily"
ADJ_FACTOR_DAILY_START_DATE = date(2010, 1, 1)
RAW_MIN_PARQUET_BYTES = 12
ANNOUNCEMENT_CORRECTIONS_PATH = Path(__file__).with_name("复权公告修正.json")
DEFAULT_SECTOR_NAME = "沪深A股"
DEFAULT_START_DATE = "2010-01-01"
DEFAULT_SLEEP_SEC = 0.0005
DEFAULT_OVERLAP_DAYS = 0
RAW_COLUMNS = (
    "htsc_code",
    "event_date",
    "time",
    "interest",
    "stockBonus",
    "stockGift",
    "allotNum",
    "allotPrice",
    "gugai",
    "dr",
    "updated_at",
)


def configure_console_encoding(sys_module=sys) -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys_module, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


configure_console_encoding()


def normalize_code(code: str) -> str:
    return str(code or "").strip().upper()


def _to_py_date(value: datetime | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    return value


_OPEN_END_SENTINEL = date(1900, 1, 2)


def fix_adj_segment_open_ends_pl(
    df: pl.DataFrame,
    segment_end_cap: date | datetime | None = None,
) -> pl.DataFrame:
    if df.is_empty() or "begin_date" not in df.columns or "end_date" not in df.columns:
        return df
    b = pl.col("begin_date").cast(pl.Date, strict=False)
    e = pl.col("end_date").cast(pl.Date, strict=False)
    bad = e.is_null() | (e <= pl.lit(_OPEN_END_SENTINEL)) | (e < b)
    if segment_end_cap is not None:
        cap_lit = pl.lit(segment_end_cap).cast(pl.Date, strict=False)
        fixed = pl.when(bad).then(pl.max_horizontal(b, cap_lit)).otherwise(e).alias("end_date")
    else:
        fixed = pl.when(bad).then(b).otherwise(e).alias("end_date")
    return df.with_columns(fixed)


def extend_last_segment_end_to_cap(
    merged: pl.DataFrame,
    cap: date,
    *,
    only_htsc_codes: set[str] | None = None,
) -> pl.DataFrame:
    if merged.is_empty() or "htsc_code" not in merged.columns:
        return merged
    cap_lit = pl.lit(cap).cast(pl.Date)
    work = merged.sort(["htsc_code", "begin_date", "end_date"])
    b = pl.col("begin_date").cast(pl.Date, strict=False)
    e = pl.col("end_date").cast(pl.Date, strict=False)
    is_last = (pl.col("htsc_code") != pl.col("htsc_code").shift(-1)).fill_null(True)
    need = is_last & (e < cap_lit)
    if only_htsc_codes:
        codes_upper = [normalize_code(c) for c in only_htsc_codes]
        need = need & pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().is_in(codes_upper)
    new_end = pl.when(need).then(pl.max_horizontal(b, cap_lit)).otherwise(e).alias("end_date")
    return work.with_columns(new_end)


def collapse_adj_segments_same_begin_pl(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty() or not all(c in df.columns for c in ("htsc_code", "begin_date", "end_date", "xdy")):
        return df
    work = df.with_columns(
        [
            pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
            pl.col("begin_date").cast(pl.Date, strict=False),
            pl.col("end_date").cast(pl.Date, strict=False),
            pl.col("xdy").cast(pl.Float64, strict=False),
        ]
    )
    work = work.drop_nulls(subset=["htsc_code", "begin_date", "end_date"])
    return (
        work.sort(["htsc_code", "begin_date", "end_date"])
        .group_by(["htsc_code", "begin_date"], maintain_order=True)
        .last()
    )


def rewrite_adj_segments_extend_last_ends(
    base_dir: str,
    cap: date,
    only_htsc_codes: set[str] | None,
) -> tuple[bool, int]:
    path = Path(base_dir) / ADJ_SEGMENTS_PARQUET_NAME
    if not path.is_file():
        return False, 0
    merged = pl.read_parquet(str(path))
    merged = fix_adj_segment_open_ends_pl(merged, cap)
    merged = merged.drop_nulls(subset=["htsc_code", "begin_date", "end_date"])
    merged = merged.unique(subset=["htsc_code", "begin_date", "end_date", "xdy"], keep="last")
    n0 = len(merged)
    merged = collapse_adj_segments_same_begin_pl(merged)
    if len(merged) < n0:
        print(f"✓ 已按 (htsc_code, begin_date) 合并重复分段 {n0 - len(merged)} 行")
    merged = extend_last_segment_end_to_cap(merged, cap, only_htsc_codes=only_htsc_codes)
    merged = merged.sort(["htsc_code", "begin_date", "end_date"])
    tmp = path.with_name(path.stem + "._writing_.parquet")
    merged.write_parquet(str(tmp), compression="zstd")
    os.replace(str(tmp), str(path))
    who = f"{len(only_htsc_codes)} 只待更新标的" if only_htsc_codes else "全表"
    print(f"✓ 已延长末段 end_date 至 {cap}（{who}），写入 {path} 共 {len(merged)} 行")
    return True, len(merged)


def merge_and_write_adj_segments_parquet(
    new_seg: pl.DataFrame,
    base_dir: str,
    *,
    segment_end_cap: date | datetime | None = None,
    append_only: bool = False,
) -> tuple[Path, int]:
    os.makedirs(base_dir, exist_ok=True)
    path = Path(base_dir) / ADJ_SEGMENTS_PARQUET_NAME
    if new_seg.is_empty():
        if path.is_file():
            cap_d = _to_py_date(segment_end_cap) if segment_end_cap is not None else None
            if cap_d is not None:
                _, n = rewrite_adj_segments_extend_last_ends(base_dir, cap_d, None)
                return path, n
            cur = pl.read_parquet(str(path))
            return path, len(cur)
        return path, 0

    if path.is_file():
        old = pl.read_parquet(path)
        if append_only:
            # 旧事件倍率保持；仅延伸成功查询证券的末段并接上新事件。
            limits = old.group_by("htsc_code").agg(
                pl.col("end_date").max().alias("_stored_until"),
                pl.col("begin_date").max().alias("_last_begin"),
            )
            fresh = new_seg.join(limits, on="htsc_code", how="left").filter(
                pl.col("_stored_until").is_null() | (pl.col("begin_date") > pl.col("_stored_until"))
            ).drop("_stored_until", "_last_begin")
            next_events = fresh.group_by("htsc_code").agg(pl.col("begin_date").min().alias("_next_begin"))
            targets = new_seg.get_column("htsc_code").unique().to_list()
            extended = old.join(limits.select("htsc_code", "_last_begin"), on="htsc_code", how="left")
            extended = extended.join(next_events, on="htsc_code", how="left")
            next_end = pl.col("_next_begin") - pl.duration(days=1)
            if segment_end_cap is not None:
                next_end = pl.min_horizontal(next_end, pl.lit(_to_py_date(segment_end_cap)))
            extended = extended.with_columns(
                pl.when(pl.col("htsc_code").is_in(targets) & (pl.col("begin_date") == pl.col("_last_begin")))
                .then(pl.max_horizontal(pl.col("end_date"), next_end))
                .otherwise(pl.col("end_date")).cast(pl.Date).alias("end_date")
            ).drop("_last_begin", "_next_begin")
            merged = pl.concat([extended, fresh], how="diagonal_relaxed").sort(["htsc_code", "begin_date"])
            tmp = path.with_name(path.stem + "._writing_.parquet")
            merged.write_parquet(str(tmp), compression="zstd")
            os.replace(str(tmp), str(path))
            return path, len(merged)
        merged = pl.concat([old, new_seg], how="diagonal_relaxed")
    else:
        merged = new_seg

    std_cols = ["htsc_code", "begin_date", "end_date", "xdy"]
    keep = [c for c in std_cols if c in merged.columns]
    merged = merged.select(keep) if keep else merged
    merged = merged.with_columns(
        pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code")
    )
    merged = merged.with_columns(
        [
            pl.col("begin_date").cast(pl.Date, strict=False),
            pl.col("end_date").cast(pl.Date, strict=False),
            pl.col("xdy").cast(pl.Float64, strict=False),
        ]
    )
    merged = fix_adj_segment_open_ends_pl(merged, segment_end_cap)
    merged = merged.drop_nulls(subset=["htsc_code", "begin_date", "end_date"])
    n_before_collapse = len(merged)
    # old 在前、从最新 raw 生成的 new_seg 在后。同一事件必须保留新值，
    # 不能按 end_date 排序取末条：旧末段可能更长，会覆盖已修正的倍率，
    # 并与后来新增的事件分段重叠。去重前也不能用无序 unique 打乱优先级。
    merged = merged.unique(
        subset=["htsc_code", "begin_date"], keep="last", maintain_order=True
    )
    if len(merged) < n_before_collapse:
        print(f"✓ 已按 (htsc_code, begin_date) 合并重复分段 {n_before_collapse - len(merged)} 行")
    merged = merged.sort(["htsc_code", "begin_date", "end_date"])

    cap_d = _to_py_date(segment_end_cap) if segment_end_cap is not None else None
    if cap_d is not None:
        merged = extend_last_segment_end_to_cap(
            merged, cap_d, only_htsc_codes=set(new_seg.get_column("htsc_code").unique().to_list()))

    n = len(merged)
    tmp = path.with_name(path.stem + "._writing_.parquet")
    merged.write_parquet(str(tmp), compression="zstd")
    os.replace(str(tmp), str(path))
    print(f"✓ 已写入复权分段 parquet: {path}  共 {n} 行")
    return path, n


def load_segments_for_codes(base_dir: str, codes: set[str] | None = None) -> pl.DataFrame:
    path = Path(base_dir) / ADJ_SEGMENTS_PARQUET_NAME
    if not path.is_file():
        return pl.DataFrame(schema={"htsc_code": pl.Utf8, "begin_date": pl.Date, "end_date": pl.Date, "xdy": pl.Float64})
    seg = pl.read_parquet(str(path)).with_columns(
        pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
        pl.col("begin_date").cast(pl.Date, strict=False),
        pl.col("end_date").cast(pl.Date, strict=False),
        pl.col("xdy").cast(pl.Float64, strict=False),
    )
    if codes:
        seg = seg.filter(pl.col("htsc_code").is_in(sorted(normalize_code(c) for c in codes)))
    return seg.drop_nulls(subset=["htsc_code", "begin_date", "end_date", "xdy"]).sort(["htsc_code", "begin_date", "end_date"])


def _wide_date_columns_to_slash(wide: pl.DataFrame) -> pl.DataFrame:
    rename = {}
    for c in wide.columns:
        if c == "htsc_code":
            continue
        try:
            d = datetime.strptime(str(c)[:10], "%Y-%m-%d").date()
            rename[c] = f"{d.year}/{d.month}/{d.day}"
        except ValueError:
            pass
    return wide.rename(rename) if rename else wide


def _wide_fill_blank_with_one(wide: pl.DataFrame, *, code_col: str = "htsc_code") -> pl.DataFrame:
    cols = [c for c in wide.columns if c != code_col]
    if not cols:
        return wide
    return wide.with_columns([pl.col(c).fill_null(1.0).fill_nan(1.0).alias(c) for c in cols])


def _seg_parse_dates(seg: pl.DataFrame) -> pl.DataFrame:
    out = seg
    for name in ("begin_date", "end_date"):
        dt = out.schema[name]
        if dt == pl.Utf8 or dt == pl.String:
            out = out.with_columns(
                pl.col(name)
                .str.to_datetime("%Y-%m-%d %H:%M:%S", strict=False)
                .cast(pl.Date)
                .alias(name)
            )
        else:
            out = out.with_columns(pl.col(name).cast(pl.Date).alias(name))
    return out


def build_monthly_xdy_wide_frames(
    seg: pl.DataFrame,
    *,
    only_htsc_codes: set[str] | None = None,
) -> dict[tuple[int, int], pl.DataFrame]:
    if seg.is_empty():
        return {}
    work = seg.select(
        pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
        pl.col("begin_date").cast(pl.Date, strict=False),
        pl.col("end_date").cast(pl.Date, strict=False),
        pl.col("xdy").cast(pl.Float64, strict=False).alias("post_adj_cum"),
    )
    if only_htsc_codes:
        work = work.filter(pl.col("htsc_code").is_in(sorted(normalize_code(c) for c in only_htsc_codes)))
    work = work.drop_nulls(subset=["htsc_code", "begin_date", "end_date", "post_adj_cum"])
    if work.is_empty():
        return {}
    work = _seg_parse_dates(work)
    long_df = (
        work.with_columns(
            pl.date_ranges(
                pl.col("begin_date"),
                pl.col("end_date"),
                interval="1d",
            ).alias("date")
        )
        .explode("date")
        .with_columns(
            pl.col("date").dt.year().alias("_year"),
            pl.col("date").dt.month().alias("_month"),
        )
    )
    result: dict[tuple[int, int], pl.DataFrame] = {}
    for (year_value, month_value), chunk in long_df.group_by(["_year", "_month"], maintain_order=True):
        wide = chunk.pivot(
            on="date",
            index="htsc_code",
            values="post_adj_cum",
            aggregate_function="first",
        )
        wide = _wide_fill_blank_with_one(_wide_date_columns_to_slash(wide))
        result[(int(year_value), int(month_value))] = wide
    return result


def write_monthly_xdy_wide_frames(
    monthly_frames: dict[tuple[int, int], pl.DataFrame],
    *,
    base_dir: str,
    replace_codes: set[str] | None = None,
    append_only: bool = False,
) -> int:
    wide_root = Path(base_dir) / WIDE_XDY_DIR_NAME
    total_months = 0
    normalized_codes = {normalize_code(c) for c in (replace_codes or set())}
    for (year_value, month_value), frame in monthly_frames.items():
        month_dir = wide_root / f"year={year_value:04d}" / f"month={month_value:02d}"
        month_dir.mkdir(parents=True, exist_ok=True)
        path = month_dir / "merged.parquet"
        merged = frame
        if path.is_file():
            old = pl.read_parquet(str(path))
            if append_only:
                # 旧矩阵中已存在的单元格（包括NULL）保留；只加入新日期列/新证券。
                old_pd = old.to_pandas().set_index("htsc_code")
                new_pd = frame.to_pandas().set_index("htsc_code")
                new_rows = new_pd.index.difference(old_pd.index)
                new_columns = new_pd.columns.difference(old_pd.columns)
                if new_rows.empty and new_columns.empty:
                    continue
                combined = new_pd.reindex(index=old_pd.index.union(new_pd.index),
                                           columns=old_pd.columns.union(new_pd.columns, sort=False))
                combined.loc[old_pd.index, old_pd.columns] = old_pd
                merged = pl.from_pandas(combined.reset_index()).sort("htsc_code")
                tmp = path.with_name(path.stem + "._writing_.parquet")
                merged.write_parquet(str(tmp), compression="zstd")
                os.replace(str(tmp), str(path))
                total_months += 1
                continue
            if normalized_codes and "htsc_code" in old.columns:
                old = old.filter(~pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().is_in(sorted(normalized_codes)))
            merged = pl.concat([old, frame], how="diagonal_relaxed")
        merged = merged.with_columns(
            pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code")
        )
        merged = merged.unique(subset=["htsc_code"], keep="last").sort("htsc_code")
        tmp = path.with_name(path.stem + "._writing_.parquet")
        merged.write_parquet(str(tmp), compression="zstd")
        os.replace(str(tmp), str(path))
        total_months += 1
    return total_months


def build_monthly_adj_factor_daily_frames(
    seg: pl.DataFrame,
    *,
    only_htsc_codes: set[str] | None = None,
    start_date: date = ADJ_FACTOR_DAILY_START_DATE,
    end_date: date | None = None,
) -> dict[tuple[int, int], pl.DataFrame]:
    """Build daily long-table backward adjustment factors from xdy segments."""
    if seg.is_empty():
        return {}
    start_lit = pl.lit(start_date).cast(pl.Date)
    end_lit = pl.lit(end_date).cast(pl.Date) if end_date is not None else None
    work = seg.select(
        pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
        pl.col("begin_date").cast(pl.Date, strict=False),
        pl.col("end_date").cast(pl.Date, strict=False),
        pl.col("xdy").cast(pl.Float64, strict=False),
    )
    if only_htsc_codes:
        work = work.filter(pl.col("htsc_code").is_in(sorted(normalize_code(c) for c in only_htsc_codes)))
    work = work.drop_nulls(subset=["htsc_code", "begin_date", "end_date", "xdy"])
    if work.is_empty():
        return {}

    # xdy/dr is the single-event adjustment multiplier.  Event identity is
    # (htsc_code, begin_date), not the numeric xdy value: two different
    # corporate actions may legitimately have the same multiplier and must
    # both participate in the cumulative product.
    work = (
        _seg_parse_dates(work)
        .sort(["htsc_code", "begin_date", "end_date"])
        .with_columns(
            pl.col("xdy")
            .cum_prod()
            .over("htsc_code")
            .alias("adj_factor")
        )
        .with_columns(
            pl.max_horizontal(pl.col("begin_date"), start_lit).alias("_begin"),
            (pl.min_horizontal(pl.col("end_date"), end_lit) if end_lit is not None else pl.col("end_date")).alias("_end"),
        )
        .filter(pl.col("_begin") <= pl.col("_end"))
    )
    if work.is_empty():
        return {}

    long_df = (
        work.with_columns(
            pl.date_ranges(
                pl.col("_begin"),
                pl.col("_end"),
                interval="1d",
            ).alias("time")
        )
        .explode("time")
        .select(
            pl.col("htsc_code"),
            pl.col("time").cast(pl.Date).alias("time"),
            pl.col("adj_factor").cast(pl.Float64).alias("adj_factor"),
        )
        .unique(subset=["htsc_code", "time"], keep="last")
        .sort(["htsc_code", "time"])
        .with_columns(
            pl.col("time").dt.year().alias("_year"),
            pl.col("time").dt.month().alias("_month"),
        )
    )

    result: dict[tuple[int, int], pl.DataFrame] = {}
    for (year_value, month_value), chunk in long_df.group_by(["_year", "_month"], maintain_order=True):
        result[(int(year_value), int(month_value))] = (
            chunk.drop(["_year", "_month"])
            .sort(["htsc_code", "time"])
        )
    return result


def write_monthly_adj_factor_daily_frames(
    monthly_frames: dict[tuple[int, int], pl.DataFrame],
    *,
    base_dir: str,
    replace_codes: set[str] | None = None,
    append_only: bool = False,
) -> int:
    daily_root = Path(base_dir) / ADJ_FACTOR_DAILY_DIR_NAME
    total_months = 0
    normalized_codes = {normalize_code(c) for c in (replace_codes or set())}
    for (year_value, month_value), frame in monthly_frames.items():
        month_dir = daily_root / f"year={year_value:04d}" / f"month={month_value:02d}"
        month_dir.mkdir(parents=True, exist_ok=True)
        path = month_dir / "merged.parquet"
        new_df = (
            frame.select(
                pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
                pl.col("time").cast(pl.Date, strict=False).alias("time"),
                pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
            )
            .drop_nulls(subset=["htsc_code", "time", "adj_factor"])
            .unique(subset=["htsc_code", "time"], keep="last")
            .sort(["htsc_code", "time"])
        )
        merged = new_df
        if path.is_file():
            old = pl.read_parquet(str(path)).select(
                pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
                pl.col("time").cast(pl.Date, strict=False).alias("time"),
                pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
            )
            if append_only:
                limits = old.group_by("htsc_code").agg(pl.col("time").max().alias("_stored_until"))
                new_df = new_df.join(limits, on="htsc_code", how="left").filter(
                    pl.col("_stored_until").is_null() | (pl.col("time") > pl.col("_stored_until"))
                ).drop("_stored_until")
                if new_df.is_empty():
                    continue
            elif normalized_codes:
                old = old.filter(~pl.col("htsc_code").is_in(sorted(normalized_codes)))
            merged = pl.concat([old, new_df], how="vertical_relaxed")
        merged = (
            merged.drop_nulls(subset=["htsc_code", "time"] if append_only else ["htsc_code", "time", "adj_factor"])
            .unique(subset=["htsc_code", "time"], keep="last")
            .sort(["htsc_code", "time"])
        )
        tmp = path.with_name(path.stem + "._writing_.parquet")
        merged.write_parquet(str(tmp), compression="zstd")
        os.replace(str(tmp), str(path))
        total_months += 1
    return total_months


def parse_qmt_event_date(value: Any) -> pd.Timestamp | pd.NaT:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return pd.NaT
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat"}:
        return pd.NaT
    if text.endswith(".0"):
        text = text[:-2]
    if text.isdigit():
        if len(text) >= 13:
            return pd.to_datetime(int(text), unit="ms", errors="coerce").floor("D")
        if len(text) >= 8:
            return pd.to_datetime(text[:8], format="%Y%m%d", errors="coerce")
    return pd.to_datetime(text, errors="coerce").floor("D")


def parse_raw_factor_tables_arg(value: str) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def load_xtquant_sector_universe(sector_name: str) -> list[str]:
    xtdata.download_sector_data()
    stock_list = xtdata.get_stock_list_in_sector(sector_name)
    if not stock_list:
        raise RuntimeError(f"xtquant 板块股票池为空: {sector_name}")
    return sorted({normalize_code(code) for code in stock_list if str(code).strip()})


def resolve_codes(sector_name: str, codes_arg: str | None = None) -> list[str]:
    manual = [normalize_code(part) for part in str(codes_arg or "").replace("，", ",").split(",") if part.strip()]
    if manual:
        return sorted(set(manual))
    return load_xtquant_sector_universe(sector_name)


def format_qmt_day(value: datetime | date) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    return datetime.combine(value, datetime.min.time()).strftime("%Y%m%d")


def normalize_qmt_divid_frame(raw_df: pd.DataFrame, code: str, updated_at: str) -> pd.DataFrame:
    if raw_df is None or raw_df.empty:
        return pd.DataFrame(columns=RAW_COLUMNS)
    out = raw_df.copy()
    if "time" not in out.columns:
        out = out.reset_index()
        if "index" in out.columns:
            out["time"] = out["index"]
    out["htsc_code"] = normalize_code(code)
    out["event_date"] = out["time"].map(parse_qmt_event_date)
    out["updated_at"] = updated_at
    for col in ("interest", "stockBonus", "stockGift", "allotNum", "allotPrice", "gugai", "dr", "time"):
        if col not in out.columns:
            out[col] = pd.NA
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["htsc_code", "event_date", "dr"]).copy()
    out = out.drop_duplicates(subset=["htsc_code", "event_date"], keep="last")
    return out[list(RAW_COLUMNS)].sort_values(["event_date", "htsc_code"]).reset_index(drop=True)


def apply_verified_announcement_corrections(pdf: pd.DataFrame) -> pd.DataFrame:
    """Only change the conversion copy; never replace the vendor raw evidence.

    Corrections are keyed by stock and effective event date. Unexpected source
    revisions must be investigated instead of silently pinning an old override.
    The tolerance below describes each vendor record's stored precision, not a
    rounding/tolerance policy for factor signals.
    """
    payload = json.loads(ANNOUNCEMENT_CORRECTIONS_PATH.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or not isinstance(payload.get("records"), list):
        raise ValueError("公告复权修正表格式不正确，停止转换")
    result = pdf.copy()
    seen = set()
    for record in payload["records"]:
        code = normalize_code(record["htsc_code"])
        effective = pd.Timestamp(record["effective_date"]).normalize()
        key = (code, effective)
        if key in seen:
            raise ValueError(f"公告复权修正重复事件: {code} {effective.date()}")
        seen.add(key)
        previous = float(record["previous_close"])
        kind = record.get("reference_kind", "official_reference_price")
        if kind == "cash_dividend_theoretical_unrounded":
            price = Decimal(str(record["previous_close"]))
            cash = Decimal(str(record["cash_dividend_per_share"]))
            expected = Decimal(str(record["calculated_reference_price"]))
            if (not all(v.is_finite() for v in (price, cash, expected))
                    or not 0 < cash < price or expected != price - cash):
                raise ValueError(f"现金分红理论参考价不正确: {code} {effective.date()}")
            reference = float(expected)
            corrected = float(price / expected)
        elif kind == "official_reference_price":
            reference = float(record["official_reference_price"])
            corrected = previous / reference if reference > 0 else math.nan
        else:
            raise ValueError(f"未知公告复权参考价类型: {code} {kind}")
        known_vendor = float(record["known_vendor_dr"])
        if (not all(math.isfinite(v) and v > 0 for v in (previous, reference, known_vendor))
                or not record.get("approved_at") or not record.get("source_url")
                or not record.get("source_sha256")):
            raise ValueError(f"公告复权修正缺少有效值/批准/来源: {code} {effective.date()}")
        decimals = int(record["source_decimal_places"])
        if not 0 <= decimals <= 15:
            raise ValueError(f"公告复权来源精度不正确: {code}")
        tolerance = 10.0 ** (-decimals)
        stock_mask = result["htsc_code"].eq(code)
        mask = stock_mask & result["begin_date"].eq(effective)
        if "time" in result.columns and stock_mask.any():
            source_time = pd.to_numeric(result.loc[stock_mask, "time"], errors="coerce")
            decoded = (pd.to_datetime(source_time, unit="ms", utc=True, errors="coerce")
                       .dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize())
            expected_rows = decoded.eq(effective)
            if not result.loc[stock_mask, "begin_date"].loc[expected_rows].eq(effective).all():
                raise ValueError(f"公告生效日与转换日期冲突: {code} {effective.date()}")
            if mask.any() and not decoded.reindex(result.index[mask]).eq(effective).all():
                raise ValueError(f"公告事件缺少匹配的毫秒生效日: {code} {effective.date()}")
        if not mask.any():
            continue
        if kind == "cash_dividend_theoretical_unrounded":
            expected_terms = {"interest": float(cash), "stockBonus": 0.0, "stockGift": 0.0,
                              "allotNum": 0.0, "gugai": 0.0}
            for field, expected_value in expected_terms.items():
                if field not in result or not pd.to_numeric(
                        result.loc[mask, field], errors="coerce").eq(expected_value).all():
                    raise ValueError(f"现金分红公告来源条款冲突或缺失: {code} {effective.date()} {field}")
        for value in result.loc[mask, "xdy"]:
            if not (pd.notna(value) and math.isfinite(float(value)) and
                    (math.isclose(float(value), known_vendor, rel_tol=0.0, abs_tol=tolerance)
                     or math.isclose(float(value), corrected, rel_tol=0.0, abs_tol=tolerance))):
                raise ValueError(
                    f"公告复权事件出现新的来源冲突: {code} {effective.date()} dr={value}; "
                    "请核验更正公告/供应商版本，未覆盖原始值"
                )
        result.loc[mask, "xdy"] = corrected
    return result


def raw_events_to_adj_segments(raw: pd.DataFrame | pl.DataFrame, adj_end: date) -> pl.DataFrame:
    if isinstance(raw, pl.DataFrame):
        pdf = raw.to_pandas()
    else:
        pdf = raw.copy()
    if pdf.empty:
        return pl.DataFrame(schema={"htsc_code": pl.Utf8, "begin_date": pl.Date, "end_date": pl.Date, "xdy": pl.Float64})
    required = {"htsc_code", "event_date", "dr"}
    missing = sorted(required - set(pdf.columns))
    if missing:
        raise ValueError(f"QMT 原始事件缺少列: {missing}")
    pdf["htsc_code"] = pdf["htsc_code"].map(normalize_code)
    cap = pd.Timestamp(adj_end).normalize()
    # QMT time is aligned to the raw corporate-action event day. The legacy
    # Insight segment starts from the effective ex-right day, one calendar day later.
    pdf["begin_date"] = pd.to_datetime(pdf["event_date"], errors="coerce").dt.normalize() + pd.Timedelta(days=1)
    pdf["xdy"] = pd.to_numeric(pdf["dr"], errors="coerce")
    pdf = apply_verified_announcement_corrections(pdf)
    pdf = pdf.dropna(subset=["htsc_code", "begin_date", "xdy"])
    pdf = pdf[pdf["begin_date"] <= cap].copy()
    pdf = pdf[pdf["xdy"] > 0].copy()
    if pdf.empty:
        return pl.DataFrame(schema={"htsc_code": pl.Utf8, "begin_date": pl.Date, "end_date": pl.Date, "xdy": pl.Float64})
    pdf = pdf.sort_values(["htsc_code", "begin_date"]).drop_duplicates(["htsc_code", "begin_date"], keep="last")
    pdf["next_begin"] = pdf.groupby("htsc_code")["begin_date"].shift(-1)
    pdf["end_date"] = pdf["next_begin"].sub(pd.Timedelta(days=1)).fillna(cap)
    pdf["end_date"] = pdf[["begin_date", "end_date"]].max(axis=1)
    out = pl.from_pandas(pdf[["htsc_code", "begin_date", "end_date", "xdy"]])
    return (
        out.with_columns(
            pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase(),
            pl.col("begin_date").cast(pl.Date, strict=False),
            pl.col("end_date").cast(pl.Date, strict=False),
            pl.col("xdy").cast(pl.Float64, strict=False),
        )
        .drop_nulls(["htsc_code", "begin_date", "end_date", "xdy"])
        .sort(["htsc_code", "begin_date"])
    )


def _raw_is_readable_parquet(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= RAW_MIN_PARQUET_BYTES and not pl.read_parquet(str(path), n_rows=1).is_empty()
    except Exception:
        return False


def save_raw_partitioned_parquet(df: pd.DataFrame, raw_base_dir: str) -> list[tuple[int, int]]:
    if df is None or df.empty:
        return []
    pl_df = (
        pl.from_pandas(df)
        .with_columns(
            pl.col("event_date").cast(pl.Datetime, strict=False).dt.truncate("1d").alias("event_date"),
            pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
        )
        .drop_nulls(["htsc_code", "event_date"])
        .unique(subset=["htsc_code", "event_date"], keep="last")
        .sort(["event_date", "htsc_code"])
        .with_columns(
            pl.col("event_date").dt.year().alias("year"),
            pl.col("event_date").dt.month().alias("month"),
        )
    )
    touched: list[tuple[int, int]] = []
    for part in pl_df.partition_by(["year", "month"]):
        year = int(part["year"][0])
        month = int(part["month"][0])
        dir_path = Path(raw_base_dir) / f"year={year}" / f"month={month:02d}"
        dir_path.mkdir(parents=True, exist_ok=True)
        file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{os.getpid()}_year_{year}_month_{month:02d}.parquet"
        save_df = part.drop(["year", "month"])
        save_df.write_parquet(str(dir_path / file_name), compression="zstd")
        touched.append((year, month))
        print(f"[OK] 已保存 QMT 原始复权事件: {dir_path / file_name} ({len(save_df)} 条)")
    return touched


def rebuild_raw_merged_parquets(raw_base_dir: str, touched: set[tuple[int, int]]) -> None:
    for year, month in sorted(touched):
        month_dir = Path(raw_base_dir) / f"year={year}" / f"month={month:02d}"
        merged_path = month_dir / RAW_MERGED_FILE_NAME
        raw_files = sorted(path for path in month_dir.glob("*.parquet") if path.name != RAW_MERGED_FILE_NAME)
        inputs = ([merged_path] if merged_path.exists() else []) + raw_files
        inputs = [path for path in inputs if _raw_is_readable_parquet(path)]
        if not inputs:
            continue
        old = pl.read_parquet(str(merged_path)) if merged_path.is_file() else pl.DataFrame()
        new_paths = [path for path in inputs if path != merged_path]
        new = pl.concat([pl.read_parquet(str(path)) for path in new_paths], how="diagonal_relaxed") if new_paths else pl.DataFrame()
        if not old.is_empty() and not new.is_empty():
            limits = old.group_by("htsc_code").agg(pl.col("event_date").max().alias("_stored_until"))
            new = new.join(limits, on="htsc_code", how="left").filter(
                pl.col("_stored_until").is_null() | (pl.col("event_date") > pl.col("_stored_until"))
            ).drop("_stored_until")
        merged = pl.concat([old, new], how="diagonal_relaxed")
        merged = (
            merged.with_columns(
                pl.col("event_date").cast(pl.Datetime, strict=False).dt.truncate("1d").alias("event_date"),
                pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().alias("htsc_code"),
            )
            .drop_nulls(["htsc_code", "event_date"])
            .unique(subset=["htsc_code", "event_date"], keep="last")
            .sort(["event_date", "htsc_code"])
        )
        tmp = merged_path.with_name(f"{merged_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        merged.write_parquet(str(tmp), compression="zstd")
        tmp.replace(merged_path)
        for raw_file in raw_files:
            try:
                raw_file.unlink()
            except OSError as exc:
                print(f"[WARN] 删除原始 parquet 失败: {raw_file} | {exc}")
        print(f"[OK] 已重建 QMT 原始事件 merged: {merged_path}")


def scan_raw_latest_event_dates(raw_base_dir: str) -> dict[str, datetime]:
    return latest_times(raw_base_dir, "event_date", date_only=False)


def load_raw_events(raw_base_dir: str, codes: set[str] | None = None) -> pl.DataFrame:
    base = Path(raw_base_dir)
    pattern = str(base / "year=*" / "month=*" / RAW_MERGED_FILE_NAME).replace("\\", "/")
    if not any(base.glob("year=*/month=*/merged.parquet")):
        return pl.DataFrame(schema={col: pl.Utf8 for col in RAW_COLUMNS})
    try:
        lf = pl.scan_parquet(pattern)
        if codes:
            normalized = sorted(normalize_code(code) for code in codes)
            lf = lf.filter(pl.col("htsc_code").cast(pl.Utf8).str.strip_chars().str.to_uppercase().is_in(normalized))
        return lf.collect(engine="streaming")
    except Exception as exc:
        raise RuntimeError("已有复权事件读取失败，不能按无事件推进查询进度") from exc


def fetch_qmt_divid_factors(codes: list[str], start_date: datetime, end_date: datetime, sleep_sec: float,
                            *, completed_codes: set[str] | None = None) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    failed: list[str] = []
    start_text = format_qmt_day(start_date)
    end_text = format_qmt_day(end_date)
    updated_at = datetime.now().isoformat(timespec="seconds")
    total = len(codes)
    for idx, code in enumerate(codes, start=1):
        if idx == 1 or idx % 200 == 0 or idx == total:
            print(f"QMT 复权事件进度 {idx}/{total} {code}")
        try:
            raw = xtdata.get_divid_factors(code, start_text, end_text)
            frame = normalize_qmt_divid_frame(raw, code, updated_at)
            if not frame.empty:
                # event_date retains the UTC calendar date from QMT's millis;
                # conversion maps that event to the next Beijing effective day.
                dates = pd.to_datetime(frame["event_date"]) + pd.Timedelta(days=1)
                frame = frame.loc[dates.between(pd.Timestamp(start_date), pd.Timestamp(end_date))].copy()
            if completed_codes is not None:
                completed_codes.add(code)
            if not frame.empty:
                parts.append(frame)
        except Exception as exc:
            failed.append(code)
            print(f"[WARN] {code} get_divid_factors 失败: {exc}")
        time.sleep(sleep_sec)
    if failed:
        preview = ", ".join(failed[:40])
        more = f" ...共{len(failed)}只" if len(failed) > 40 else ""
        print(f"[WARN] 未拉到 QMT 复权事件的代码 {len(failed)} 只: {preview}{more}")
    if not parts:
        return pd.DataFrame(columns=RAW_COLUMNS)
    out = pd.concat(parts, ignore_index=True)
    return out.drop_duplicates(["htsc_code", "event_date"], keep="last").reset_index(drop=True)


def build_codes_to_fetch(all_codes: list[str], latest_map: dict[str, datetime], default_start: datetime, overlap_days: int) -> tuple[list[str], datetime]:
    if not latest_map:
        return all_codes, default_start
    latest = max(latest_map.values())
    start_date = latest - timedelta(days=overlap_days)
    return all_codes, start_date.replace(hour=0, minute=0, second=0, microsecond=0)


def build_incremental_plan(codes, latest_map, default_start, end_date):
    plan = {}
    for code in sorted({normalize_code(code) for code in codes}):
        latest = latest_map.get(code)
        start = default_start if latest is None else latest + timedelta(days=1)
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        if start <= end_date:
            plan.setdefault(start, []).append(code)
    return dict(sorted(plan.items()))


def scan_processed_dates(final_base_dir):
    return latest_times(Path(final_base_dir) / ADJ_FACTOR_DAILY_DIR_NAME)


def write_final_outputs_from_raw(raw_base_dir: str, final_base_dir: str, adj_end: date, codes: set[str] | None = None,
                                 *, append_only: bool = False) -> None:
    raw_pl = load_raw_events(raw_base_dir, codes)
    if raw_pl.is_empty():
        print("[WARN] 未找到可转换的 QMT 原始复权事件。")
        return
    seg = raw_events_to_adj_segments(raw_pl, adj_end)
    if seg.is_empty():
        print("[WARN] QMT 原始事件转换后无有效分段。")
        return
    merge_and_write_adj_segments_parquet(seg, final_base_dir, segment_end_cap=adj_end, append_only=append_only)
    affected_codes = set(codes or seg.get_column("htsc_code").unique().to_list())
    affected_seg = load_segments_for_codes(final_base_dir, affected_codes)
    monthly_frames = build_monthly_xdy_wide_frames(affected_seg, only_htsc_codes=affected_codes)
    touched = write_monthly_xdy_wide_frames(monthly_frames, base_dir=final_base_dir, replace_codes=affected_codes,
                                            append_only=append_only)
    print(f"[OK] QMT 复权分段与 wide_xdy 已更新，wide_xdy 分区数: {touched}")
    daily_frames = build_monthly_adj_factor_daily_frames(
        affected_seg,
        only_htsc_codes=affected_codes,
        start_date=ADJ_FACTOR_DAILY_START_DATE,
        end_date=adj_end,
    )
    daily_touched = write_monthly_adj_factor_daily_frames(
        daily_frames,
        base_dir=final_base_dir,
        replace_codes=affected_codes,
        append_only=append_only,
    )
    print(f"[OK] QMT adj_factor_daily 已更新，分区数: {daily_touched}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="QMT 日频复权因子：先保存原始除权除息事件，再转换为现有 xdy 分段和 wide_xdy")
    parser.add_argument("--raw-base-dir", default=RAW_BASE_DIR_DEFAULT, help="QMT 原始除权除息事件输出目录")
    parser.add_argument("--final-base-dir", default=FINAL_BASE_DIR_DEFAULT, help="处理后的 stock_adj_daily 输出目录")
    parser.add_argument("--sector-name", default=DEFAULT_SECTOR_NAME, help="xtquant 板块名称，默认 沪深A股")
    parser.add_argument("--codes", default="", help="逗号分隔手动股票代码；不填则使用板块股票池")
    parser.add_argument("--default-start", default=DEFAULT_START_DATE, help="首次全量起始日，YYYY-MM-DD")
    parser.add_argument("--adj-end", default=datetime.now().strftime("%Y-%m-%d"), help="转换后末段结束日，YYYY-MM-DD")
    parser.add_argument("--overlap-days", type=int, default=DEFAULT_OVERLAP_DAYS, help="兼容参数；日常只追加，必须为0")
    parser.add_argument("--sleep-sec", type=float, default=DEFAULT_SLEEP_SEC, help="逐只请求间隔秒")
    parser.add_argument("--max-codes", type=int, default=0, help="调试用，只处理前 N 只")
    parser.add_argument("--raw-only", action="store_true", help="只拉取并保存 QMT 原始事件，不生成最终分段")
    parser.add_argument("--convert-only", action="store_true", help="只读取已保存 raw 并转换最终分段，不请求 QMT")
    parser.add_argument("--no-incremental", action="store_true", help="忽略 raw 最新事件日期，从 default-start 全量请求")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.overlap_days:
        raise ValueError("日常复权增量只取新日期，--overlap-days 必须为0")
    raw_base_dir = str(args.raw_base_dir).strip() or RAW_BASE_DIR_DEFAULT
    final_base_dir = str(args.final_base_dir).strip() or FINAL_BASE_DIR_DEFAULT
    adj_end_dt = datetime.strptime(args.adj_end, "%Y-%m-%d")
    default_start = datetime.strptime(args.default_start, "%Y-%m-%d")
    codes = resolve_codes(args.sector_name, args.codes)
    if args.max_codes > 0:
        codes = codes[: args.max_codes]
    code_set = set(codes)

    if args.convert_only:
        write_final_outputs_from_raw(raw_base_dir, final_base_dir, adj_end_dt.date(), code_set if args.codes or args.max_codes > 0 else None)
        return

    cursor_path = Path(raw_base_dir) / "_meta" / "incremental_checked_until.json"
    cursor = json.loads(cursor_path.read_text(encoding="utf-8")) if cursor_path.is_file() else {"schema_version": 1, "checked_until": {}}
    if cursor.get("schema_version") != 1 or not isinstance(cursor.get("checked_until"), dict):
        raise ValueError("复权逐证券查询进度无效")
    processed_dates = scan_processed_dates(final_base_dir)
    latest_map = {}
    if not args.no_incremental:
        for mapping in (scan_raw_latest_event_dates(raw_base_dir), processed_dates,
                        {code: datetime.strptime(day, "%Y-%m-%d") for code, day in cursor["checked_until"].items()}):
            for code, day in mapping.items():
                latest_map[code] = max(latest_map.get(code, day), day)
    plan = build_incremental_plan(codes, latest_map, default_start, adj_end_dt)
    requested_codes = {code for group in plan.values() for code in group}
    completed_codes: set[str] = set()
    for start_date, fetch_codes in plan.items():
        print(f"QMT 原始复权事件请求: {len(fetch_codes)} 只 | {start_date.date()} ~ {adj_end_dt.date()}")
        raw = fetch_qmt_divid_factors(fetch_codes, start_date, adj_end_dt, args.sleep_sec,
                                      completed_codes=completed_codes)
        touched = set(save_raw_partitioned_parquet(raw, raw_base_dir))
        rebuild_raw_merged_parquets(raw_base_dir, touched)

    # 只加工查询成功或已确认覆盖目标日的证券；接口失败不能抬高加工水位。
    conversion_codes = (code_set - requested_codes) | completed_codes
    conversion_codes = {code for code in conversion_codes
                        if processed_dates.get(code, datetime.min) < adj_end_dt}
    if not args.raw_only and conversion_codes:
        write_final_outputs_from_raw(raw_base_dir, final_base_dir, adj_end_dt.date(), conversion_codes,
                                     append_only=True)

    if completed_codes:
        for code in completed_codes:
            cursor["checked_until"][code] = max(cursor["checked_until"].get(code, ""), args.adj_end)
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = cursor_path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(cursor, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(cursor_path)
    failed_codes = requested_codes - completed_codes
    if failed_codes:
        raise RuntimeError(f"复权查询失败 {len(failed_codes)} 只，未推进其查询或加工水位: {', '.join(sorted(failed_codes))}")


if __name__ == "__main__":
    main()
    refresh_used_indexes()
