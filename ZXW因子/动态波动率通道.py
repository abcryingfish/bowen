from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _to_frame(x: Any, index: pd.Index, columns: pd.Index, dtype: Any = None) -> pd.DataFrame:
    if isinstance(x, pd.DataFrame):
        result = x.reindex(index=index, columns=columns)
        return result.astype(dtype) if dtype is not None else result
    if np.isscalar(x):
        return pd.DataFrame(x, index=index, columns=columns, dtype=dtype)
    result = pd.DataFrame(x, index=index, columns=columns)
    return result.astype(dtype) if dtype is not None else result


def HHV(X: Any, N: int, index: pd.Index, columns: pd.Index) -> pd.DataFrame:
    frame = _to_frame(X, index=index, columns=columns).astype(float)
    window = max(int(N), 1)
    return frame.rolling(window=window, min_periods=1).max()


def REF(X: Any, N: int, index: pd.Index, columns: pd.Index) -> pd.DataFrame:
    frame = _to_frame(X, index=index, columns=columns).astype(float)
    step = max(int(N), 0)
    return frame.shift(step)


def _wilder_atr(H: pd.DataFrame, L: pd.DataFrame, C: pd.DataFrame, n: int,
                *, initial_states=None, final_states=None) -> pd.DataFrame:
    prev_close = C.shift(1)
    tr = pd.DataFrame(
        np.maximum.reduce(
            [
                (H - L).to_numpy(dtype=float, copy=False),
                (H - prev_close).abs().to_numpy(dtype=float, copy=False),
                (L - prev_close).abs().to_numpy(dtype=float, copy=False),
            ]
        ),
        index=C.index,
        columns=C.columns,
    )
    period = max(int(n), 1)
    if initial_states is None and final_states is None:
        return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=1).mean()
    result = pd.DataFrame(np.nan,index=C.index,columns=C.columns)
    for code in C.columns:
        previous = (initial_states or {}).get(code)
        raw = tr[code]
        if previous:
            if str(pd.Timestamp(C.index[0]).date()) != previous["read_start"]:
                raise ValueError(f"ATR种子日期与查询起点不一致: {code}")
            weighted, gap = previous["atr"], int(previous["gap"])
            prefix = ([weighted]+[np.nan]*gap) if weighted is not None else []
            replay = pd.Series(np.r_[prefix,raw.iloc[1:].to_numpy()])
            continued = replay.ewm(alpha=1.0/period,adjust=False,min_periods=1).mean().to_numpy()
            result.iloc[0,result.columns.get_loc(code)] = np.nan if weighted is None else weighted
            result.loc[C.index[1:],code] = continued[len(prefix):]
        else:
            result[code] = raw.ewm(alpha=1.0/period,adjust=False,min_periods=1).mean()
        if final_states is not None and len(C):
            pos = max(0,len(C)-40)
            gap = 0
            for k in range(pos,-1,-1):
                if k == 0 and previous:
                    gap += int(previous["gap"])
                    break
                if np.isfinite(raw.iloc[k]):
                    break
                gap += 1
            value = result[code].iloc[pos]
            final_states[code] = dict(read_start=str(pd.Timestamp(C.index[pos]).date()),
                last_date=str(pd.Timestamp(C.index[-1]).date()),
                atr=float(value) if np.isfinite(value) else None,gap=gap)
    return result


def build_dynamic_volatility_channel_factor_bundle(
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    high_window: int = 20,
    atr_window: int = 14,
    atr_multiplier: float = 1.5,
    *, initial_states=None, final_states=None,
) -> dict[str, dict[str, pd.DataFrame]]:
    """
    动态波动率通道:
    - 近期高点(不含当日) = REF(HHV(H, high_window), 1)
    - ATR = Wilder ATR(atr_window)
    - 通道值 = 近期高点 - atr_multiplier * ATR
    - 下破信号 = C < 通道值 (严格小于, 等于不触发)
    """
    index, columns = C.index, C.columns
    H = _to_frame(H, index=index, columns=columns).astype(float)
    L = _to_frame(L, index=index, columns=columns).astype(float)
    C = _to_frame(C, index=index, columns=columns).astype(float)

    recent_high_exclusive = REF(HHV(H, high_window, index, columns), 1, index, columns)
    atr = _wilder_atr(H=H, L=L, C=C, n=atr_window,
        initial_states=initial_states,final_states=final_states)
    dynamic_vol_channel = recent_high_exclusive - float(atr_multiplier) * atr
    dynamic_vol_break_down = (C < dynamic_vol_channel).astype(float)

    factor_dfs: dict[str, pd.DataFrame] = {
        "dynamic_vol_channel": dynamic_vol_channel,
        "dynamic_vol_break_down": dynamic_vol_break_down,
    }

    factor_name_map: dict[str, str] = {
        "动态波动率通道": "dynamic_vol_channel",
        "动态波动率下破": "dynamic_vol_break_down",
    }

    return {
        "factor_dfs": factor_dfs,
        "factor_name_map": factor_name_map,
    }


BUNDLE_ID = "dynamic_volatility_channel"
_DEFAULT_LOOKBACK_DAYS = 90

FACTOR_LOOKBACK_DAYS: dict[str, int] = {
    "dynamic_vol_channel": 60,
    "dynamic_vol_break_down": 60,
}


def get_factor_lookback_config() -> dict[str, Any]:
    # Wilder ATR 是递推量；改变窗口起点会改变通道和临界下破信号。
    windows = dict.fromkeys(FACTOR_LOOKBACK_DAYS, 50000)
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": 50000,
        "factor_lookback_days": windows,
        "full_history_factor_keys": sorted(windows),
    }
