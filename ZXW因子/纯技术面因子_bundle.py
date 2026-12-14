# -*- coding: utf-8 -*-
"""纯技术面因子的统一向量化适配层。"""
from __future__ import annotations

import json
import re
import hashlib
from pathlib import Path
from typing import Iterator, Sequence

import numpy as np
import pandas as pd
from 因子热缓存管理 import NumericCheckpointFrame as _PureCheckpointFrame
from 因子热缓存管理 import _rolling_numeric_checkpoint as _pure_rolling_step

from valid_bar_utils import compute_bundles_with_valid_bar
from 纯技术面因子.ADX import ADX
from 纯技术面因子.AMA import AMA, build_ama_factor_matrices_with_state
from 纯技术面因子.APO import APO
from 纯技术面因子.AROON import AROON
from 纯技术面因子.BOLL import BOLL
from 纯技术面因子.CCI import CCI
from 纯技术面因子.CMO import CMO
from 纯技术面因子.DEMA import DEMA
from 纯技术面因子.MACD import MACD
from 纯技术面因子.MFI import MFI
from 纯技术面因子.MOM import MOM
from 纯技术面因子.PPO import PPO
from 纯技术面因子.ROC import ROC
from 纯技术面因子.RSI import RSI
from 纯技术面因子.STOCH import STOCH
from 纯技术面因子.ULTOSC import ULTOSC
from 纯技术面因子.WILLR import WILLR
from 纯技术面因子.WMA import WMA


BUNDLE_ID = "pure_technical"
# 无有效触发、方向语义不成立、重复或名称与实现不符的信号统一在此退役；
# 它们不再出现在目录、迭代输出和后续生成计划中。
RETIRED_FACTOR_IDS = frozenset(
    {
        "MOM_triangle_convergence",
        "PPO_triangle_convergence",
        "ROC_triangle_convergence",
        "ADX_trend_confirmation",
        "ADX_trend_weakening",
        "DEMA_golden_cross",
        "DEMA_death_cross",
        "DEMA_zero_line_breakthrough",
        "DEMA_zero_line_pullback",
        "DEMA_bottom_divergence",
        "CMO_triple_bottom",
        "CMO_triple_top",
        "CMO_head_shoulders_bottom",
        "CMO_head_shoulders_top",
        "ULTOSC_expansion",
        "ULTOSC_contraction",
        "ULTOSC_bull_bear_transition",
        "ULTOSC_double_bottom",
        "ULTOSC_double_top",
        "WILLR_willr_divergence",
        "WILLR_willr_convergence",
        "WILLR_bull_bear_transition",
        "WMA_wma_divergence",
        "WMA_wma_convergence",
    }
)
# 520是自然日查询预算，并非固定交易日窗口。EMA及滚动数值状态在
# 任意截断处重新初始化会使增量值与全历史不同；统一从真实历史起点
# 读取，写入范围仍由增量计划单独控制。已验收的AMA种子可继续续算。
DEFAULT_LOOKBACK_DAYS = 50000
DEFAULT_CATALOG_CACHE_PATH = Path(
    r"D:\database\signal_daily\_meta\pure_technical_factor_catalog_cache.json"
)
INDICATOR_NAMES = (
    "ADX",
    "AMA",
    "APO",
    "AROON",
    "BOLL",
    "CCI",
    "CMO",
    "DEMA",
    "MACD",
    "MFI",
    "MOM",
    "PPO",
    "ROC",
    "RSI",
    "STOCH",
    "ULTOSC",
    "WILLR",
    "WMA",
)
_FACTOR_ID_PATTERN = re.compile(r"^[A-Z0-9]+_[a-z0-9_]+$")
_MODULE_DIR = Path(__file__).resolve().parent / "纯技术面因子"
_CATALOG_MEMORY: dict[str, object] | None = None
_CATALOG_MEMORY_SIGNATURE: dict[str, str] | None = None

# 保存递推检查点而非重新初始化 EMA。384 根用于有限形态窗口，另外
# 32 根只提供 diff/shift/ROC 的原始输入上下文；证券停牌不占根数。
PURE_STATE_VERSION = "pure-individual-v2"
PURE_STATE_WINDOW = 384
PURE_STATE_CONTEXT = 32










def pure_indicator_implementation_signature(indicator: str) -> str:
    """指标各字段拥有独立文件；只依赖所属指标和本适配层的实现。"""
    import ast
    paths = [Path(__file__), _MODULE_DIR / f"{indicator}.py"]
    payload = [ast.dump(ast.parse(path.read_text(encoding="utf-8-sig")),
                        include_attributes=False) for path in paths]
    numeric_tree = ast.parse((Path(__file__).parent / "因子热缓存管理.py").read_text(encoding="utf-8-sig"))
    numeric_names = {"NumericCheckpointFrame", "_rolling_numeric_checkpoint",
                     "_NumericCheckpointRolling", "_NumericCheckpointEWM"}
    payload.extend(ast.dump(node, include_attributes=False) for node in numeric_tree.body
                   if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in numeric_names)
    return hashlib.sha256("\n".join(payload).encode("utf-8")).hexdigest()


def _pure_input_digest(dates, values) -> str:
    digest = hashlib.sha256()
    digest.update(pd.DatetimeIndex(dates).as_unit("ns").asi8.tobytes())
    array = np.asarray(values, dtype="<f8").copy()
    array[np.isnan(array)] = np.nan
    digest.update(array.tobytes())
    return digest.hexdigest()


def compute_pure_indicator_incremental(
    indicator, *, O, H, L, C, V, valid_bar, initial_states=None,
):
    """计算单指标的有界真实 K 线尾部，并返回各字段独立持久化的状态。

    首次无种子时显式输入该证券完整历史；已有种子时只读取 read_start
    之后的原始窗口。返回值不直接写正式库，调用方整批验收后才提交。
    AMA 继续使用其已经验收的专用递推实现。
    """
    indicator = str(indicator).upper()
    if indicator == "AMA":
        raise ValueError("AMA 必须使用已有专用递推状态")
    initial = dict(initial_states or {})
    observed = valid_bar.reindex(index=C.index, columns=C.columns).fillna(False).astype(bool)
    source = dict(O=O, H=H, L=L, C=C, V=V)
    dates, raw_by_code, counts, anchors = {}, {}, {}, {}
    for code in C.columns:
        rows = C.index[observed[code].to_numpy()]
        previous = initial.get(code)
        if previous:
            if previous.get("indicator") != indicator:
                raise ValueError(f"纯技术缓存指标归属不符: {code}/{indicator}")
            rows = rows[rows >= pd.Timestamp(previous["read_start"])]
            if not len(rows) or rows[0] != pd.Timestamp(previous["read_start"]):
                raise ValueError(f"纯技术增量缺少原始窗口起点: {code}")
        if not len(rows):
            continue
        raw = np.column_stack([frame.loc[rows, code].to_numpy(float) for frame in source.values()])
        if previous:
            old_mask = rows <= pd.Timestamp(previous["last_date"])
            if _pure_input_digest(rows[old_mask], raw[old_mask]) != previous["input_digest"]:
                raise ValueError(f"纯技术已消费行情发生修订，须隔离重放: {code}/{indicator}")
        dates[code], raw_by_code[code], counts[code] = rows, raw, len(rows)
        anchors[code] = max(0, len(rows) - PURE_STATE_WINDOW - 1)
    if not counts:
        return {}, {}
    columns = pd.Index(list(counts))
    index = pd.RangeIndex(max(counts.values()))
    context = dict(initial=initial, counts=counts, dates=dates, anchors=anchors, ewm=[],rolling=[])
    matrices = {}
    bad_prices, bad_volumes, eligibility, next_states = {}, {}, {}, {}
    for field_index, field in enumerate(source):
        array = np.full((len(index), len(columns)), np.nan)
        for j, code in enumerate(columns):
            array[:counts[code], j] = raw_by_code[code][:, field_index]
        frame = _PureCheckpointFrame(array, index=index, columns=columns)
        frame._checkpoint_context = context
        matrices[field] = frame
    for j, code in enumerate(columns):
        raw = raw_by_code[code]
        h, low, close, volume = raw[:, 1], raw[:, 2], raw[:, 3], raw[:, 4]
        bad = (~np.isfinite(close) | (close <= 0) | ~np.isfinite(h) | (h <= 0)
               | ~np.isfinite(low) | (low <= 0) | (h < low))
        bad_volume = ~np.isfinite(volume) | (volume < 0)
        old = initial.get(code, {})
        before = int(old.get("count_before_read", 0))
        poison_price = np.maximum.accumulate(bad) | bool(old.get("bad_price_before_read", False))
        poison_volume = np.maximum.accumulate(bad_volume) | bool(old.get("bad_volume_before_read", False))
        ready = np.arange(1, len(raw) + 1) + before > _PURE_WARMUP_ROWS[indicator]
        ready |= dates[code] <= pd.Timestamp("2026-04-30")
        eligibility[code] = (~poison_price & ready, ~poison_volume)
        for field in ("O", "H", "L", "C"):
            matrices[field].iloc[np.flatnonzero(bad), j] = np.nan
        start_pos = max(0, anchors[code] - PURE_STATE_CONTEXT)
        next_states[code] = dict(indicator=indicator,
            last_date=str(dates[code][-1].date()), read_start=str(dates[code][start_pos].date()),
            anchor_date=str(dates[code][anchors[code]].date()),
            count_before_read=before + start_pos,
            history_count=before + len(raw),
            bad_price_before_read=bool(old.get("bad_price_before_read", False) or bad[:start_pos].any()),
            bad_volume_before_read=bool(old.get("bad_volume_before_read", False) or bad_volume[:start_pos].any()),
            input_digest=_pure_input_digest(dates[code][start_pos:], raw[start_pos:]))
    raw_outputs = _compute_indicator(indicator, **matrices,
        H_adj=matrices["H"], L_adj=matrices["L"], C_adj=matrices["C"])
    prefixed = _validate_and_prefix(indicator, raw_outputs, index=index, columns=columns)
    output = {}
    for name, frame in prefixed.items():
        restored = pd.DataFrame(np.nan, index=C.index, columns=C.columns)
        for code in columns:
            good_price, good_volume = eligibility[code]
            good = good_price & (good_volume if indicator == "MFI" or "volume" in name else True)
            values = frame[code].iloc[:counts[code]].to_numpy(float).copy()
            values[~good] = np.nan
            restored.loc[dates[code], code] = values
        output[name] = restored
    for code, state in next_states.items():
        state["ewm"] = [slot[code] for slot in context["ewm"]]
        state["rolling"] = [slot[code] for slot in context["rolling"]]
        if initial.get(code) and len(state["ewm"]) != len(initial[code]["ewm"]):
            raise ValueError(f"EWM 递推结构变化: {code}/{indicator}")
    return output, next_states

_SIGNAL_PHRASE_CN = {
    "golden_cross": "金叉",
    "death_cross": "死叉",
    "top_divergence": "顶背离",
    "bottom_divergence": "底背离",
    "zero_line_breakthrough": "上穿零轴",
    "zero_line_pullback": "下穿零轴",
    "bull_bear_transition": "多空转换",
    "overbought_signal": "超买信号",
    "oversold_signal": "超卖信号",
    "extreme_reversal_top": "极端顶部反转",
    "extreme_reversal_bottom": "极端底部反转",
    "extreme_reversal_buy": "极端反转买入",
    "extreme_reversal_sell": "极端反转卖出",
    "head_shoulders_bottom": "头肩底",
    "head_shoulders_top": "头肩顶",
    "rising_wedge": "上升楔形",
    "falling_wedge": "下降楔形",
    "triangle_convergence": "收敛三角形",
    "triangle_divergence": "扩散三角形",
    "channel_breakthrough": "通道突破",
    "channel_pullback": "通道回落",
    "breakthrough_confirmation": "突破确认",
    "pullback_confirmation": "回落确认",
    "volume_surge": "放量",
}
_SIGNAL_TOKEN_CN = {
    "above": "上方", "acceleration": "加速", "alignment": "排列", "bear": "空头",
    "band": "带", "bearish": "空头", "below": "下方", "bottom": "底部", "breakdown": "跌破",
    "breakthrough": "突破", "bull": "多头", "bullish": "多头", "buy": "买入",
    "channel": "通道", "cohesion": "聚合", "confirm": "确认", "confirmation": "确认",
    "contraction": "收缩", "convergence": "收敛", "cross": "交叉", "cycle": "周期",
    "d": "D线", "dea": "DEA", "death": "死叉", "deceleration": "减速", "deviation": "偏离", "dif": "DIF", "divergence": "背离",
    "double": "双重", "down": "向下", "downtrend": "下跌趋势", "efficiency": "效率",
    "exhaustion": "衰竭", "expansion": "扩张", "extreme": "极端", "falling": "下降",
    "flow": "资金流", "golden": "金叉", "head": "头部", "hidden": "隐藏",
    "high": "高位", "hist": "柱体", "histogram": "柱体", "in": "流入",
    "k": "K线", "kd": "KD", "line": "轴", "low": "低位", "lower": "下轨",
    "ma": "均线", "mfi": "MFI", "middle": "中轨", "momentum": "动量",
    "money": "资金", "negative": "转负", "normalized": "归一化", "oscillating": "震荡", "oscillator": "振荡器",
    "out": "流出", "overbought": "超买", "oversold": "超卖", "positive": "转正",
    "ppo": "PPO", "price": "价格", "pullback": "回落", "range": "区间", "position": "位置",
    "recovery": "恢复", "repair": "修复", "resistance": "阻力", "resonance": "共振",
    "ratio": "比率", "rate": "速率", "relative": "相对", "slope": "斜率",
    "reversal": "反转", "rising": "上升", "second": "二次", "sell": "卖出",
    "strength": "强度", "directional": "方向性", "bias": "偏向", "score": "分数",
    "shoulders": "肩", "signal": "信号", "squeeze": "挤压", "spread": "差值", "stagnation": "停滞",
    "strengthen": "增强", "strong": "强势", "support": "支撑", "surge": "放量",
    "top": "顶部", "transition": "转换", "trend": "趋势", "triangle": "三角形",
    "triple": "三重", "turn": "转向", "up": "向上", "upper": "上轨",
    "uptrend": "上涨趋势", "value": "值", "volume": "成交量", "weak": "弱势", "weakening": "减弱",
    "wedge": "楔形", "width": "宽度", "willr": "WILLR", "wma": "WMA", "zero": "零", "zone": "区域",
}


def _translate_signal_key(signal_key: str) -> str:
    key = str(signal_key).strip()
    if key in _SIGNAL_PHRASE_CN:
        return _SIGNAL_PHRASE_CN[key]
    tokens = key.split("_")
    unknown = [token for token in tokens if token not in _SIGNAL_TOKEN_CN]
    if unknown:
        raise ValueError(f"纯技术面信号缺少中文词元映射: {key} -> {unknown}")
    return "".join(_SIGNAL_TOKEN_CN[token] for token in tokens)


def _factor_display_name(factor_id: str) -> str:
    indicator, signal_key = str(factor_id).split("_", 1)
    return f"{indicator}_{_translate_signal_key(signal_key)}"


def _build_catalog(factor_ids: Sequence[str]) -> dict[str, object]:
    labels = {factor_id: _factor_display_name(factor_id) for factor_id in factor_ids}
    if len(labels) != len(set(labels.values())):
        duplicates = sorted({label for label in labels.values() if list(labels.values()).count(label) > 1})
        raise ValueError(f"纯技术面中文显示名冲突: {duplicates}")
    groups = []
    for indicator in INDICATOR_NAMES:
        children = [factor_id for factor_id in factor_ids if factor_id.startswith(f"{indicator}_")]
        groups.append(
            {
                "group_id": f"pure_technical_{indicator.lower()}",
                "group_name": f"纯技术-{indicator}",
                "indicator": indicator,
                "children": children,
            }
        )
    return {
        "bundle_id": BUNDLE_ID,
        "factor_name_map": {labels[factor_id]: factor_id for factor_id in factor_ids},
        "factor_labels": labels,
        "groups": groups,
    }


def _write_catalog_cache(
    path: Path,
    *,
    signature: dict[str, str],
    catalog: dict[str, object],
) -> None:
    factor_labels = dict(catalog["factor_labels"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "signature": signature,
                "factor_ids": list(factor_labels),
                "factor_labels": factor_labels,
                "groups": catalog["groups"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _compute_indicator(
    indicator: str,
    *,
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    V: pd.DataFrame,
    H_adj: pd.DataFrame,
    L_adj: pd.DataFrame,
    C_adj: pd.DataFrame,
    ama_state_cache_path: str | Path | None = None,
    ama_state_only: bool = False,
) -> dict[str, pd.DataFrame]:
    if indicator == "ADX":
        return ADX().get_factor_matrices(H, L, C)
    if indicator == "AMA":
        if ama_state_cache_path is not None:
            return build_ama_factor_matrices_with_state(
                C,
                state_cache_path=ama_state_cache_path,
                state_only=ama_state_only,
            )
        return AMA().get_factor_matrices(O, H, L, C, V)
    if indicator == "APO":
        return APO().get_factor_matrices(O, H, L, C, V)
    if indicator == "AROON":
        return AROON().get_factor_matrices(O, H, L, C, V)
    if indicator == "BOLL":
        return BOLL().get_factor_matrices(O, H, L, C, V)
    if indicator == "CCI":
        return CCI().get_factor_matrices(O, H, L, C, V)
    if indicator == "CMO":
        return CMO().get_factor_matrices(O, H, L, C, V)
    if indicator == "DEMA":
        return DEMA().get_factor_matrices(O, H, L, C, V)
    if indicator == "MACD":
        return MACD().get_factor_matrices(O, H, L, C, V, H_adj, L_adj, C_adj)
    if indicator == "MFI":
        return MFI().get_factor_matrices(O, H, L, C, V)
    if indicator == "MOM":
        return MOM().get_factor_matrices(C, V)
    if indicator == "PPO":
        return PPO().get_factor_matrices(C, V)
    if indicator == "ROC":
        return ROC().get_factor_matrices(C, V)
    if indicator == "RSI":
        return RSI().get_factor_matrices(O, H, L, C, V, H_adj, L_adj, C_adj)
    if indicator == "STOCH":
        return STOCH().get_factor_matrices(O, H, L, C, V)
    if indicator == "ULTOSC":
        return ULTOSC().get_factor_matrices(H, L, C, V)
    if indicator == "WILLR":
        return WILLR().get_factor_matrices(O, H, L, C, V)
    if indicator == "WMA":
        return WMA().get_factor_matrices(O, H, L, C, V)
    raise ValueError(f"未知纯技术面指标: {indicator}")


def _validate_and_prefix(
    indicator: str,
    factor_dfs: dict[str, pd.DataFrame],
    *,
    index: pd.Index,
    columns: pd.Index,
) -> dict[str, pd.DataFrame]:
    result: dict[str, pd.DataFrame] = {}
    for signal_key, frame in factor_dfs.items():
        factor_id = f"{indicator}_{str(signal_key).strip()}"
        if factor_id in RETIRED_FACTOR_IDS:
            continue
        if not _FACTOR_ID_PATTERN.fullmatch(factor_id):
            raise ValueError(f"因子唯一名不符合规范: {factor_id}")
        if factor_id in result:
            raise ValueError(f"因子唯一名重复: {factor_id}")
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"{factor_id} 输出不是 DataFrame: {type(frame)!r}")
        if not frame.index.equals(index) or not frame.columns.equals(columns):
            raise ValueError(f"{factor_id} 输出轴与输入矩阵不一致")
        result[factor_id] = frame
    return result


def _compute_single_bundle_raw(
    *,
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    V: pd.DataFrame,
    selected_bundles,
    T=None,
    enable_bottom_cache=True,
    valid_bar=None,
):
    del T, enable_bottom_cache, valid_bar
    indicator = str(next(iter(selected_bundles))).strip().upper()
    raw = _compute_indicator(
        indicator,
        O=O,
        H=H,
        L=L,
        C=C,
        V=V,
        H_adj=H,
        L_adj=L,
        C_adj=C,
    )
    prefixed = _validate_and_prefix(indicator, raw, index=C.index, columns=C.columns)
    factor_labels = {name: _factor_display_name(name) for name in prefixed}
    return {indicator}, [
        {
            "bundle_id": BUNDLE_ID,
            "indicator": indicator,
            "factor_dfs": prefixed,
            "factor_name_map": {label: name for name, label in factor_labels.items()},
            "factor_labels": factor_labels,
        }
    ]


def _normalize_indicators(selected_indicators: Sequence[str] | None) -> list[str]:
    if not selected_indicators:
        return list(INDICATOR_NAMES)
    requested = {str(name).strip().upper() for name in selected_indicators if str(name).strip()}
    unknown = sorted(requested.difference(INDICATOR_NAMES))
    if unknown:
        raise ValueError(f"未知纯技术面指标: {', '.join(unknown)}")
    return [name for name in INDICATOR_NAMES if name in requested]


# D25：沿用各get_factor_matrices默认参数原有的预热长度，不改变指标参数。
# 只把这些阶段的人为占位0改为未知；成熟后的真实0保持原样。
_PURE_WARMUP_ROWS = {
    "ADX": 28, "AMA": 20, "APO": 52, "AROON": 28, "BOLL": 40, "CCI": 40,
    "CMO": 28, "DEMA": 40, "MACD": 26, "MFI": 28, "MOM": 20, "PPO": 52,
    "ROC": 24, "RSI": 28, "STOCH": 20, "ULTOSC": 56, "WILLR": 17, "WMA": 100,
}


def _pure_warmup_eligible(indicator: str, observed: pd.DataFrame,
                          *, cumulative_bars: pd.DataFrame | None = None) -> pd.DataFrame:
    """逐股计数，并保留2026-04-30及以前输出口径；不把NaN当停牌删行。"""
    counts = observed.cumsum() if cumulative_bars is None else cumulative_bars
    ready = counts.gt(_PURE_WARMUP_ROWS[indicator])
    if isinstance(observed.index, pd.DatetimeIndex):
        ready.loc[observed.index <= pd.Timestamp("2026-04-30"), :] = True
    else:
        # 无日期的目录发现/内部算法调用不推断适用日期，正式输出使用真实日期轴。
        ready.loc[:, :] = True
    return ready


def iter_pure_technical_factor_bundles(
    *,
    O: pd.DataFrame,
    H: pd.DataFrame,
    L: pd.DataFrame,
    C: pd.DataFrame,
    V: pd.DataFrame,
    H_adj: pd.DataFrame | None = None,
    L_adj: pd.DataFrame | None = None,
    C_adj: pd.DataFrame | None = None,
    valid_bar: pd.DataFrame | None = None,
    selected_indicators: Sequence[str] | None = None,
    selected_factors: Sequence[str] | None = None,
    ama_state_cache_path: str | Path | None = None,
    ama_state_only: bool = False,
) -> Iterator[dict[str, object]]:
    """按指标逐个生成 bundle，避免同时持有全部 401 个矩阵。"""
    observed = (valid_bar.reindex(index=C.index, columns=C.columns).fillna(False).astype(bool)
                if valid_bar is not None else O.notna() | C.notna() | H.notna() | L.notna() | V.notna())
    valid_bar = observed
    bad_price = observed & (~np.isfinite(C) | C.le(0) | ~np.isfinite(H) | H.le(0)
                            | ~np.isfinite(L) | L.le(0) | H.lt(L))
    bad_volume = observed & (~np.isfinite(V) | V.lt(0))
    price_eligible = observed & ~bad_price.cummax()
    if bad_price.to_numpy().any():
        O, H, L, C = (frame.mask(bad_price) for frame in (O, H, L, C))
    adjusted = (
        H_adj if H_adj is not None else H,
        L_adj if L_adj is not None else L,
        C_adj if C_adj is not None else C,
    )
    adjusted_matches_primary = (
        adjusted[0] is H and adjusted[1] is L and adjusted[2] is C
    )
    target_factors = {str(name).strip() for name in (selected_factors or []) if str(name).strip()}

    warmup_counts = None
    for indicator in _normalize_indicators(selected_indicators):
        if target_factors and not any(name.startswith(f"{indicator}_") for name in target_factors):
            continue

        if indicator == "AMA" and ama_state_cache_path is not None:
            ama_close = C
            mask = None
            if valid_bar is not None:
                mask = valid_bar.reindex(index=C.index, columns=C.columns).fillna(False)
                # AMA 是按有效 K 线递归的状态指标。前向填充价格只用于矩阵对齐，
                # 停牌或缺失交易日不能作为一根重复价格 K 线推进状态。
                # 实际K线的必要价格损坏后暂停状态；不能dropna跳过损坏日继续推进。
                ama_close = C.where(mask & price_eligible)
            raw = _compute_indicator(
                indicator,
                O=O,
                H=H,
                L=L,
                C=ama_close,
                V=V,
                H_adj=adjusted[0],
                L_adj=adjusted[1],
                C_adj=adjusted[2],
                ama_state_cache_path=ama_state_cache_path,
                ama_state_only=ama_state_only,
            )
            prefixed = _validate_and_prefix(indicator, raw, index=C.index, columns=C.columns)
            if mask is not None:
                prefixed = {name: frame.where(mask) for name, frame in prefixed.items()}
            factor_labels = {name: _factor_display_name(name) for name in prefixed}
            output = {
                "bundle_id": BUNDLE_ID,
                "indicator": indicator,
                "factor_dfs": prefixed,
                "factor_name_map": {label: name for name, label in factor_labels.items()},
                "factor_labels": factor_labels,
            }
        elif valid_bar is not None and adjusted_matches_primary:
            _, outputs = compute_bundles_with_valid_bar(
                _compute_single_bundle_raw,
                O=O,
                H=H,
                L=L,
                C=C,
                V=V,
                selected_bundles=[indicator],
                valid_bar=valid_bar,
                compact_leading=True,
            )
            output = outputs[0]
        else:
            # 显式传入另一套复权价时也要压紧真实K线；两套价必须使用同一日期映射。
            # 不能仅对输出遮罩，否则中间停牌槽仍参与形态回溯和递推。
            prefixed = {}
            for code in C.columns:
                rows = C.index[observed[code].to_numpy()]
                if not len(rows):
                    continue
                take = lambda frame: frame.reindex(index=rows, columns=[code])
                raw = _compute_indicator(indicator, O=take(O), H=take(H), L=take(L),
                    C=take(C), V=take(V), H_adj=take(adjusted[0]),
                    L_adj=take(adjusted[1]), C_adj=take(adjusted[2]))
                part = _validate_and_prefix(indicator, raw, index=rows, columns=pd.Index([code]))
                for name, frame in part.items():
                    if name not in prefixed:
                        prefixed[name] = pd.DataFrame(np.nan, index=C.index, columns=C.columns)
                    prefixed[name].loc[rows, code] = frame[code].to_numpy()
            if not prefixed:
                _, outputs = compute_bundles_with_valid_bar(_compute_single_bundle_raw,
                    O=O, H=H, L=L, C=C, V=V, selected_bundles=[indicator], valid_bar=observed,
                    compact_leading=True)
                prefixed = outputs[0]["factor_dfs"]
            factor_labels = {name: _factor_display_name(name) for name in prefixed}
            output = {
                "bundle_id": BUNDLE_ID,
                "indicator": indicator,
                "factor_dfs": prefixed,
                "factor_name_map": {label: name for name, label in factor_labels.items()},
                "factor_labels": factor_labels,
            }

        # AMA持久状态已成熟时，短输入尾部不是上市初期；其bootstrap路径单独屏蔽预热。
        if indicator == "AMA" and ama_state_cache_path is not None:
            warmup_eligible = True
        else:
            # 同一批次只累计一次真实K线根数，避免18个指标重复扫描整块矩阵。
            if warmup_counts is None:
                warmup_counts = observed.cumsum()
            warmup_eligible = _pure_warmup_eligible(indicator, observed, cumulative_bars=warmup_counts)
        output["factor_dfs"] = {
            name: frame.where(price_eligible & warmup_eligible & (~bad_volume.cummax()
                if indicator == "MFI" or "volume" in name else True))
            for name, frame in output["factor_dfs"].items()
        }
        if target_factors:
            factor_dfs = {
                name: frame
                for name, frame in output["factor_dfs"].items()
                if name in target_factors
            }
            if not factor_dfs:
                continue
            output = {
                **output,
                "factor_dfs": factor_dfs,
                "factor_name_map": {
                    label: name
                    for label, name in output["factor_name_map"].items()
                    if name in factor_dfs
                },
                "factor_labels": {
                    name: label
                    for name, label in output["factor_labels"].items()
                    if name in factor_dfs
                },
            }
        yield output


def _module_signature() -> dict[str, str]:
    bundle_stat = Path(__file__).stat()
    signature: dict[str, str] = {
        "bundle": f"{Path(__file__).name}:{bundle_stat.st_size}:{bundle_stat.st_mtime_ns}"
    }
    for indicator in INDICATOR_NAMES:
        path = _MODULE_DIR / f"{indicator}.py"
        stat = path.stat()
        signature[indicator] = f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
    return signature


def _synthetic_matrices() -> tuple[pd.DataFrame, ...]:
    index = pd.date_range("2024-01-01", periods=160, freq="B")
    columns = ["SYNTH_A.SZ", "SYNTH_B.SH"]
    rng = np.random.default_rng(20260722)
    close = pd.DataFrame(
        100.0 + np.cumsum(rng.normal(0.0, 1.0, (len(index), len(columns))), axis=0),
        index=index,
        columns=columns,
    )
    open_ = close + rng.normal(0.0, 0.3, close.shape)
    high = pd.DataFrame(np.maximum(open_, close), index=index, columns=columns) + 1.0
    low = pd.DataFrame(np.minimum(open_, close), index=index, columns=columns) - 1.0
    volume = pd.DataFrame(
        rng.integers(10_000, 1_000_000, close.shape), index=index, columns=columns
    ).astype(float)
    return open_, high, low, close, volume


def _discover_factor_ids() -> list[str]:
    O, H, L, C, V = _synthetic_matrices()
    factor_ids: list[str] = []
    for output in iter_pure_technical_factor_bundles(O=O, H=H, L=L, C=C, V=V):
        factor_ids.extend(output["factor_dfs"].keys())
    if len(factor_ids) != len(set(factor_ids)):
        duplicates = sorted({name for name in factor_ids if factor_ids.count(name) > 1})
        raise ValueError(f"纯技术面因子唯一名冲突: {duplicates}")
    return factor_ids


def get_factor_catalog(
    *,
    force_refresh: bool = False,
    cache_path: str | Path = DEFAULT_CATALOG_CACHE_PATH,
) -> dict[str, object]:
    global _CATALOG_MEMORY, _CATALOG_MEMORY_SIGNATURE
    signature = _module_signature()
    path = Path(cache_path)

    if (
        not force_refresh
        and _CATALOG_MEMORY is not None
        and _CATALOG_MEMORY_SIGNATURE == signature
    ):
        if not path.is_file():
            _write_catalog_cache(path, signature=signature, catalog=_CATALOG_MEMORY)
        return dict(_CATALOG_MEMORY)
    if not force_refresh and path.is_file():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("signature") == signature and isinstance(cached.get("factor_ids"), list):
                factor_ids = [str(name) for name in cached["factor_ids"]]
                catalog = _build_catalog(factor_ids)
                _CATALOG_MEMORY = catalog
                _CATALOG_MEMORY_SIGNATURE = signature
                if not isinstance(cached.get("factor_labels"), dict) or not isinstance(cached.get("groups"), list):
                    _write_catalog_cache(path, signature=signature, catalog=catalog)
                return dict(catalog)
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    factor_ids = _discover_factor_ids()
    catalog = _build_catalog(factor_ids)
    _write_catalog_cache(path, signature=signature, catalog=catalog)
    _CATALOG_MEMORY = catalog
    _CATALOG_MEMORY_SIGNATURE = signature
    return dict(catalog)


def get_factor_lookback_config() -> dict[str, object]:
    factor_ids = list(get_factor_catalog()["factor_name_map"].values())
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": DEFAULT_LOOKBACK_DAYS,
        "factor_lookback_days": {name: DEFAULT_LOOKBACK_DAYS for name in factor_ids},
        "full_history_factor_keys": sorted(name for name in factor_ids if name.startswith("AMA_")),
    }


__all__ = [
    "BUNDLE_ID",
    "INDICATOR_NAMES",
    "get_factor_catalog",
    "get_factor_lookback_config",
    "iter_pure_technical_factor_bundles",
]
