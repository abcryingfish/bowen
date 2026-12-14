"""通达信口径底部预警：强底、超强底、五日内六级。

对应通达信公式（节选）：
- E := MAC总 > 0
- K := K线底 > 0
- A := 集中总 > 0
- B := 筹码峰 > 0（筹码峰赋值 > 0，即 1/2/3）
- I := 均线类 > 0
- R := KDJ 超卖 R（r_condition）
- 强底 := BARSCOUNT>=250 且 (E+A+B+I)>=3 且 K 且 R
- 超强底 := BARSCOUNT>=250 且 E 且 K 且 A 且 B 且 I 且 R
- 五日内六级 := FINDHIGH(超强底, 0, 5, 1) >= 1  （实现为超强底 5 日滚动 max>=1）
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

try:
    from MACD因子 import build_d_class_factor_bundle as _build_d_class_factor_bundle
    from KDJ因子 import build_kdj_factor_bundle as _build_kdj_factor_bundle
    from 抄底因子 import build_bottom_fishing_factor_bundle as _build_bottom_fishing_factor_bundle
    from 均线因子 import build_ma_class_zxw_bundle as _build_ma_class_zxw_bundle
    from 筹码结构因子 import build_chip_structure_factor_bundle as _build_chip_structure_factor_bundle
except Exception as _import_err:  # pragma: no cover
    _build_d_class_factor_bundle = None  # type: ignore[assignment]
    _build_kdj_factor_bundle = None
    _build_bottom_fishing_factor_bundle = None
    _build_ma_class_zxw_bundle = None
    _build_chip_structure_factor_bundle = None
    _IMPORT_ERR = _import_err
else:
    _IMPORT_ERR = None

MIN_BARSCOUNT = 250
FIVE_DAY_WINDOW = 5

BUNDLE_ID = "tdx_bottom_alert"


def _align(df: pd.DataFrame, index: pd.Index, columns: pd.Index) -> pd.DataFrame:
    return df.reindex(index=index, columns=columns)


def _to_signal(df: pd.DataFrame) -> pd.DataFrame:
    return df.astype(float)


def build_tdx_bottom_alert_bundle(
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    V: pd.DataFrame | None = None,
    valid_bar: pd.DataFrame | None = None,
    precomputed_factors: dict[str, pd.DataFrame] | None = None,
    *,
    state_initial: dict[str, dict[str, dict]] | None = None,
    state_final: dict[str, dict[str, dict]] | None = None,
) -> dict[str, Any]:
    """合成通达信强底 / 超强底 / 五日内六级。"""
    if _IMPORT_ERR is not None:
        raise ImportError("通达信强底信号依赖 MACD/KDJ/抄底/均线/筹码结构因子模块") from _IMPORT_ERR
    if V is None:
        raise ValueError("通达信强底信号需要成交量矩阵 V（集中总、筹码峰）")

    index, columns = C.index, C.columns
    O = _align(O.astype(float), index, columns)
    H = _align(H.astype(float), index, columns)
    L = _align(L.astype(float), index, columns)
    C = _align(C.astype(float), index, columns)
    V = _align(V.astype(float), index, columns)
    pre = precomputed_factors or {}

    d_bundle = None if "mac_total" in pre else _build_d_class_factor_bundle(O=O, H=H, L=L, C=C)
    bottom_bundle = None if "kline_bottom" in pre else _build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C)
    kdj_bundle = None if "r_condition" in pre else _build_kdj_factor_bundle(O=O, H=H, L=L, C=C)
    ma_part = None if "ma_class_zxw" in pre else _build_ma_class_zxw_bundle(C=C)
    has_chip = "concentration_total_score" in pre and "chip_peak_score" in pre
    chip_bundle = None if has_chip else _build_chip_structure_factor_bundle(
        H=H,
        L=L,
        C=C,
        V=V,
        window_days=100,
        grid_size=600,
        history_decay=0.95,
    )

    mac_total = _align(pre["mac_total"] if "mac_total" in pre else d_bundle["factor_dfs"]["mac_total"], index, columns).astype(float)
    kline_bottom = _align(pre["kline_bottom"] if "kline_bottom" in pre else bottom_bundle["factor_dfs"]["kline_bottom"], index, columns).astype(float)
    r_condition = _align(pre["r_condition"] if "r_condition" in pre else kdj_bundle["factor_dfs"]["r_condition"], index, columns).astype(float)
    ma_class = _align(pre["ma_class_zxw"] if "ma_class_zxw" in pre else ma_part["factor_dfs"]["ma_class_zxw"], index, columns).astype(float)
    concentration_total = _align(
        pre["concentration_total_score"] if has_chip else chip_bundle["factor_dfs"]["concentration_total_score"], index, columns
    ).astype(float)
    chip_peak_score = _align(
        pre["chip_peak_score"] if has_chip else chip_bundle["factor_dfs"]["chip_peak_score"], index, columns
    ).astype(float)

    signal_e = mac_total > 0.0
    signal_k = kline_bottom > 0.0
    signal_a = concentration_total > 0.0
    signal_b = chip_peak_score > 0.0
    signal_i = ma_class > 0.0
    signal_r = r_condition > 0.0

    bar_count = C.notna().cumsum().astype(float)
    state_initial = state_initial or {}
    for code in columns:
        counts = {int(values[code]["bar_count"]) for values in state_initial.values() if code in values}
        if len(counts) > 1 or any(value < 0 for value in counts):
            raise ValueError(f"强底独立缓存K线计数不一致: {code}")
        if counts:
            bar_count[code] += next(iter(counts))
    enough_bars = bar_count >= float(MIN_BARSCOUNT)

    count_eabi = (
        signal_e.astype(np.int8)
        + signal_a.astype(np.int8)
        + signal_b.astype(np.int8)
        + signal_i.astype(np.int8)
    )
    strong_bottom = (count_eabi >= 3) & signal_k & signal_r & enough_bars
    super_strong_bottom = (
        signal_e & signal_k & signal_a & signal_b & signal_i & signal_r & enough_bars
    )
    super_strong_bottom_no_concentration = (
        signal_e & signal_k & signal_b & signal_i & signal_r & enough_bars
    )
    five_day_level6 = (
        super_strong_bottom.astype(float)
        .rolling(window=FIVE_DAY_WINDOW, min_periods=1)
        .max()
        >= 1.0
    )
    five_day_level6_no_concentration = (
        super_strong_bottom_no_concentration.astype(float)
        .rolling(window=FIVE_DAY_WINDOW, min_periods=1)
        .max()
        >= 1.0
    )

    factor_dfs: dict[str, pd.DataFrame] = {
        "tdx_signal_e": _to_signal(signal_e),
        "tdx_signal_k": _to_signal(signal_k),
        "tdx_signal_a": _to_signal(signal_a),
        "tdx_signal_b": _to_signal(signal_b),
        "tdx_signal_i": _to_signal(signal_i),
        "tdx_signal_r": _to_signal(signal_r),
        "tdx_bar_count": _to_signal(bar_count),
        "tdx_strong_bottom": _to_signal(strong_bottom),
        "tdx_super_strong_bottom": _to_signal(super_strong_bottom),
        "tdx_five_day_level6": _to_signal(five_day_level6),
        "tdx_five_day_level6_no_concentration": _to_signal(five_day_level6_no_concentration),
    }
    factor_name_map: dict[str, str] = {
        "MAC总信号": "tdx_signal_e",
        "K线底信号": "tdx_signal_k",
        "集中总信号": "tdx_signal_a",
        "筹码峰信号": "tdx_signal_b",
        "均线类信号": "tdx_signal_i",
        "KDJ超卖R信号": "tdx_signal_r",
        "K线计数": "tdx_bar_count",
        "强底": "tdx_strong_bottom",
        "超强底": "tdx_super_strong_bottom",
        "五日内六级": "tdx_five_day_level6",
        "五日内六级（去掉集中总）": "tdx_five_day_level6_no_concentration",
    }
    values = [mac_total, kline_bottom, concentration_total, chip_peak_score, ma_class, r_condition]
    tri = [(value > 0).astype(float).where(value.notna()) for value in values]
    def tri_and(parts):
        yes = parts[0].eq(1)
        no = parts[0].eq(0)
        for part in parts[1:]:
            yes &= part.eq(1)
            no |= part.eq(0)
        return yes.astype(float).where(yes | no)
    def last_five(part, factor_id):
        if part.empty:
            return part.astype(float).copy()
        prior = pd.DataFrame(np.nan, index=range(FIVE_DAY_WINDOW - 1), columns=columns)
        prior_present = pd.DataFrame(False, index=prior.index, columns=columns)
        for code, payload in state_initial.get(factor_id, {}).items():
            if code not in columns:
                continue
            values = payload.get("prior", [])
            if len(values) > FIVE_DAY_WINDOW - 1 or any(value not in (None, 0., 1.) for value in values):
                raise ValueError(f"强底独立缓存窗口损坏: {factor_id}/{code}")
            if values:
                prior.loc[range(len(prior)-len(values), len(prior)), code] = [np.nan if v is None else v for v in values]
                prior_present.loc[range(len(prior)-len(values), len(prior)), code] = True
        combined = pd.concat([prior, part.reset_index(drop=True)], ignore_index=True)
        # 不存在的前导行不视为未知；真实存在但未知的历史值继续传播。
        present = pd.concat([prior_present, pd.DataFrame(True, index=range(len(part)), columns=columns)], ignore_index=True)
        recent_hit = combined.rolling(FIVE_DAY_WINDOW, min_periods=1).max().eq(1)
        unknown = (combined.isna() & present).rolling(FIVE_DAY_WINDOW, min_periods=1).max().eq(1)
        result = recent_hit.astype(float).where(recent_hit | ~unknown).iloc[-len(part):].copy()
        result.index = part.index
        if state_final is not None:
            state_final[factor_id] = {code: {"bar_count": int(bar_count[code].iloc[-1]),
                "prior": [None if pd.isna(v) else float(v)
                          for v in combined.loc[present[code], code].iloc[-(FIVE_DAY_WINDOW-1):]]}
                for code in columns}
        return result
    e, k, a, b, i, r = tri
    for name, part in zip(("e", "k", "a", "b", "i", "r"), tri):
        factor_dfs["tdx_signal_" + name] = part
    required = [e, a, b, i]
    lower = sum(part.eq(1).astype(int) for part in required)
    upper = lower + sum(part.isna().astype(int) for part in required)
    threshold = lower.ge(3).astype(float).where(lower.ge(3) | upper.lt(3))
    factor_dfs["tdx_strong_bottom"] = tri_and([threshold, k, r]).where(enough_bars)
    # 未达到250根时当日不具备观察资格，但不可能产生强底命中。
    # 延续窗口里的历史命中状态必须为0，不能把前四日的资格缺失传给首个合格日。
    super_value = tri_and(tri).where(enough_bars, 0.0)
    no_concentration = tri_and([e, k, b, i, r]).where(enough_bars, 0.0)
    factor_dfs["tdx_super_strong_bottom"] = super_value.where(enough_bars)
    factor_dfs["tdx_five_day_level6"] = last_five(super_value, "tdx_five_day_level6").where(enough_bars)
    factor_dfs["tdx_five_day_level6_no_concentration"] = last_five(no_concentration, "tdx_five_day_level6_no_concentration").where(enough_bars)
    if state_final is not None and len(C):
        for factor_id in ("tdx_bar_count", "tdx_strong_bottom", "tdx_super_strong_bottom"):
            state_final[factor_id] = {code: {"bar_count": int(bar_count[code].iloc[-1])} for code in columns}
    return {"factor_dfs": factor_dfs, "factor_name_map": factor_name_map}


def _build_tdx_bottom_alert_bundle_with_valid_bar(
    *,
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    V: pd.DataFrame,
    valid_bar: pd.DataFrame,
    needs_compact: pd.Series,
) -> dict[str, Any]:
    """Compute gap-affected columns on compact real-bar series.

    The existing factor files are written against continuous per-stock K-line
    sequences. For columns that contain missing bars after the first real bar,
    compacting to valid rows preserves that per-stock sequence without rewriting
    every low-level TDX helper in phase one.
    """
    index, columns = C.index, C.columns
    parts: list[tuple[pd.Index, dict[str, Any]]] = []

    fast_cols = pd.Index([col for col in columns if not bool(needs_compact.get(col, False))])
    if len(fast_cols) > 0:
        parts.append(
            (
                fast_cols,
                build_tdx_bottom_alert_bundle(
                    O=O.loc[:, fast_cols],
                    H=H.loc[:, fast_cols],
                    L=L.loc[:, fast_cols],
                    C=C.loc[:, fast_cols],
                    V=V.loc[:, fast_cols],
                    valid_bar=None,
                ),
            )
        )

    compact_cols = pd.Index([col for col in columns if bool(needs_compact.get(col, False))])
    for col in compact_cols:
        col_valid = valid_bar[col].fillna(False).astype(bool)
        real_index = valid_bar.index[col_valid.to_numpy()]
        if len(real_index) == 0:
            continue
        one_col = pd.Index([col])
        parts.append(
            (
                one_col,
                build_tdx_bottom_alert_bundle(
                    O=O.loc[real_index, one_col],
                    H=H.loc[real_index, one_col],
                    L=L.loc[real_index, one_col],
                    C=C.loc[real_index, one_col],
                    V=V.loc[real_index, one_col],
                    valid_bar=None,
                ),
            )
        )

    if not parts:
        return build_tdx_bottom_alert_bundle(O=O, H=H, L=L, C=C, V=V, valid_bar=None)

    factor_name_map = parts[0][1]["factor_name_map"]
    factor_dfs: dict[str, pd.DataFrame] = {}
    for _, bundle in parts:
        for factor_name in bundle["factor_dfs"].keys():
            if factor_name not in factor_dfs:
                factor_dfs[factor_name] = pd.DataFrame(np.nan, index=index, columns=columns)

    for _, bundle in parts:
        for factor_name, frame in bundle["factor_dfs"].items():
            aligned = frame.reindex(index=index)
            factor_dfs[factor_name].loc[:, aligned.columns] = aligned

    factor_dfs = {name: _to_signal(frame) for name, frame in factor_dfs.items()}
    return {"factor_dfs": factor_dfs, "factor_name_map": factor_name_map}


def get_factor_catalog() -> dict[str, Any]:
    return {
        "bundle_id": BUNDLE_ID,
        "factor_name_map": {
            "强底": "tdx_strong_bottom",
            "超强底": "tdx_super_strong_bottom",
            "五日内六级": "tdx_five_day_level6",
            "五日内六级（去掉集中总）": "tdx_five_day_level6_no_concentration",
            "MAC总信号": "tdx_signal_e",
            "K线底信号": "tdx_signal_k",
            "集中总信号": "tdx_signal_a",
            "筹码峰信号": "tdx_signal_b",
            "均线类信号": "tdx_signal_i",
            "KDJ超卖R信号": "tdx_signal_r",
            "K线计数": "tdx_bar_count",
        },
    }


def get_factor_lookback_config() -> dict[str, Any]:
    """回看取子模块与 250 根 K 线要求的上界。"""
    lookbacks = [MIN_BARSCOUNT + FIVE_DAY_WINDOW - 1]
    for module_name in (
        "MACD因子",
        "抄底因子",
        "KDJ因子",
        "均线因子",
        "筹码结构因子",
    ):
        try:
            mod = __import__(module_name, fromlist=["get_factor_lookback_config"])
        except Exception:
            continue
        fn = getattr(mod, "get_factor_lookback_config", None)
        if callable(fn):
            cfg = fn()
            lookbacks.append(int(cfg.get("bundle_lookback_days", 0) or 0))
    bundle_lb = max(lookbacks) if lookbacks else MIN_BARSCOUNT
    factor_days = {k: bundle_lb for k in get_factor_catalog()["factor_name_map"].values()}
    factor_days["tdx_bar_count"] = MIN_BARSCOUNT
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": bundle_lb,
        "factor_lookback_days": factor_days,
    }


if __name__ == "__main__":
    idx = pd.date_range("2020-01-01", periods=400, freq="B")
    cols = ["000001.SZ"]
    rng = np.random.default_rng(0)
    C = pd.DataFrame(100 + np.cumsum(rng.normal(0, 0.5, len(idx))), index=idx, columns=cols)
    O = C * 0.999
    H = C * 1.01
    L = C * 0.99
    V = pd.DataFrame(1e6, index=idx, columns=cols)
    out = build_tdx_bottom_alert_bundle(O=O, H=H, L=L, C=C, V=V)
    print(out["factor_name_map"])
    print(out["factor_dfs"]["tdx_super_strong_bottom"].tail(3))
