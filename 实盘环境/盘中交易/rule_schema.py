# -*- coding: utf-8 -*-
"""盘中交易规则 schema：metric/op/action 白名单 + 规则 JSON 硬校验 + 中文名→代码映射。

本模块只做「规则的定义与校验」，不联网、不读行情、不下单。
DS（DeepSeek）输出规则 JSON 后，必须经过 validate_rule 硬校验才能生效，
防止 LLM 生成无法执行的指标或越权仓位。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import polars as pl

# ============================================================================
# 白名单定义（DS 只能输出这里的 metric / op / action）
# ============================================================================

# metric 白名单：key = 英文稳定 ID（DS 输出用），value = (中文说明, 是否需要参数, 参数表)
METRIC_WHITELIST: dict[str, tuple[str, bool, dict[str, str] | None]] = {
    # ---- 价格 / 涨跌 ----
    "price": ("现价(元)", False, None),
    "change_pct": ("涨跌幅(%)", False, None),
    "open_change_pct": ("相对昨收跳空(%)", False, None),
    "limit_up": ("涨停(0/1)", False, None),
    "limit_down": ("跌停(0/1)", False, None),
    "near_limit_up": ("接近涨停(涨幅>9%)(0/1)", False, None),
    "new_high_n": ("N日新高(0/1)", True, {"n": "回看日数"}),
    "new_low_n": ("N日新低(0/1)", True, {"n": "回看日数"}),
    "drop_from_high_pct": ("从今日最高点回落(%)（负值=下跌）", False, None),
    "rise_from_low_pct": ("从今日最低点反弹(%)（正值=上涨）", False, None),
    # ---- 量能 ----
    "volume_ratio": ("量比(相对20日均量)", False, None),
    "turnover": ("换手率(%)", False, None),
    "amount": ("成交额(元)", False, None),
    # ---- 均线 ----
    "price_above_ma": ("价格站上N日均线(0/1)", True, {"n": "均线日数"}),
    "price_below_ma": ("价格跌破N日均线(0/1)", True, {"n": "均线日数"}),
    "ma_golden_cross": ("均线金叉(0/1)", True, {"fast": "快线日数", "slow": "慢线日数"}),
    "ma_death_cross": ("均线死叉(0/1)", True, {"fast": "快线日数", "slow": "慢线日数"}),
    "ma_bullish": ("均线多头排列(0/1)", False, None),
    "ma_bearish": ("均线空头排列(0/1)", False, None),
    # ---- 技术指标（复用现有因子）----
    "macd_golden_cross": ("MACD金叉(0/1)", False, None),
    "macd_death_cross": ("MACD死叉(0/1)", False, None),
    "macd_bottom_divergence": ("MACD底背离(0/1)", False, None),
    "macd_top_divergence": ("MACD顶背离(0/1)", False, None),
    "mac_total": ("MAC总(0-4)", False, None),
    "kdj_j": ("KDJ J值", False, None),
    "kdj_oversold": ("KDJ超卖(J<30)(0/1)", False, None),
    "kdj_overbought": ("KDJ超买(J>70)(0/1)", False, None),
    "rsi": ("RSI值", True, {"n": "周期"}),
    "rsi_oversold": ("RSI超卖(0/1)", True, {"n": "周期"}),
    "rsi_overbought": ("RSI超买(0/1)", True, {"n": "周期"}),
    "boll_break_upper": ("上穿布林上轨(0/1)", False, None),
    "boll_break_lower": ("下穿布林下轨(0/1)", False, None),
    "donchian_break_up": ("上破唐奇安上轨(0/1)", False, None),
    "donchian_break_down": ("下破唐奇安下轨(0/1)", False, None),
    "bottom_fishing_score": ("抄底总分(0-4)", False, None),
    "top_escape_score": ("逃顶总分(0-4)", False, None),
    "hong_bottom_score": ("洪抄底分", False, None),
    "chip_concentration": ("筹码集中度", False, None),
    "chip_peak": ("筹码峰(0-3)", False, None),
    # ---- 相对 / 持仓 / 时间 ----
    "excess_return_vs_index": ("相对基准指数超额涨幅(%)", True, {"benchmark": "基准代码"}),
    "position_pnl_pct": ("持仓浮盈亏(%)", False, None),
    "time_after": ("时间晚于HH:MM(0/1)", True, {"time": "HH:MM"}),
    "time_before": ("时间早于HH:MM(0/1)", True, {"time": "HH:MM"}),
}

OP_WHITELIST: dict[str, str] = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "eq": "==",
    "cross_up": "上穿",
    "cross_down": "下穿",
}

ACTION_WHITELIST: dict[str, str] = {
    "buy": "买入",
    "sell": "卖出",
    "add": "加仓",
    "reduce": "减仓",
    "clear": "清仓",
}

# 仓位表达三选一：position_pct(百分比) / amount(金额元) / shares(股数)
POSITION_FIELDS = ("position_pct", "amount", "shares")

# 0/1 二值信号 metric（value 必须是 0 或 1）
BINARY_METRICS = {
    "limit_up", "limit_down", "near_limit_up", "new_high_n", "new_low_n",
    "price_above_ma", "price_below_ma", "ma_golden_cross", "ma_death_cross",
    "ma_bullish", "ma_bearish", "macd_golden_cross", "macd_death_cross",
    "macd_bottom_divergence", "macd_top_divergence", "kdj_oversold",
    "kdj_overbought", "rsi_oversold", "rsi_overbought", "boll_break_upper",
    "boll_break_lower", "donchian_break_up", "donchian_break_down",
    "time_after", "time_before",
}

# ============================================================================
# 中文名 / 拼音 / 代码 → htsc_code
# ============================================================================

_CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$", re.IGNORECASE)


def _universe_path() -> Path:
    return Path(__file__).resolve().parents[2] / "全市场股票代码" / "universe.parquet"


_UNIVERSE_CACHE: pl.DataFrame | None = None


def load_universe() -> pl.DataFrame:
    """读全市场股票代码 universe（htsc_code/name/listing_state/exchange/pinyin_initials）。"""
    global _UNIVERSE_CACHE
    if _UNIVERSE_CACHE is None:
        _UNIVERSE_CACHE = pl.read_parquet(_universe_path())
    return _UNIVERSE_CACHE


def resolve_stock(raw: str) -> str | None:
    """把中文名 / 简称 / 拼音首字母 / 代码 解析为规范 htsc_code；无法唯一解析返回 None。"""
    if not raw:
        return None
    text = str(raw).strip()
    if _CODE_RE.match(text):
        return text.upper()
    # 纯 6 位数字（如 "605189"）→ 从 universe 补交易所后缀
    if re.fullmatch(r"\d{6}", text):
        universe = load_universe()
        hit = universe.filter(pl.col("htsc_code").str.starts_with(text + "."))
        if hit.height == 1:
            return hit["htsc_code"][0]
        return None  # 找不到或不唯一
    universe = load_universe()
    norm = re.sub(r"\s+", "", text)  # 去掉空白，容忍 DS 输出"贵州 茅台"
    # 1) 精确中文名（两侧均去空白）
    hit = universe.filter(pl.col("name").str.replace_all(r"\s+", "") == norm)
    if hit.height == 1:
        return hit["htsc_code"][0]
    if hit.height > 1:
        return None  # 同名不唯一，必须用代码
    # 2) 拼音首字母（不区分大小写）
    hit = universe.filter(pl.col("pinyin_initials").str.to_uppercase() == text.upper())
    if hit.height == 1:
        return hit["htsc_code"][0]
    # 3) 名称子串（简称，如"茅台"→"贵州茅台"），仅唯一命中才返回
    if norm:
        hit = universe.filter(pl.col("name").str.contains(norm, literal=True))
        if hit.height == 1:
            return hit["htsc_code"][0]
    return None


def search_stocks(query: str, limit: int = 15) -> list[dict]:
    """按关键词模糊搜索股票：代码前缀 / 拼音首字母前缀（大写）/ 中文名包含。"""
    if not query or not query.strip():
        return []
    text = query.strip()
    universe = load_universe()
    if text.isdigit():
        result = universe.filter(pl.col("htsc_code").str.starts_with(text))
    elif text.isascii() and text.isalpha():
        result = universe.filter(
            pl.col("pinyin_initials").str.to_uppercase().str.starts_with(text.upper())
        )
    else:
        result = universe.filter(pl.col("name").str.contains(text, literal=True))
    if result.height == 0:
        return []
    return result.head(limit)[["htsc_code", "name", "pinyin_initials"]].to_dicts()


# ============================================================================
# 校验
# ============================================================================

def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_condition(cond: Any) -> list[str]:
    """校验单个条件节点（叶子或嵌套组），返回错误列表。"""
    errors: list[str] = []
    if not isinstance(cond, dict):
        return ["条件节点必须是对象"]

    # 嵌套组：{logic, conditions}
    if "conditions" in cond:
        logic = cond.get("logic")
        if logic not in ("and", "or"):
            errors.append(f"嵌套组 logic 必须为 and/or，得到 {logic!r}")
        sub = cond.get("conditions")
        if not isinstance(sub, list) or not sub:
            errors.append("嵌套组 conditions 必须是非空数组")
        else:
            for i, c in enumerate(sub):
                errors.extend(f"[{i}] {e}" for e in validate_condition(c))
        return errors

    # 叶子条件：{metric, op, value, params?}
    metric = cond.get("metric")
    if metric not in METRIC_WHITELIST:
        errors.append(f"未知 metric={metric!r}")
        return errors
    op = cond.get("op")
    if op not in OP_WHITELIST:
        errors.append(f"未知 op={op!r}（metric={metric}）")
    value = cond.get("value")
    if not _is_number(value):
        errors.append(f"value 必须是数值（metric={metric}）")
    elif metric in BINARY_METRICS and value not in (0, 1):
        errors.append(f"metric={metric} 是 0/1 信号，value 必须为 0 或 1，得到 {value!r}")

    _, needs_params, param_spec = METRIC_WHITELIST[metric]
    params = cond.get("params")
    if needs_params:
        if not isinstance(params, dict):
            errors.append(f"metric={metric} 需要 params={param_spec}")
        else:
            for k in param_spec or {}:
                if k not in params:
                    errors.append(f"metric={metric} 缺参数 {k}={param_spec[k]}")
    return errors


def validate_rule(rule: dict[str, Any]) -> tuple[bool, list[str]]:
    """校验整条规则，返回 (是否通过, 错误列表)。通过时不负责中文名→代码，由调用方 resolve。"""
    errors: list[str] = []
    if not isinstance(rule, dict):
        return False, ["规则必须是 JSON 对象"]

    # 标的
    stock = rule.get("stock")
    if not stock or not isinstance(stock, str) or not stock.strip():
        errors.append("stock 不能为空（中文名/拼音/代码）")
    else:
        code = resolve_stock(stock)
        if code is None:
            errors.append(f"无法唯一解析标的 {stock!r}，请改用 6 位代码（如 603696.SH）")

    # 条件
    logic = rule.get("logic", "and")
    if logic not in ("and", "or"):
        errors.append(f"logic 必须为 and/or，得到 {logic!r}")
    conditions = rule.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        errors.append("没有识别到触发条件，请补充「什么时候买卖」"
                      "（例：涨幅超过5% / 跌破20日均线 / MACD金叉 / 从高点回落0.5%）")
    else:
        for i, c in enumerate(conditions):
            errors.extend(f"条件[{i}] {e}" for e in validate_condition(c))

    # 动作
    action = rule.get("action")
    if action not in ACTION_WHITELIST:
        errors.append(f"action 必须为 {list(ACTION_WHITELIST)}，得到 {action!r}")

    # 仓位（clear 清仓可不填；其余动作三选一）
    pos_fields = [f for f in POSITION_FIELDS if f in rule and rule[f] is not None]
    if action == "clear":
        if len(pos_fields) > 1:
            errors.append(f"clear 动作仓位字段最多一个，当前 {pos_fields}")
    elif len(pos_fields) != 1:
        errors.append(f"仓位须且只填一个：{POSITION_FIELDS}，当前 {pos_fields}")
    else:
        f = pos_fields[0]
        if not _is_number(rule[f]):
            errors.append(f"{f} 必须是数值")
        elif f == "position_pct" and not (0 < rule[f] <= 100):
            errors.append(f"position_pct 须在 (0,100] 之间")

    # 有效期
    valid_days = rule.get("valid_days", 1)
    if not isinstance(valid_days, int) or isinstance(valid_days, bool) or valid_days < 1:
        errors.append(f"valid_days 必须是 >=1 的整数（1=盘中一次），得到 {valid_days!r}")

    # 执行模式：auto=无条件直接执行；review=触发后人工审核确认（默认）
    exec_mode = rule.get("execution_mode", "review")
    if exec_mode not in ("auto", "review"):
        errors.append(f"execution_mode 必须为 auto/review，得到 {exec_mode!r}")

    return (len(errors) == 0), errors
