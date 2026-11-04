from __future__ import annotations

import json
import os
import threading
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from market_data_service import MarketDataError, MarketDataNotFoundError, MarketDataValidationError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = PROJECT_ROOT / "outputs"
DEFAULT_DATA_PATH = OUTPUT_ROOT / "market_earnings_yield_current" / "market_pe_daily.parquet"
META_FILENAME = "口径与核验.json"
START_DATE = pd.Timestamp("2012-01-01")
MAX_POINTS = 5000
MAX_STALE_DAYS = 10
DATA_COLUMNS = (
    "time",
    "daily_count",
    "valid_count",
    "loss_count",
    "earnings_yield_including_losses",
    "profit_cap_coverage",
    "daily_stock_coverage",
)

_CACHE_LOCK = threading.Lock()
_CACHE_SIGNATURE: tuple[str, int, int] | None = None
_CACHE_FRAME: pd.DataFrame | None = None
_CACHE_META: dict[str, Any] = {}


def _resolve_data_path() -> Path:
    configured = os.environ.get("MARKET_EP_DAILY_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        return path / "market_pe_daily.parquet" if path.is_dir() else path

    if DEFAULT_DATA_PATH.is_file():
        return DEFAULT_DATA_PATH

    candidates = list(OUTPUT_ROOT.glob("market_earnings_yield_*/market_pe_daily.parquet"))
    if candidates:
        return max(candidates, key=lambda path: path.stat().st_mtime_ns)
    return DEFAULT_DATA_PATH


def _load_data(*, refresh: bool = False) -> tuple[pd.DataFrame, dict[str, Any]]:
    global _CACHE_SIGNATURE, _CACHE_FRAME, _CACHE_META

    path = _resolve_data_path()
    if not path.is_file():
        raise MarketDataNotFoundError(f"全市场 E/P 数据文件不存在: {path}")
    try:
        stat = path.stat()
    except OSError as exc:
        raise MarketDataNotFoundError(f"无法访问全市场 E/P 数据文件: {path}") from exc
    signature = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)

    with _CACHE_LOCK:
        if not refresh and signature == _CACHE_SIGNATURE and _CACHE_FRAME is not None:
            return _CACHE_FRAME.copy(), dict(_CACHE_META)
        try:
            frame = pd.read_parquet(path, columns=list(DATA_COLUMNS))
        except Exception as exc:  # noqa: BLE001
            raise MarketDataError(f"无法读取全市场 E/P 数据文件: {path}") from exc

        if frame.empty:
            raise MarketDataError("全市场 E/P 数据文件没有记录")
        frame["time"] = pd.to_datetime(frame["time"], errors="coerce").dt.normalize()
        if frame["time"].isna().any() or frame["time"].duplicated().any():
            raise MarketDataError("全市场 E/P 数据存在无效日期或重复交易日")
        frame = frame.sort_values("time").reset_index(drop=True)
        frame = frame.loc[frame["time"] >= START_DATE].reset_index(drop=True)
        if frame.empty:
            raise MarketDataError("全市场 E/P 数据没有 2012 年以来的交易日")

        meta_path = path.with_name(META_FILENAME)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            meta = {}
        _CACHE_SIGNATURE = signature
        _CACHE_FRAME = frame
        _CACHE_META = meta if isinstance(meta, dict) else {}
        return frame.copy(), dict(_CACHE_META)


def _number_or_none(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = float(value)
    return number if np.isfinite(number) else None


def _parse_points(value: Any) -> int:
    if value is None or value == "":
        return MAX_POINTS
    try:
        points = int(value)
    except (TypeError, ValueError) as exc:
        raise MarketDataValidationError("points 必须是整数") from exc
    if points < 1 or points > MAX_POINTS:
        raise MarketDataValidationError(f"points 必须在 1 到 {MAX_POINTS} 之间")
    return points


def query_market_ep(
    points: Any = None,
    *,
    refresh: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """读取本地市场 E/P 汇总；状态灯反映数据可用性和更新时效。"""
    limit = _parse_points(points)
    frame, source_meta = _load_data(refresh=refresh)
    latest = frame.iloc[-1]
    latest_day = latest["time"].date()
    age_days = ((today or date.today()) - latest_day).days
    latest_ep = _number_or_none(latest["earnings_yield_including_losses"])

    status = {"ok": True, "code": "ok", "message": "数据正常"}
    if latest_day > (today or date.today()):
        status = {"ok": False, "code": "future_date", "message": "数据日期晚于当前日期"}
    elif age_days > MAX_STALE_DAYS:
        status = {"ok": False, "code": "stale", "message": f"数据已延迟 {age_days} 天"}
    elif latest_ep is None:
        status = {"ok": False, "code": "missing_latest", "message": "最新交易日缺少有效 E/P"}

    selected = frame.tail(limit)
    points_payload = []
    epoch = pd.Timestamp("1970-01-01")
    for row in selected.itertuples(index=False):
        day = row.time
        time_seconds = int((day - epoch).days * 86400)
        points_payload.append(
            {
                "time": time_seconds,
                "date": day.date().isoformat(),
                "ep_including_losses": _number_or_none(row.earnings_yield_including_losses),
                "profit_cap_coverage": _number_or_none(row.profit_cap_coverage),
                "daily_stock_coverage": _number_or_none(row.daily_stock_coverage),
                "daily_count": _number_or_none(row.daily_count),
                "valid_count": _number_or_none(row.valid_count),
                "loss_count": _number_or_none(row.loss_count),
            }
        )

    return {
        "status": {
            **status,
            "latest_date": latest_day.isoformat(),
            "age_days": age_days,
            "generated_at": source_meta.get("generated_at"),
        },
        "meta": {
            "start_date": selected.iloc[0]["time"].date().isoformat(),
            "end_date": latest_day.isoformat(),
            "total_points": len(frame),
            "returned_points": len(points_payload),
            "max_stale_days": MAX_STALE_DAYS,
            "formula": "沪深 A 股样本归母净利润 TTM 合计 ÷ 有效总市值合计；含亏损股",
            "scope": "本地沪深 A 股估值样本；不含北交所，历史退市股覆盖未保证",
            "note": "有效利润市值覆盖率仅衡量本地数据内部覆盖；2012 年前数据未展示。",
        },
        "points": points_payload,
    }


def clear_market_ep_cache() -> None:
    global _CACHE_SIGNATURE, _CACHE_FRAME, _CACHE_META
    with _CACHE_LOCK:
        _CACHE_SIGNATURE = None
        _CACHE_FRAME = None
        _CACHE_META = {}
