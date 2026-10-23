# -*- coding: utf-8 -*-
"""indicators 单元测试：用构造的历史日线 + 当日行情，手算对照关键指标。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd

from indicators import IndicatorContext


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


def make_hist(closes: list[float], highs=None, lows=None, volumes=None) -> pd.DataFrame:
    n = len(closes)
    highs = highs if highs is not None else [c + 0.5 for c in closes]
    lows = lows if lows is not None else [c - 0.5 for c in closes]
    volumes = volumes if volumes is not None else [100.0] * n
    return pd.DataFrame({
        "time": pd.date_range("2020-01-01", periods=n, freq="D"),
        "open": closes, "high": highs, "low": lows, "close": closes, "volume": volumes,
    })


# ---- 场景1：10 天递增 + 当日更高（手算对照）----
hist = make_hist([10.0, 11, 12, 13, 14, 15, 16, 17, 18, 19])
quote = {"last_price": 20.0, "high": 20.5, "low": 19.5, "volume": 200.0, "last_close": 19.0}
ctx = IndicatorContext(hist, quote)

# MA5 含当日 = (15+16+17+18+19+20)/6 = 17.5，20>17.5
check("price_above_ma(5)", ctx.value("price_above_ma", {"n": 5}) == 1.0, str(ctx.value("price_above_ma", {"n": 5})))
check("price_below_ma(5)", ctx.value("price_below_ma", {"n": 5}) == 0.0)
# 过去5日最高 = 19.5，当日 high 20.5 > 19.5 → 新高
check("new_high_n(5)", ctx.value("new_high_n", {"n": 5}) == 1.0, str(ctx.value("new_high_n", {"n": 5})))
# 过去5日最低 = 14.5，当日 low 19.5 不低 → 非新低
check("new_low_n(5)", ctx.value("new_low_n", {"n": 5}) == 0.0)

# ---- 场景1b：量比（需 20 日历史，历史量 100、当日量 200 → 量比 2）----
hist_v = make_hist([10.0] * 25)
quote_v = {"last_price": 10.0, "high": 10.5, "low": 9.5, "volume": 200.0}
ctx_v = IndicatorContext(hist_v, quote_v)
check("volume_ratio=2", abs(ctx_v.value("volume_ratio") - 2.0) < 1e-9, str(ctx_v.value("volume_ratio")))

# ---- 场景2：70 天单调递增 → 多头排列 ----
hist2 = make_hist([float(i) for i in range(1, 71)])
quote2 = {"last_price": 71.0, "high": 71.5, "low": 70.5, "volume": 100.0}
ctx2 = IndicatorContext(hist2, quote2)
check("单调递增多头排列", ctx2.value("ma_bullish") == 1.0, str(ctx2.value("ma_bullish")))
check("单调递增非空头", ctx2.value("ma_bearish") == 0.0)

# ---- 场景3：V 形反转 → MACD 金叉或死叉可算（冒烟：返回 0/1 不抛异常）----
up = [float(i) for i in range(50, 20, -1)]  # 50 → 21 下跌
down = [float(i) for i in range(21, 51)]    # 21 → 50 上涨
hist3 = make_hist(up + down)
quote3 = {"last_price": 51.0, "high": 51.5, "low": 50.5, "volume": 100.0}
ctx3 = IndicatorContext(hist3, quote3)
v = ctx3.value("macd_golden_cross")
check("MACD金叉返回 0/1", v in (0.0, 1.0), str(v))
v = ctx3.value("macd_death_cross")
check("MACD死叉返回 0/1", v in (0.0, 1.0))

# ---- 场景4：KDJ / RSI / 布林 / 唐奇安 冒烟 ----
j = ctx3.value("kdj_j")
check("KDJ J 值为数值", j is not None and -50 <= j <= 150, str(j))
check("KDJ超卖返回 0/1", ctx3.value("kdj_oversold") in (0.0, 1.0))
check("KDJ超买返回 0/1", ctx3.value("kdj_overbought") in (0.0, 1.0))
r = ctx3.value("rsi", {"n": 6})
check("RSI 值在 0~100", r is not None and 0 <= r <= 100, str(r))
check("RSI超卖返回 0/1", ctx3.value("rsi_oversold", {"n": 6}) in (0.0, 1.0))
check("布林上穿返回 0/1", ctx3.value("boll_break_upper") in (0.0, 1.0))
check("布林下穿返回 0/1", ctx3.value("boll_break_lower") in (0.0, 1.0))
check("唐奇安上破返回 0/1", ctx3.value("donchian_break_up") in (0.0, 1.0))
check("唐奇安下破返回 0/1", ctx3.value("donchian_break_down") in (0.0, 1.0))

# ---- 场景5：MAC 底背离/顶背离/MAC总 ----
check("底背离返回 0/1", ctx3.value("macd_bottom_divergence") in (0.0, 1.0), str(ctx3.value("macd_bottom_divergence")))
check("顶背离返回 0/1", ctx3.value("macd_top_divergence") in (0.0, 1.0))
check("MAC总返回 0-4", ctx3.value("mac_total") in (0.0, 1.0, 2.0, 3.0, 4.0), str(ctx3.value("mac_total")))

# ---- 场景6：未实现指标返回 None ----
check("抄底总分未实现返回 None", ctx3.value("bottom_fishing_score") is None)
check("未知指标返回 None", ctx3.value("不存在") is None)

# ---- 场景7：空历史（新股）不抛异常 ----
empty = make_hist([])
ctx6 = IndicatorContext(empty, {"last_price": 10.0})
check("空历史 price_above_ma 返回 None", ctx6.value("price_above_ma", {"n": 5}) is None)

print("\nindicators 单元测试全部通过。")
