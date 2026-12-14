"""只读比较正式日频库和固定切换前备份；不切换生产根目录。"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re

import duckdb
import pyarrow.parquet as pq


CURRENT_ROOT = Path(r"D:\database\signal_daily")
BACKUP_ROOT = Path(r"D:\database\factor_full_rebuild_20261116\backup_at_cutover_20261117_005239\signal_daily")
ABS_TOLERANCE = 1e-7
REL_TOLERANCE = 1e-6


def _factor_path(root: Path, factor: str) -> Path:
    # The client selects an ID, never a filesystem path or data root.
    if not factor or len(factor) > 160 or any(x in factor for x in ("/", "\\", "..", ":", "\x00")):
        raise ValueError("因子标识无效")
    path = root / f"factor={factor}"
    if path.resolve().parent != root.resolve():
        raise ValueError("因子目录超出允许范围")
    return path


def _latest_factor_date(folder: Path) -> str | None:
    years = sorted((p for p in folder.glob("year=*") if re.fullmatch(r"year=\d{4}", p.name)), reverse=True)
    for year in years:
        for month in sorted(year.glob("month=*"), reverse=True):
            if not re.fullmatch(r"month=\d{2}", month.name):
                continue
            path = month / "merged.parquet"
            if not path.is_file():
                continue
            meta = pq.read_metadata(path)
            index = meta.schema.names.index("time")
            maxima = [meta.row_group(i).column(index).statistics for i in range(meta.num_row_groups)]
            dates = [s.max for s in maxima if s is not None and s.has_min_max]
            if dates:
                return max(dates).date().isoformat()
    return None


def _read(root: Path, factor: str, code: str, start: date, end: date):
    folder = _factor_path(root, factor)
    if not root.is_dir():
        raise FileNotFoundError("新版正式库不可用" if root == CURRENT_ROOT else "旧版备份库不可用")
    latest = _latest_factor_date(folder)
    paths = []
    cursor = start.replace(day=1)
    while cursor <= end:
        p = folder / f"year={cursor.year}" / f"month={cursor.month:02d}" / "merged.parquet"
        if p.is_file():
            paths.append(str(p))
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    if not paths:
        return {}, latest
    before = [(p, Path(p).stat().st_size, Path(p).stat().st_mtime_ns) for p in paths]
    with duckdb.connect(config={"threads": 1, "memory_limit": "128MB"}) as conn:
        rows = conn.execute(
            "SELECT time, value FROM read_parquet(?, hive_partitioning=false) "
            "WHERE htsc_code=? AND time>=? AND time<? ORDER BY time",
            [paths, code, start, end + timedelta(days=1)],
        ).fetchall()
    result = {}
    for stamp, value in rows:
        key = stamp.date().isoformat()
        if key in result:
            raise RuntimeError(f"{factor} 在 {key} 存在重复日记录，无法可靠比较")
        if value is None:
            result[key] = {"value": None, "state": "missing"}
        elif not math.isfinite(float(value)):
            result[key] = {"value": None, "state": "invalid"}
        else:
            result[key] = {"value": float(value), "state": "valid"}
    if any(Path(p).stat().st_size != size or Path(p).stat().st_mtime_ns != modified for p, size, modified in before):
        raise RuntimeError("数据正在更新，请稍后重试，避免比较两个不同的写入时点")
    return result, latest


def _classify(old: dict, new: dict, day: str, old_latest: str | None) -> tuple[str, float | None]:
    if old["state"] == new["state"] == "valid":
        delta = new["value"] - old["value"]
        if not math.isfinite(delta):
            # Both inputs can be finite while their subtraction overflows.
            return "changed", None
        if delta == 0:
            return "same", delta
        tolerance = ABS_TOLERANCE + REL_TOLERANCE * max(abs(old["value"]), abs(new["value"]))
        return ("within_tolerance" if abs(delta) <= tolerance else "changed"), delta
    if old["state"] == "absent" and new["state"] != "absent":
        return ("new_date" if old_latest is not None and day > old_latest else "new_only"), None
    if new["state"] == "absent":
        return "old_only", None
    if old["state"] == new["state"] == "missing":
        return "both_missing", None
    return "missing_changed", None


def list_comparison_factors() -> dict:
    if not CURRENT_ROOT.is_dir() or not BACKUP_ROOT.is_dir():
        raise FileNotFoundError("新旧因子库未同时就绪")
    current = {p.name[7:] for p in CURRENT_ROOT.glob("factor=*") if p.is_dir()}
    old = {p.name[7:] for p in BACKUP_ROOT.glob("factor=*") if p.is_dir()}
    return {"factors": sorted(current), "common_factors": sorted(current & old), "read_only": True,
            "description": "只比较两份已落盘日频数据；不切换主图、实时计算或回测用库"}


def query_factor_comparison(*, code, factor, start, end) -> dict:
    code = str(code or "").strip().upper()
    factor = str(factor or "").strip()
    if not re.fullmatch(r"[A-Z0-9]{1,16}\.[A-Z]{2,8}", code):
        raise ValueError("请输入完整股票代码，例如 300702.SZ")
    _factor_path(CURRENT_ROOT, factor)
    if not (_factor_path(CURRENT_ROOT, factor).is_dir() or _factor_path(BACKUP_ROOT, factor).is_dir()):
        raise ValueError("该字段不在两份日频因子库中")
    try:
        lower, upper = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    except (ValueError, TypeError):
        raise ValueError("起止日期须为 YYYY-MM-DD") from None
    if lower > upper or lower < date(2010, 1, 1) or (upper - lower).days > 7305:
        raise ValueError("日期范围须从2010年起，起始不晚于结束，跨度不超过20年")
    old, old_latest = _read(BACKUP_ROOT, factor, code, lower, upper)
    new, new_latest = _read(CURRENT_ROOT, factor, code, lower, upper)
    result = []
    counts = Counter()
    absent = {"value": None, "state": "absent"}
    for day in sorted(old.keys() | new.keys()):
        left, right = old.get(day, absent), new.get(day, absent)
        status, delta = _classify(left, right, day, old_latest)
        row = {"date": day, "old_value": left["value"], "new_value": right["value"],
               "old_state": left["state"], "new_state": right["state"], "status": status, "delta": delta}
        result.append(row)
        counts[status] += 1
        if left["state"] == right["state"] == "valid":
            counts["comparable"] += 1
            counts["zero_to_nonzero"] += int(left["value"] == 0 and right["value"] != 0)
            counts["nonzero_to_zero"] += int(left["value"] != 0 and right["value"] == 0)
    version = None
    release = CURRENT_ROOT / "_state" / "factor_formula_release.json"
    if release.is_file():
        version = json.loads(release.read_text(encoding="utf-8-sig")).get("formula_version")
    return {"rows": result, "summary": {key: counts[key] for key in
                ("same", "changed", "within_tolerance", "comparable", "both_missing", "missing_changed",
                 "old_only", "new_only", "new_date", "zero_to_nonzero", "nonzero_to_zero")},
            "meta": {"code": code, "factor": factor, "from": lower.isoformat(), "to": upper.isoformat(),
                     "old_latest_date": old_latest, "new_latest_date": new_latest, "new_version": version,
                     "old_label": "切换前旧库", "new_label": "当前新版正式库", "read_only": True,
                     "abs_tolerance": ABS_TOLERANCE, "rel_tolerance": REL_TOLERANCE,
                     "old_root": str(BACKUP_ROOT), "new_root": str(CURRENT_ROOT)}}
