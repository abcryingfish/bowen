"""ZXW 因子热缓存快照与全因子水位清单管理。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping

import pandas as pd
import duckdb


CACHE_SCHEMA_VERSION = 2
MAX_SNAPSHOTS = 5
RECENT_COVERAGE_DAYS = 45
MIN_PREVIOUS_DAY_COVERAGE_RATIO = 0.80


def _atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _factor_watermarks(base_dir: Path, factor_ids: set[str]) -> dict[str, str | None]:
    """每个因子只读取最新月份 merged 的 Parquet footer，不扫描历史数据行。"""
    result: dict[str, str | None] = {factor_id: None for factor_id in sorted(factor_ids)}
    latest_months: dict[str, tuple[int, int, Path]] = {}
    for path in base_dir.glob("factor=*/year=*/month=*/merged.parquet"):
        match = re.search(r"factor=([^\\/]+)[\\/]year=(\d{4})[\\/]month=(\d{2})", str(path))
        if not match:
            continue
        factor_id = match.group(1).strip()
        if factor_id not in result:
            continue
        key = (int(match.group(2)), int(match.group(3)))
        previous = latest_months.get(factor_id)
        if previous is None or key > previous[:2]:
            latest_months[factor_id] = (key[0], key[1], path.parent)
            continue
    paths: list[str] = []
    for _, _, month_dir in latest_months.values():
        merged = month_dir / "merged.parquet"
        candidates = ([merged] if merged.is_file() else []) + sorted(month_dir.glob("part_*.parquet"))
        paths.extend(str(path).replace("\\", "/") for path in candidates)
    if not paths:
        return result
    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(
            """
            SELECT file_name, stats_max_value
            FROM parquet_metadata(?)
            WHERE path_in_schema = 'time'
            """,
            [paths],
        ).fetchall()
    finally:
        con.close()
    for file_name, max_dt in rows:
        match = re.search(r"[\\/]factor=([^\\/]+)[\\/]year=", str(file_name))
        factor_id = match.group(1).strip() if match else ""
        if factor_id not in result or max_dt is None:
            continue
        value = pd.Timestamp(max_dt).strftime("%Y-%m-%d")
        current = result[factor_id]
        result[factor_id] = max(current, value) if current is not None else value
    return result


def _month_starts(start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    cursor = pd.Timestamp(year=start.year, month=start.month, day=1)
    end_month = pd.Timestamp(year=end.year, month=end.month, day=1)
    months: list[pd.Timestamp] = []
    while cursor <= end_month:
        months.append(cursor)
        cursor += pd.offsets.MonthBegin(1)
    return months


def _recent_factor_paths(
    base_dir: Path,
    factor_ids: set[str],
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> list[str]:
    paths: list[str] = []
    months = _month_starts(start, end)
    for factor_id in sorted(factor_ids):
        factor_dir = base_dir / f"factor={factor_id}"
        for month in months:
            merged = (
                factor_dir
                / f"year={month.year:04d}"
                / f"month={month.month:02d}"
                / "merged.parquet"
            )
            if merged.is_file() and merged.stat().st_size >= 12:
                paths.append(str(merged).replace("\\", "/"))
    return paths


def _recent_factor_coverage_issues(
    base_dir: Path,
    factor_ids: set[str],
    target: pd.Timestamp,
    *,
    coverage_days: int = RECENT_COVERAGE_DAYS,
    min_previous_day_ratio: float = MIN_PREVIOUS_DAY_COVERAGE_RATIO,
) -> tuple[list[dict[str, object]], str]:
    """检查最近交易日的代码覆盖突降、整日缺失及主键质量。"""
    if not 0.0 < float(min_previous_day_ratio) <= 1.0:
        raise ValueError("min_previous_day_ratio 必须位于 (0, 1]")
    audit_start = target - pd.Timedelta(days=max(1, int(coverage_days)))
    paths = _recent_factor_paths(base_dir, factor_ids, audit_start, target)
    if not paths:
        return [], audit_start.strftime("%Y-%m-%d")

    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(
            """
            SELECT
                CAST(factor AS VARCHAR) AS factor_id,
                CAST(time AS DATE) AS trade_date,
                COUNT(*) AS row_count,
                COUNT(DISTINCT UPPER(TRIM(CAST(htsc_code AS VARCHAR)))) AS code_count,
                SUM(
                    CASE
                        WHEN htsc_code IS NULL
                          OR TRIM(CAST(htsc_code AS VARCHAR)) = ''
                          OR time IS NULL
                        THEN 1 ELSE 0
                    END
                ) AS null_key_count
            FROM read_parquet(?, hive_partitioning=true, union_by_name=true)
            WHERE time IS NULL
               OR CAST(time AS DATE) BETWEEN ? AND ?
            GROUP BY 1, 2
            """,
            [paths, audit_start.date(), target.date()],
        ).fetchall()
    finally:
        con.close()

    observations: dict[str, dict[pd.Timestamp, dict[str, int]]] = {}
    date_factor_counts: dict[pd.Timestamp, int] = {}
    issues: list[dict[str, object]] = []
    for factor_id, raw_date, row_count, code_count, null_key_count in rows:
        normalized_id = str(factor_id).strip()
        if normalized_id not in factor_ids:
            continue
        if raw_date is None:
            if int(null_key_count or 0) > 0:
                issues.append(
                    {
                        "factor_id": normalized_id,
                        "trade_date": None,
                        "issue": "null_primary_key",
                        "null_key_count": int(null_key_count or 0),
                    }
                )
            continue
        trade_date = pd.Timestamp(raw_date).floor("D")
        observations.setdefault(normalized_id, {})[trade_date] = {
            "row_count": int(row_count or 0),
            "code_count": int(code_count or 0),
            "null_key_count": int(null_key_count or 0),
        }
        date_factor_counts[trade_date] = date_factor_counts.get(trade_date, 0) + 1

    max_date_presence = max(date_factor_counts.values(), default=0)
    expected_date_threshold = max(1, math.ceil(max_date_presence * 0.50))
    expected_dates = sorted(
        trade_date
        for trade_date, presence in date_factor_counts.items()
        if presence >= expected_date_threshold
    )

    for factor_id in sorted(factor_ids):
        by_date = observations.get(factor_id, {})
        previous_count: int | None = None
        previous_date: pd.Timestamp | None = None
        for trade_date in expected_dates:
            item = by_date.get(trade_date)
            if item is None:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "missing_trade_date",
                    }
                )
                previous_count = None
                previous_date = None
                continue

            row_count = item["row_count"]
            code_count = item["code_count"]
            duplicate_rows = max(0, row_count - code_count)
            if duplicate_rows:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "duplicate_primary_key",
                        "duplicate_rows": duplicate_rows,
                    }
                )
            if item["null_key_count"]:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "null_primary_key",
                        "null_key_count": item["null_key_count"],
                    }
                )
            if previous_count and code_count < previous_count * float(min_previous_day_ratio):
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "code_coverage_drop",
                        "previous_trade_date": previous_date.strftime("%Y-%m-%d") if previous_date is not None else None,
                        "previous_code_count": previous_count,
                        "code_count": code_count,
                        "coverage_ratio": round(code_count / previous_count, 6),
                    }
                )
            previous_count = code_count
            previous_date = trade_date

    issues.sort(
        key=lambda item: (
            str(item.get("factor_id", "")),
            str(item.get("trade_date") or ""),
            str(item.get("issue", "")),
        )
    )
    return issues, audit_start.strftime("%Y-%m-%d")


def _state_last_date(path: Path) -> str | None:
    """读取状态文件的日期列；状态文件不存在或格式异常时返回 null。"""
    if not path.is_file():
        return None
    try:
        columns = pd.read_parquet(path, columns=["last_dt"])
        value = pd.to_datetime(columns["last_dt"], errors="coerce").max()
    except Exception:
        return None
    return pd.Timestamp(value).strftime("%Y-%m-%d") if pd.notna(value) else None


def _cache_entry(states: Path, source_name: str, target_text: str) -> dict[str, object]:
    source = states / source_name
    latest_last_dt = _state_last_date(source)
    if not source.is_file():
        cache_status = "missing"
    elif latest_last_dt is None:
        cache_status = "invalid"
    elif latest_last_dt < target_text:
        cache_status = "stale"
    else:
        cache_status = "ready"
    return {
        "latest_file": source_name,
        "status": cache_status,
        "latest_exists": source.is_file(),
        "latest_last_dt": latest_last_dt,
        "snapshot_eligible": latest_last_dt == target_text,
    }


def _snapshot_sort_key(path: Path) -> tuple[str, float]:
    match = re.search(r"_(\d{8})\.parquet$", path.name)
    return (match.group(1) if match else "00000000", path.stat().st_mtime)


def update_factor_cache_manifest(
    *,
    factor_base_dir: str | Path,
    target_date: str | pd.Timestamp,
    factor_ids: Mapping[str, str] | set[str],
    state_dir: str | Path,
    state_files: tuple[str, ...] = (
        "ama_latest_state.parquet",
        "chip_structure_latest_state.parquet",
        "sector_aggregate_latest_state.parquet",
        "bottom_fishing_history_latest_state.parquet",
    ),
    retired_factor_ids: set[str] | None = None,
    updated_factor_ids: Iterable[str] | Mapping[str, str] | None = None,
    rotate_snapshots: bool = True,
    recent_coverage_days: int = RECENT_COVERAGE_DAYS,
    min_previous_day_coverage_ratio: float = MIN_PREVIOUS_DAY_COVERAGE_RATIO,
) -> Path:
    """记录所有受管因子水位，并在完整时保存当日状态快照。

    ``updated_factors`` 表示本次运行实际产出或水位发生变化的因子，
    不再把所有已经覆盖目标日的因子误记为“本次更新”。
    """
    base = Path(factor_base_dir)
    states = Path(state_dir)
    target = pd.Timestamp(target_date).floor("D")
    # 主流程传入中文显示名 -> 稳定英文目录名；清单统一使用英文 ID。
    all_ids = {
        str(factor_id).strip()
        for factor_id in (factor_ids.values() if isinstance(factor_ids, Mapping) else factor_ids)
        if str(factor_id).strip()
    }
    retired = {
        str(factor_id).strip()
        for factor_id in (retired_factor_ids or set())
        if str(factor_id).strip()
    }
    # 退役因子可能仍存在于历史身份目录，但不再属于当前计算契约，
    # 不应阻塞完整水位，也不应触发伪造数据的补写。
    ids = all_ids.difference(retired)
    watermarks = _factor_watermarks(base, ids)
    target_text = target.strftime("%Y-%m-%d")
    manifest_path = states / "factor_cache_manifest.json"
    previous_watermarks: dict[str, str | None] = {}
    previous_manifest_exists = manifest_path.is_file()
    if previous_manifest_exists:
        try:
            previous_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            previous_values = previous_payload.get("factors", {})
            if isinstance(previous_values, dict):
                previous_watermarks = {
                    str(factor_id).strip(): (
                        str(value).strip() if value is not None and str(value).strip() else None
                    )
                    for factor_id, value in previous_values.items()
                    if str(factor_id).strip()
                }
        except (OSError, json.JSONDecodeError, TypeError):
            # 损坏的旧清单不能阻止当前水位重建；当前文件仍会原子替换。
            previous_watermarks = {}

    changed_by_watermark = {
        factor_id
        for factor_id, value in watermarks.items()
        if value is not None and value != previous_watermarks.get(factor_id)
    }
    if updated_factor_ids is None:
        explicit_updated: set[str] = set()
    else:
        raw_updated = (
            updated_factor_ids.values()
            if isinstance(updated_factor_ids, Mapping)
            else updated_factor_ids
        )
        explicit_updated = {
            str(factor_id).strip()
            for factor_id in raw_updated
            if str(factor_id).strip()
        }
    inferred_updated = changed_by_watermark if previous_manifest_exists else set()
    if updated_factor_ids is None and not previous_manifest_exists:
        # 首次建立清单时没有历史基线；兼容旧调用，已存在水位的因子视为
        # 初始快照的一部分。主生成器会显式传入本次实际产出因子集合。
        inferred_updated = {
            factor_id for factor_id, value in watermarks.items() if value is not None
        }
    updated_factors = sorted(
        (inferred_updated | explicit_updated).intersection(ids)
        - {factor_id for factor_id, value in watermarks.items() if value is None}
    )
    watermark_incomplete = {
        factor_id
        for factor_id, value in watermarks.items()
        if value is None or value < target_text
    }
    recent_coverage_issues, recent_coverage_start = _recent_factor_coverage_issues(
        base,
        ids,
        target,
        coverage_days=recent_coverage_days,
        min_previous_day_ratio=min_previous_day_coverage_ratio,
    )
    coverage_incomplete = {
        str(item.get("factor_id", "")).strip()
        for item in recent_coverage_issues
        if str(item.get("factor_id", "")).strip()
    }
    # 完整性同时要求水位到达目标日，且最近 45 天没有整日缺失、
    # 代码覆盖突降、重复键或空主键；与本次是否更新完全解耦。
    incomplete_factors = sorted(watermark_incomplete | coverage_incomplete)
    complete = bool(ids) and not incomplete_factors
    status = "complete" if complete else "incomplete"
    manifest = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "status": status,
        "asof_date": target.strftime("%Y-%m-%d"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "factor_count": len(ids),
        "updated_factor_count": len(updated_factors),
        "retired_factor_count": len(retired),
        "retired_factors": sorted(retired),
        "updated_factors": updated_factors,
        "incomplete_factors": incomplete_factors,
        "recent_coverage": {
            "start_date": recent_coverage_start,
            "end_date": target_text,
            "days": max(1, int(recent_coverage_days)),
            "min_previous_day_ratio": float(min_previous_day_coverage_ratio),
        },
        "recent_coverage_issues": recent_coverage_issues,
        "factors": watermarks,
        "caches": {source_name: _cache_entry(states, source_name, target_text) for source_name in state_files},
        "snapshot_policy": {"max_snapshots": MAX_SNAPSHOTS, "delete_only_after_complete": True},
    }
    _atomic_json(manifest_path, manifest)
    if not complete or not rotate_snapshots:
        return manifest_path

    states.mkdir(parents=True, exist_ok=True)
    stamp = target.strftime("%Y%m%d")
    for source_name in state_files:
        source = states / source_name
        cache_entry = manifest["caches"][source_name]
        if not source.is_file() or not cache_entry.get("snapshot_eligible", False):
            continue
        snapshot = states / f"{source.stem}_{stamp}{source.suffix}"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{snapshot.name}.", suffix=".tmp", dir=states)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copy2(source, tmp)
            os.replace(tmp, snapshot)
        finally:
            tmp.unlink(missing_ok=True)

    for source_name in state_files:
        pattern = f"{Path(source_name).stem}_????????{Path(source_name).suffix}"
        snapshots = sorted(states.glob(pattern), key=_snapshot_sort_key, reverse=True)
        for old in snapshots[MAX_SNAPSHOTS:]:
            old.unlink(missing_ok=True)
    return manifest_path
