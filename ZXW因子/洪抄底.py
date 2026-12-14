from __future__ import annotations

import numpy as np
import pandas as pd

from MACD因子 import BARSLAST, HHV, LLV, REF

EN_FACTOR_PREFIX = "hong_"
CN_FACTOR_PREFIX = "洪"


def _prefix_factor_name(name: str) -> str:
    normalized = str(name).strip()
    if not normalized:
        return normalized
    if normalized.isascii():
        return normalized if normalized.startswith(EN_FACTOR_PREFIX) else f"{EN_FACTOR_PREFIX}{normalized}"
    return normalized if normalized.startswith(CN_FACTOR_PREFIX) else f"{CN_FACTOR_PREFIX}{normalized}"


def _history_ready_mask(length: int, index: pd.Index, columns: pd.Index) -> pd.DataFrame:
    row_ids = np.arange(len(index), dtype=np.int64).reshape(-1, 1)
    values = row_ids >= (int(length) - 1)
    return pd.DataFrame(np.repeat(values, len(columns), axis=1), index=index, columns=columns)


def _get_last_signal_low_and_rise(
    signal: pd.DataFrame,
    signal_low: pd.DataFrame,
    H: pd.DataFrame,
    index: pd.Index,
    columns: pd.Index,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    bars_last = BARSLAST(signal, index, columns).astype(np.int64)
    seen_signal = signal.astype(bool).cummax()
    last_signal_low = REF(signal_low, bars_last, index, columns).where(seen_signal)
    highest_since_signal = HHV(H, bars_last + 1, index, columns).where(seen_signal)
    rise = ((highest_since_signal - last_signal_low) / last_signal_low).where(last_signal_low > 0)
    return seen_signal, last_signal_low, rise


def _build_confirmed_first_lows(low_values: np.ndarray, flank: int = 5) -> list[list[int]]:
    rows, cols = low_values.shape
    candidates: list[list[int]] = [[] for _ in range(cols)]
    for c in range(cols):
        for idx in range(flank, rows - flank):
            cur = low_values[idx, c]
            if np.isnan(cur) or cur <= 0:
                continue
            window = low_values[idx - flank : idx + flank + 1, c]
            if np.isnan(window).all():
                continue
            if cur != np.nanmin(window):
                continue
            if candidates[c] and idx - candidates[c][-1] <= flank:
                prev_idx = candidates[c][-1]
                prev_low = low_values[prev_idx, c]
                if cur <= prev_low:
                    candidates[c][-1] = idx
                continue
            candidates[c].append(idx)
    return candidates


def _build_double_bottom_signal(
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    index: pd.Index,
    columns: pd.Index,
    *,
    lookback: int,
    min_separation: int,
    max_separation: int,
    price_tolerance: float,
    rebound_threshold: float,
    first_low_break_threshold: float = 0.03,
) -> pd.DataFrame:
    high_values = H.astype(float).to_numpy()
    low_values = L.astype(float).to_numpy()
    close_values = C.astype(float).to_numpy()
    rows, cols = low_values.shape

    first_low_candidates = _build_confirmed_first_lows(low_values, flank=5)
    active = np.zeros(low_values.shape, dtype=bool)

    for c in range(cols):
        column_candidates = first_low_candidates[c]
        if not column_candidates:
            continue

        for second_idx in range(rows):
            second_low = low_values[second_idx, c]
            if np.isnan(second_low) or second_low <= 0:
                continue
            if close_values[second_idx, c] == second_low:
                continue

            min_first_idx = max(0, second_idx - min(lookback, max_separation))
            matched = False

            for first_idx in reversed(column_candidates):
                if first_idx < min_first_idx:
                    break

                separation = second_idx - first_idx
                if separation < min_separation:
                    continue
                if separation > max_separation:
                    break

                first_confirm_idx = first_idx + 5
                if first_confirm_idx >= second_idx:
                    continue

                first_low = low_values[first_idx, c]
                if np.isnan(first_low) or first_low <= 0:
                    continue

                interior_lows = low_values[first_idx + 1 : second_idx, c]
                if interior_lows.size and np.nanmin(interior_lows) < first_low * (1.0 - first_low_break_threshold):
                    continue

                lower_low = min(first_low, second_low)
                price_gap = abs(second_low - first_low) / lower_low
                if price_gap > price_tolerance:
                    continue

                middle_highs = high_values[first_idx + 1 : second_idx, c]
                if middle_highs.size == 0 or np.isnan(middle_highs).all():
                    continue
                rebound = (np.nanmax(middle_highs) - lower_low) / lower_low
                if rebound < rebound_threshold:
                    continue

                active[second_idx, c] = True
                matched = True
                break

            if matched:
                continue

    return pd.DataFrame(active, index=index, columns=columns)


def build_bottom_fishing_factor_bundle(
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    *, initial_states=None, final_states=None,
) -> dict[str, dict[str, pd.DataFrame]]:
    if initial_states is not None or final_states is not None:
        return _continue_hong_bottom(O,H,L,C,initial_states or {},
            final_states if final_states is not None else {})
    index, columns = C.index, C.columns

    llv_3 = LLV(L, 3, index, columns)
    llv_7 = LLV(L, 7, index, columns)
    llv_20 = LLV(L, 20, index, columns)
    llv_200 = LLV(L, 200, index, columns)
    llv_400 = LLV(L, 400, index, columns)
    llv_1000 = LLV(L, 1000, index, columns)
    prev_llv_3 = REF(llv_3, 1, index, columns)
    prev_llv_7 = REF(llv_7, 1, index, columns)
    prev_llv_20 = REF(llv_20, 1, index, columns)
    prev_llv_200 = REF(llv_200, 1, index, columns)
    prev_llv_400 = REF(llv_400, 1, index, columns)
    prev_llv_1000 = REF(llv_1000, 1, index, columns)

    # 宽表可包含新股上市前的空行，预热只能累计本股真实行情。
    # 停牌内部缺口仍由既有 valid_bar 调用层压缩；这里不改变滚动窗口。
    history_count = L.notna().cumsum()
    ultra_mini_bottom = (L <= prev_llv_3) & history_count.ge(4)
    mini_bottom = (L <= prev_llv_7) & history_count.ge(8)
    small_bottom = (L <= prev_llv_20) & history_count.ge(21)
    major_bottom = (L <= prev_llv_200) & history_count.ge(201)
    near_historical_bottom = (L <= prev_llv_400) & history_count.ge(401)
    historical_bottom = (L <= prev_llv_1000) & history_count.ge(1001)
    ultra_mini_signal_low = L.where(ultra_mini_bottom)
    mini_signal_low = L.where(mini_bottom)
    small_signal_low = L.where(small_bottom)
    major_signal_low = L.where(major_bottom)
    near_historical_signal_low = L.where(near_historical_bottom)
    historical_signal_low = L.where(historical_bottom)

    ultra_mini_seen, _, ultra_mini_rise = _get_last_signal_low_and_rise(
        ultra_mini_bottom, ultra_mini_signal_low, H, index, columns
    )
    mini_seen, _, mini_rise = _get_last_signal_low_and_rise(mini_bottom, mini_signal_low, H, index, columns)
    small_seen, _, small_rise = _get_last_signal_low_and_rise(small_bottom, small_signal_low, H, index, columns)
    major_seen, _, major_rise = _get_last_signal_low_and_rise(major_bottom, major_signal_low, H, index, columns)
    near_historical_seen, _, near_historical_rise = _get_last_signal_low_and_rise(
        near_historical_bottom, near_historical_signal_low, H, index, columns
    )
    historical_seen, _, historical_rise = _get_last_signal_low_and_rise(
        historical_bottom, historical_signal_low, H, index, columns
    )

    ultra_mini_active = ultra_mini_seen & (ultra_mini_rise < 0.05)
    mini_active = mini_seen & (mini_rise < 0.20)
    small_active = small_seen & (small_rise < 0.20)
    historical_active = historical_seen & (historical_rise < 0.20)
    near_historical_active = near_historical_seen & (near_historical_rise < 0.20)
    major_active = major_seen & (major_rise < 0.20)

    base_score = pd.DataFrame(0.0, index=index, columns=columns)
    base_rise = pd.DataFrame(np.nan, index=index, columns=columns)

    historical_mask = historical_active.to_numpy()
    near_historical_mask = (~historical_mask) & near_historical_active.to_numpy()
    major_mask = (~historical_mask) & (~near_historical_mask) & major_active.to_numpy()
    small_mask = (~historical_mask) & (~near_historical_mask) & (~major_mask) & small_active.to_numpy()
    mini_mask = (~historical_mask) & (~near_historical_mask) & (~major_mask) & (~small_mask) & mini_active.to_numpy()
    ultra_mini_mask = (
        (~historical_mask)
        & (~near_historical_mask)
        & (~major_mask)
        & (~small_mask)
        & (~mini_mask)
        & ultra_mini_active.to_numpy()
    )

    base_score_values = base_score.to_numpy()
    base_rise_values = base_rise.to_numpy()

    base_score_values[historical_mask] = 3.0
    base_score_values[near_historical_mask] = 2.0
    base_score_values[major_mask] = 1.0
    base_score_values[small_mask] = 1.0
    base_score_values[mini_mask] = 0.5
    base_score_values[ultra_mini_mask] = 0.25

    ultra_mini_rise_values = ultra_mini_rise.to_numpy()
    mini_rise_values = mini_rise.to_numpy()
    small_rise_values = small_rise.to_numpy()
    historical_rise_values = historical_rise.to_numpy()
    near_historical_rise_values = near_historical_rise.to_numpy()
    major_rise_values = major_rise.to_numpy()

    base_rise_values[mini_mask] = mini_rise_values[mini_mask]
    base_rise_values[ultra_mini_mask] = ultra_mini_rise_values[ultra_mini_mask]
    base_rise_values[small_mask] = small_rise_values[small_mask]
    base_rise_values[historical_mask] = historical_rise_values[historical_mask]
    base_rise_values[near_historical_mask] = near_historical_rise_values[near_historical_mask]
    base_rise_values[major_mask] = major_rise_values[major_mask]

    bottom_fishing_score = base_score
    bottom_fishing_score = bottom_fishing_score.where(base_score > 0, 0.0)

    raw_factor_dfs: dict[str, pd.DataFrame] = {
        "ultra_mini_bottom": ultra_mini_bottom,
        "mini_bottom": mini_bottom,
        "small_bottom": small_bottom,
        "major_bottom": major_bottom,
        "near_historical_bottom": near_historical_bottom,
        "historical_bottom": historical_bottom,
        "bottom_fishing_score": bottom_fishing_score,
    }

    raw_factor_name_map: dict[str, str] = {
        "超迷你底": "ultra_mini_bottom",
        "迷你底": "mini_bottom",
        "小底": "small_bottom",
        "大底": "major_bottom",
        "近历史大底": "near_historical_bottom",
        "历史大底": "historical_bottom",
        "抄底总分": "bottom_fishing_score",
    }

    factor_dfs = {_prefix_factor_name(name): df for name, df in raw_factor_dfs.items()}
    factor_name_map = {
        _prefix_factor_name(display_name): _prefix_factor_name(internal_name)
        for display_name, internal_name in raw_factor_name_map.items()
    }

    return {
        "factor_dfs": factor_dfs,
        "factor_name_map": factor_name_map,
    }


def _continue_hong_bottom(O,H,L,C,initial_states,final_states):
    """最近1000根真实低点与六类最近触发后的最高价，各自顺序续算。"""
    import copy
    windows={"historical_bottom":1000,"near_historical_bottom":400,
        "major_bottom":200,"small_bottom":20,"mini_bottom":7,"ultra_mini_bottom":3}
    labels={"historical_bottom":"历史大底","near_historical_bottom":"近历史大底",
        "major_bottom":"大底","small_bottom":"小底","mini_bottom":"迷你底","ultra_mini_bottom":"超迷你底"}
    scores={"historical_bottom":3.0,"near_historical_bottom":2.0,"major_bottom":1.0,
        "small_bottom":1.0,"mini_bottom":0.5,"ultra_mini_bottom":0.25}
    output={"hong_"+name:pd.DataFrame(np.nan,index=C.index,columns=C.columns)
            for name in [*windows,"bottom_fishing_score"]}
    missing=[code for code in C.columns if code not in initial_states]
    if missing:
        full=build_bottom_fishing_factor_bundle(O[missing],H[missing],L[missing],C[missing])
        for name,frame in full["factor_dfs"].items():output[name].loc[:,missing]=frame
        for code in missing:
            if not len(C):continue
            recent={}
            for name in windows:
                positions=np.flatnonzero(full["factor_dfs"]["hong_"+name][code].to_numpy(bool))
                if len(positions):
                    last=int(positions[-1]); high=H[code].iloc[last:].max()
                    recent[name]=dict(low=float(L[code].iloc[last]),high=float(high) if np.isfinite(high) else None)
            final_states[code]=dict(last_date=str(pd.Timestamp(C.index[-1]).date()),
                count=int(L[code].notna().sum()),
                lows=[float(x) if np.isfinite(x) else None for x in L[code].iloc[-1000:]],
                recent=recent)
    for code in C.columns:
        if code not in initial_states:continue
        state=copy.deepcopy(initial_states[code]);lows=list(state["lows"]);recent=state["recent"]
        count=int(state["count"])
        for date in C.index:
            low,high=float(L.at[date,code]),float(H.at[date,code]);count+=int(np.isfinite(low))
            for name,window in windows.items():
                history=np.asarray([np.nan if x is None else x for x in lows[-window:]],float)
                triggered=bool(count>=window+1 and np.isfinite(low)
                    and np.isfinite(history).any() and low<=np.nanmin(history))
                output["hong_"+name].at[date,code]=float(triggered)
                if triggered:
                    recent[name]=dict(low=low,high=high if np.isfinite(high) else None)
                elif name in recent and np.isfinite(high):
                    old=recent[name]["high"]
                    recent[name]["high"]=max(old,high) if old is not None else high
            score=0.0
            for name in windows:
                event=recent.get(name)
                if event and event["low"]>0 and event["high"] is not None:
                    rise=(event["high"]-event["low"])/event["low"]
                    if rise < (0.05 if name=="ultra_mini_bottom" else 0.20):
                        score=scores[name];break
            output["hong_bottom_fishing_score"].at[date,code]=score
            lows.append(low if np.isfinite(low) else None);lows=lows[-1000:]
        if len(C):
            final_states[code]=dict(last_date=str(pd.Timestamp(C.index[-1]).date()),
                count=count,lows=lows,recent=recent)
    return dict(factor_dfs=output,factor_name_map={
        **{"洪"+label:"hong_"+name for name,label in labels.items()},"洪抄底总分":"hong_bottom_fishing_score"})


BUNDLE_ID = "hong_bottom_fishing"
_DEFAULT_LOOKBACK_DAYS = 1100

FACTOR_LOOKBACK_DAYS: dict[str, int] = {
    "hong_ultra_mini_bottom": 15,
    "hong_mini_bottom": 30,
    "hong_small_bottom": 60,
    "hong_major_bottom": 260,
    "hong_near_historical_bottom": 500,
    "hong_historical_bottom": 1100,
    "hong_bottom_fishing_score": 1100,
}


def get_factor_lookback_config() -> dict[str, object]:
    # 200/400/1000 是有效 K 线根数，不能当作自然日预算。
    # 总分还持有最近一次底部状态，无固定有限窗口。复用主生成器已有
    # 全历史规划，避免长停牌后仍不足窗并将缺失历史误记为零。
    full_history = {"hong_major_bottom", "hong_near_historical_bottom",
                    "hong_historical_bottom", "hong_bottom_fishing_score"}
    windows = {key: (50000 if key in full_history else value)
               for key, value in FACTOR_LOOKBACK_DAYS.items()}
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": 50000,
        "factor_lookback_days": windows,
        "full_history_factor_keys": sorted(full_history),
    }
