from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from MACD因子 import (
    _operator_checkpoint, _encode_operator_array, _decode_operator_array,
    BARSLAST,
    COUNT,
    CROSS,
    EMA,
    IF,
    MA,
    NOT,
    _to_frame,
    build_upper_stroke_reverse_k_bundle,
)


def _continue_top_patterns(C, mac):
    """保存上一弧顶、其后谷值和延续计数；确认窗口仍为原11根。"""
    context=_operator_checkpoint.get();slot=len(context["operators"])
    captures={};arrays=[np.zeros(C.shape,dtype=bool) for _ in range(4)]
    for j,code in enumerate(C.columns):
        n=context["counts"][code];close=C[code].iloc[:n].to_numpy(float);momentum=mac[code].iloc[:n].to_numpy(float)
        prior=context["initial"].get(code);offset=int(prior.get("count_before_read",0)) if prior else 0
        if prior:
            seed=prior["operators"][slot]
            if seed.get("name")!="sell_top_patterns":raise ValueError("MAC卖出弧顶状态归属不符")
            anchor=context["dates"][code].get_indexer([pd.Timestamp(prior["anchor_date"])])[0]
            peak=seed["peak"];valley=np.nan if seed["valley"] is None else seed["valley"]
            held_until=seed["held_until"]
            old=_decode_operator_array(seed["output"]).reshape(-1,4)
            for i in range(anchor+1):
                old_pos=offset+i-seed["output_start"]
                if 0<=old_pos<len(old):
                    for k in range(4):arrays[k][i,j]=old[old_pos,k]!=0
        else:
            anchor=-1;peak=None;valley=np.nan;held_until=-1
        raw_peaks=[]
        for center in range(5,n-5):
            window=close[center-5:center+6]
            if not np.isnan(window).any() and close[center]==np.max(window) and np.sum(window==close[center])==1:
                raw_peaks.append(center)
                if center+5>anchor:arrays[0][center+5,j]=True
        for row in range(anchor+1,n):
            t2=row-2
            eligible=[center for center in raw_peaks if center<t2 and (peak is None or offset+center>peak[0])]
            if eligible:
                center=eligible[-1]
                peak=[offset+center,float(close[center]),float(momentum[center]) if np.isfinite(momentum[center]) else None]
                between=close[center+1:t2]
                valley=np.nanmin(between) if len(between) and np.isfinite(between).any() else np.nan
            elif peak is not None and t2-1>=0 and np.isfinite(close[t2-1]):
                valley=close[t2-1] if np.isnan(valley) else min(valley,close[t2-1])
            if peak is not None and t2>=0 and offset+t2-peak[0]>6:
                if np.isfinite(close[t2:row+1]).all() and close[t2]>close[t2+1] and close[t2]>close[t2+2]:
                    good=np.isfinite(valley) and peak[1]!=0 and (peak[1]-valley)/peak[1]>=.06 and close[t2]>peak[1]
                    arrays[1][row,j]=good
                    if good and peak[2] is not None and np.isfinite(momentum[t2]) and momentum[t2]<peak[2]:
                        arrays[2][row,j]=True;held_until=offset+row+2
            arrays[3][row,j]=offset+row<=held_until
            if row==context["anchors"][code]:
                first=max(0,row-32)
                captures[code]=dict(name="sell_top_patterns",peak=list(peak) if peak is not None else None,
                    valley=float(valley) if np.isfinite(valley) else None,held_until=held_until,
                    output_start=offset+first,output=_encode_operator_array(np.column_stack([a[first:row+1,j] for a in arrays]).ravel()))
        if code not in captures and prior:
            captures[code]=seed
    context["operators"].append(captures)
    return arrays


def build_macd_sell_factors(C: pd.DataFrame) -> dict[str, pd.DataFrame]:
    index, columns = C.index, C.columns
    dif = (EMA(C, 12, index, columns) - EMA(C, 26, index, columns)) * 100
    dea = EMA(dif, 9, index, columns)
    mac = (dif - dea) * 2
    return {"dif": dif, "dea": dea, "mac": mac}


def build_top_divergence_factors(
    H: pd.DataFrame,
    C: pd.DataFrame,
    dif: pd.DataFrame,
    dea: pd.DataFrame,
    mac: pd.DataFrame,
    s_reverse_k: pd.DataFrame,
) -> dict[str, pd.DataFrame]:
    index, columns = C.index, C.columns

    green_bar = (mac < 0) & (mac < MA(mac, 60, index, columns))
    death_cross = CROSS(dea, dif, index, columns)
    n_rows = len(index)

    p_mark_arc_top_arr = np.zeros((n_rows, len(columns)), dtype=bool)
    p_new_high_start_arr = np.zeros((n_rows, len(columns)), dtype=bool)
    p_initial_top_divergence_arr = np.zeros((n_rows, len(columns)), dtype=bool)
    top_divergence_held_arr = np.zeros((n_rows, len(columns)), dtype=bool)

    close_values = C.to_numpy(dtype=float)
    mac_values = mac.to_numpy(dtype=float)

    if _operator_checkpoint.get() is not None:
        (p_mark_arc_top_arr,p_new_high_start_arr,p_initial_top_divergence_arr,top_divergence_held_arr) = _continue_top_patterns(C,mac)
    else:
        for col_idx in range(len(columns)):
            close_col = close_values[:, col_idx]
            mac_col = mac_values[:, col_idx]

            raw_peaks: list[int] = []
            for center in range(5, n_rows - 5):
                window = close_col[center - 5 : center + 6]
                if np.isnan(window).any():
                    continue
                center_value = close_col[center]
                if center_value == np.max(window) and np.sum(window == center_value) == 1:
                    raw_peaks.append(center)
                    p_mark_arc_top_arr[center + 5, col_idx] = True

            latest_peak_idx = -1
            for t2 in range(0, n_rows - 2):
                while (latest_peak_idx + 1) < len(raw_peaks) and raw_peaks[latest_peak_idx + 1] < t2:
                    latest_peak_idx += 1
                if latest_peak_idx < 0:
                    continue
                if not np.isfinite(close_col[t2]) or not np.isfinite(close_col[t2 + 1]) or not np.isfinite(close_col[t2 + 2]):
                    continue
                if not (close_col[t2] > close_col[t2 + 1] and close_col[t2] > close_col[t2 + 2]):
                    continue

                t1 = raw_peaks[latest_peak_idx]
                if t2 - t1 <= 6:
                    continue
                signal_idx = t2 + 2
                if signal_idx >= n_rows:
                    continue

                valley_segment = close_col[t1 + 1 : t2]
                if valley_segment.size == 0 or np.isnan(valley_segment).all():
                    continue
                valley_value = np.nanmin(valley_segment)
                if np.isnan(valley_value) or close_col[t1] == 0:
                    continue

                drawdown_ok = (close_col[t1] - valley_value) / close_col[t1] >= 0.06
                price_new_high = close_col[t2] > close_col[t1]
                p_new_high_start_arr[signal_idx, col_idx] = drawdown_ok and price_new_high

                if not np.isfinite(mac_col[t1]) or not np.isfinite(mac_col[t2]):
                    continue
                mac_not_new_high = mac_col[t2] < mac_col[t1]
                if drawdown_ok and price_new_high and mac_not_new_high:
                    p_initial_top_divergence_arr[signal_idx, col_idx] = True
                    hold_end = min(signal_idx + 3, n_rows)
                    top_divergence_held_arr[signal_idx:hold_end, col_idx] = True

    p_mark_arc_top = pd.DataFrame(p_mark_arc_top_arr, index=index, columns=columns)
    p_new_high_start = pd.DataFrame(p_new_high_start_arr, index=index, columns=columns)
    p_initial_top_divergence = pd.DataFrame(p_initial_top_divergence_arr, index=index, columns=columns)
    bars_last_initial_top_divergence = BARSLAST(p_initial_top_divergence, index, columns)
    top_divergence = pd.DataFrame(top_divergence_held_arr, index=index, columns=columns)
    p_continued_top_divergence = top_divergence & (~p_initial_top_divergence)
    top_divergence_and_green_bar = top_divergence & green_bar
    top_divergence_and_death_cross = top_divergence & death_cross
    death_cross_and_green_bar = death_cross & green_bar

    a_plus = top_divergence_and_green_bar | top_divergence_and_death_cross
    a_only = green_bar & (COUNT(death_cross, 7, index, columns) >= 1) & NOT(a_plus, index, columns)

    mac_sell_total = IF(
        a_plus,
        4,
        IF(
            a_only,
            3,
            IF(death_cross | green_bar, 2, IF(top_divergence, 1, 0, index, columns), index, columns),
            index,
            columns,
        ),
        index,
        columns,
    )

    return {
        "green_bar": green_bar,
        "death_cross": death_cross,
        "p_mark_arc_top": p_mark_arc_top,
        "p_new_high_start": p_new_high_start,
        "p_initial_top_divergence": p_initial_top_divergence,
        "bars_last_initial_top_divergence": bars_last_initial_top_divergence,
        "p_continued_top_divergence": p_continued_top_divergence,
        "top_divergence": top_divergence,
        "top_divergence_and_green_bar": top_divergence_and_green_bar,
        "top_divergence_and_death_cross": top_divergence_and_death_cross,
        "death_cross_and_green_bar": death_cross_and_green_bar,
        "mac_sell_total": mac_sell_total,
    }


def build_macd_sell_factor_bundle(
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    s_reverse_k: pd.DataFrame | None = None,
) -> dict[str, Any]:
    index, columns = C.index, C.columns
    O = _to_frame(O, index=index, columns=columns).astype(float)
    H = _to_frame(H, index=index, columns=columns).astype(float)
    L = _to_frame(L, index=index, columns=columns).astype(float)
    C = _to_frame(C, index=index, columns=columns).astype(float)

    if _operator_checkpoint.get() is not None:
        # s_reverse_k未被卖出公式使用；增量作用域不重复执行该无输出依赖。
        s_reverse_k = pd.DataFrame(0.0,index=index,columns=columns)
    else:
        stroke_bundle = build_upper_stroke_reverse_k_bundle(O, H, L, C, index, columns)
        computed_s_reverse_k = stroke_bundle["lower_stroke_reverse_k"].astype(float)
        if s_reverse_k is None:
            s_reverse_k = computed_s_reverse_k
        else:
            s_reverse_k = _to_frame(s_reverse_k, index=index, columns=columns).astype(float)

    macd_factors = build_macd_sell_factors(C)
    dif = macd_factors["dif"]
    dea = macd_factors["dea"]
    mac = macd_factors["mac"]

    top = build_top_divergence_factors(
        H=H,
        C=C,
        dif=dif,
        dea=dea,
        mac=mac,
        s_reverse_k=s_reverse_k,
    )

    factor_dfs: dict[str, pd.DataFrame] = {
        "green_bar": top["green_bar"],
        "death_cross": top["death_cross"],
        "p_mark_arc_top": top["p_mark_arc_top"],
        "p_new_high_start": top["p_new_high_start"],
        "p_initial_top_divergence": top["p_initial_top_divergence"],
        "p_continued_top_divergence": top["p_continued_top_divergence"],
        "top_divergence": top["top_divergence"],
        "top_divergence_and_green_bar": top["top_divergence_and_green_bar"],
        "top_divergence_and_death_cross": top["top_divergence_and_death_cross"],
        "death_cross_and_green_bar": top["death_cross_and_green_bar"],
        "mac_sell_total": top["mac_sell_total"],
    }

    factor_name_map: dict[str, str] = {
        "绿柱": "green_bar",
        "死叉": "death_cross",
        "P标弧顶": "p_mark_arc_top",
        "P弧新高初": "p_new_high_start",
        "P新高初背离": "p_initial_top_divergence",
        "P新高延续背离": "p_continued_top_divergence",
        "顶背离": "top_divergence",
        "顶背离&绿柱": "top_divergence_and_green_bar",
        "顶背离&死叉": "top_divergence_and_death_cross",
        "死叉&绿柱": "death_cross_and_green_bar",
        "MAC卖出总": "mac_sell_total",
    }

    return {
        "factor_dfs": factor_dfs,
        "factor_name_map": factor_name_map,
    }


BUNDLE_ID = "macd_sell"
_DEFAULT_LOOKBACK_DAYS = 260

FACTOR_LOOKBACK_DAYS: dict[str, int] = {
    "green_bar": 180,
    "death_cross": 180,
    "p_mark_arc_top": 180,
    "p_new_high_start": 220,
    "p_initial_top_divergence": 240,
    "p_continued_top_divergence": 240,
    "top_divergence": 240,
    "top_divergence_and_green_bar": 240,
    "top_divergence_and_death_cross": 240,
    "death_cross_and_green_bar": 240,
    "mac_sell_total": 260,
}


def get_factor_lookback_config() -> dict[str, Any]:
    # EMA 和前次弧顶引用不能在 180~260 个自然日处重新初始化。
    # P标弧顶本身只有固定 11 根窗口，其余链路从固定历史起点计算。
    windows = {key: (value if key == "p_mark_arc_top" else 50000)
               for key, value in FACTOR_LOOKBACK_DAYS.items()}
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": 50000,
        "factor_lookback_days": windows,
        "full_history_factor_keys": sorted(key for key in windows if key != "p_mark_arc_top"),
    }
