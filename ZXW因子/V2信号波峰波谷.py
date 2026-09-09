from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd


BUNDLE_ID = "v2_peak_valley_signal"
FACTOR_NAME = "V2信号波峰波谷"
FACTOR_ID = "v2_signal_peak_valley"
FACTOR_NAME_MAP = {FACTOR_NAME: FACTOR_ID}

# 每次日更覆盖最近 60 个交易日；计算时再读取约一年的历史作为状态上下文。
RECOMPUTE_BARS = 60
CONTEXT_CALENDAR_DAYS = 365
FRONTEND_WINDOW_CALENDAR_DAYS = 180


def _calculate_raw_series(close: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(close, errors="coerce")
    values = numeric.to_numpy(dtype=float)
    valid_positions = np.flatnonzero(np.isfinite(values))
    result = np.full(len(values), np.nan, dtype=float)
    if not valid_positions.size:
        return pd.Series(result, index=numeric.index)
    result[valid_positions] = 0.0
    if valid_positions.size < 2:
        return pd.Series(result, index=numeric.index)

    closes = values[valid_positions]
    previous = closes[:-1]
    changes = np.zeros(len(previous), dtype=float)
    nonzero_previous = previous != 0.0
    changes[nonzero_previous] = (
        closes[1:][nonzero_previous] / previous[nonzero_previous] - 1.0
    )
    changes = changes[np.isfinite(changes)]
    mean = float(np.mean(changes)) if changes.size else 0.0
    variance = float(np.mean((changes - mean) ** 2)) if changes.size else 0.0
    threshold = min(0.15, max(0.06, np.sqrt(variance) * np.sqrt(10.0) * 1.5))

    boundaries = [0]
    direction = 0
    extreme_index = 0
    anchor = closes[0]

    for index in range(1, len(closes)):
        current = closes[index]
        if not np.isfinite(current) or current == 0:
            continue
        if direction == 0:
            change = current / anchor - 1.0 if anchor else 0.0
            if change >= threshold:
                direction = 1
                extreme_index = index
            elif change <= -threshold:
                direction = -1
                extreme_index = index
            continue
        if direction > 0:
            if current >= closes[extreme_index]:
                extreme_index = index
            elif current / closes[extreme_index] - 1.0 <= -threshold:
                if extreme_index > boundaries[-1]:
                    boundaries.append(extreme_index)
                direction = -1
                extreme_index = index
        elif current <= closes[extreme_index]:
            extreme_index = index
        elif current / closes[extreme_index] - 1.0 >= threshold:
            if extreme_index > boundaries[-1]:
                boundaries.append(extreme_index)
            direction = 1
            extreme_index = index

    if boundaries[-1] != len(closes) - 1:
        boundaries.append(len(closes) - 1)

    for left, right in zip(boundaries[:-1], boundaries[1:]):
        stage_return = closes[right] / closes[left] - 1.0 if closes[left] else np.nan
        if stage_return >= 0.02:
            result[valid_positions[right]] = 1.0
        elif stage_return <= -0.02:
            result[valid_positions[right]] = -1.0
    return pd.Series(result, index=numeric.index)


def _calculate_series(close: pd.Series) -> pd.Series:
    """复刻舆情面原有自适应 ZigZag，1=波峰，-1=波谷，0=无信号。"""
    result = _calculate_raw_series(close)
    if not isinstance(close.index, pd.DatetimeIndex) or close.empty:
        return result

    end_date = pd.Timestamp(close.index.max()).floor("D")
    frontend_start = end_date - pd.Timedelta(days=FRONTEND_WINDOW_CALENDAR_DAYS)
    frontend_close = close.loc[pd.DatetimeIndex(close.index) >= frontend_start]
    frontend_result = _calculate_raw_series(frontend_close)
    valid_tail_dates = frontend_result.dropna().index[-RECOMPUTE_BARS:]
    if len(valid_tail_dates):
        result.loc[valid_tail_dates] = frontend_result.loc[valid_tail_dates]
    return result


def build_v2_peak_valley_signal_bundle(C: pd.DataFrame) -> dict[str, Any]:
    close = C.apply(pd.to_numeric, errors="coerce")
    signal = pd.DataFrame(
        {code: _calculate_series(close[code]) for code in close.columns},
        index=close.index,
    )
    return {
        "factor_dfs": {FACTOR_ID: signal},
        "factor_name_map": dict(FACTOR_NAME_MAP),
    }


def plan_v2_peak_valley_signal_refresh(
    available_dates: pd.DatetimeIndex | Iterable[object],
    *,
    existing_last_date: object | None,
    start_date: object,
    end_date: object,
    recompute_bars: int = RECOMPUTE_BARS,
) -> dict[str, object]:
    """为含未来确认的普通因子规划尾部覆盖区间。"""
    dates = pd.DatetimeIndex(pd.to_datetime(list(available_dates), errors="coerce"))
    dates = dates[~dates.isna()].floor("D").unique().sort_values()
    start_dt = pd.Timestamp(start_date).floor("D")
    end_dt = pd.Timestamp(end_date).floor("D")
    last_dt = None
    if existing_last_date is not None and not pd.isna(existing_last_date):
        last_dt = pd.Timestamp(existing_last_date).floor("D")
    if last_dt is not None and last_dt >= end_dt:
        return {"needs_refresh": False, "write_start": None}
    if last_dt is None:
        return {"needs_refresh": True, "write_start": start_dt}

    eligible = dates[dates <= end_dt]
    if not len(eligible):
        write_start = start_dt
    else:
        position = max(0, len(eligible) - max(1, int(recompute_bars)))
        write_start = max(start_dt, pd.Timestamp(eligible[position]).floor("D"))
    return {"needs_refresh": True, "write_start": write_start}


def get_factor_catalog() -> dict[str, Any]:
    return {"bundle_id": BUNDLE_ID, "factor_name_map": dict(FACTOR_NAME_MAP)}


def get_factor_lookback_config() -> dict[str, Any]:
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": CONTEXT_CALENDAR_DAYS,
        "factor_lookback_days": {FACTOR_ID: CONTEXT_CALENDAR_DAYS},
    }


__all__ = [
    "BUNDLE_ID",
    "FACTOR_ID",
    "FACTOR_NAME",
    "FACTOR_NAME_MAP",
    "FRONTEND_WINDOW_CALENDAR_DAYS",
    "RECOMPUTE_BARS",
    "build_v2_peak_valley_signal_bundle",
    "get_factor_catalog",
    "get_factor_lookback_config",
    "plan_v2_peak_valley_signal_refresh",
]
