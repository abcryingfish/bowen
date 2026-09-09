"""因子水位清单的最近覆盖完整性测试。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd


_MODULE_PATH = Path(__file__).with_name("因子热缓存管理.py")
_SPEC = importlib.util.spec_from_file_location("factor_cache_manager", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)


def _write_factor(
    base: Path,
    factor_id: str,
    rows: list[tuple[str, str, float]],
) -> None:
    frame = pd.DataFrame(rows, columns=["time", "htsc_code", "value"])
    frame["time"] = pd.to_datetime(frame["time"])
    for (year, month), month_frame in frame.groupby(
        [frame["time"].dt.year, frame["time"].dt.month]
    ):
        month_dir = base / f"factor={factor_id}" / f"year={year}" / f"month={month:02d}"
        month_dir.mkdir(parents=True, exist_ok=True)
        month_frame.to_parquet(month_dir / "merged.parquet", index=False)


def test_manifest_marks_sharp_target_day_coverage_drop_incomplete(tmp_path: Path) -> None:
    base = tmp_path / "signal_daily"
    rows = [
        ("2026-08-28", f"{index:06d}.SZ", 1.0)
        for index in range(10)
    ] + [
        ("2026-08-31", f"{index:06d}.SZ", 1.0)
        for index in range(2)
    ]
    _write_factor(base, "factor_a", rows)

    path = _MODULE.update_factor_cache_manifest(
        factor_base_dir=base,
        target_date="2026-08-31",
        factor_ids={"factor_a"},
        state_dir=base / "_state",
        rotate_snapshots=False,
    )
    payload = __import__("json").loads(path.read_text(encoding="utf-8"))

    assert payload["status"] == "incomplete"
    assert payload["incomplete_factors"] == ["factor_a"]
    assert payload["recent_coverage_issues"] == [
        {
            "factor_id": "factor_a",
            "trade_date": "2026-08-31",
            "issue": "code_coverage_drop",
            "previous_trade_date": "2026-08-28",
            "previous_code_count": 10,
            "code_count": 2,
            "coverage_ratio": 0.2,
        }
    ]


def test_manifest_stays_complete_for_stable_recent_coverage(tmp_path: Path) -> None:
    base = tmp_path / "signal_daily"
    rows = [
        (trade_date, f"{index:06d}.SZ", 1.0)
        for trade_date in ("2026-08-28", "2026-08-31")
        for index in range(10)
    ]
    _write_factor(base, "factor_a", rows)

    path = _MODULE.update_factor_cache_manifest(
        factor_base_dir=base,
        target_date="2026-08-31",
        factor_ids={"factor_a"},
        state_dir=base / "_state",
        rotate_snapshots=False,
    )
    payload = __import__("json").loads(path.read_text(encoding="utf-8"))

    assert payload["status"] == "complete"
    assert payload["incomplete_factors"] == []
    assert payload["recent_coverage_issues"] == []


def test_manifest_marks_recent_missing_trade_date_incomplete(tmp_path: Path) -> None:
    base = tmp_path / "signal_daily"
    complete_rows = [
        (trade_date, f"{index:06d}.SZ", 1.0)
        for trade_date in ("2026-08-28", "2026-08-29", "2026-08-31")
        for index in range(10)
    ]
    missing_rows = [
        (trade_date, f"{index:06d}.SZ", 1.0)
        for trade_date in ("2026-08-28", "2026-08-31")
        for index in range(10)
    ]
    _write_factor(base, "factor_a", complete_rows)
    _write_factor(base, "factor_b", missing_rows)

    path = _MODULE.update_factor_cache_manifest(
        factor_base_dir=base,
        target_date="2026-08-31",
        factor_ids={"factor_a", "factor_b"},
        state_dir=base / "_state",
        rotate_snapshots=False,
    )
    payload = __import__("json").loads(path.read_text(encoding="utf-8"))

    assert payload["status"] == "incomplete"
    assert "factor_b" in payload["incomplete_factors"]
    assert any(
        issue["factor_id"] == "factor_b"
        and issue["trade_date"] == "2026-08-29"
        and issue["issue"] == "missing_trade_date"
        for issue in payload["recent_coverage_issues"]
    )
