# -*- coding: utf-8 -*-
"""技术指标计算：单票历史日线 + 当日行情 → 指标最新值（盘中规则引擎用）。

只读 stock_basic_data_daily（历史日线），拼接 latest_quote 当日行情，计算通达信口径指标。
第一版覆盖「均线/量比/N日新高新低/MACD金叉死叉/KDJ/RSI/布林/唐奇安」；
底背离/顶背离、抄底/逃顶总分、筹码、相对大盘等复杂指标留待后续接入。
"""
from __future__ import annotations

from typing import Any

import duckdb
import numpy as np
import pandas as pd

DAILY_BASE = r"D:/database/stock_basic_data_daily"
TURNOVER_BASE = r"D:/database/qmt_turnover_data"


def load_history(code: str, days: int = 300) -> pd.DataFrame:
    """读单票历史日线（升序），列 time/open/high/low/close/volume。"""
    con = duckdb.connect(":memory:")
    try:
        df = con.execute(
            "SELECT time, open, high, low, close, volume FROM read_parquet("
            "'D:/database/stock_basic_data_daily/year=*/month=*/merged.parquet',"
            " hive_partitioning=true, union_by_name=true)"
            " WHERE htsc_code = ? ORDER BY time DESC LIMIT ?",
            [code, days],
        ).fetchdf()
    finally:
        con.close()
    if df is None or df.empty:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    return df.sort_values("time").reset_index(drop=True)


def load_circulating_capital(code: str) -> float | None:
    """读最新流通股本（qmt_turnover_data.circulating_capital），用于当日换手率。"""
    con = duckdb.connect(":memory:")
    try:
        row = con.execute(
            "SELECT circulating_capital FROM read_parquet("
            "'D:/database/qmt_turnover_data/year=*/month=*/merged.parquet',"
            " hive_partitioning=true, union_by_name=true)"
            " WHERE htsc_code = ? ORDER BY time DESC LIMIT 1",
            [code],
        ).fetchone()
    finally:
        con.close()
    if row and row[0]:
        try:
            return float(row[0])
        except (TypeError, ValueError):
            return None
    return None


def _sma(s: pd.Series, n: int, m: int = 1) -> pd.Series:
    """通达信 SMA(X,N,M)= (M*X + (N-M)*Y')/N，用 ewm(alpha=M/N) 近似。"""
    return s.ewm(alpha=m / n, adjust=False).mean()


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


class IndicatorContext:
    """持有拼接后的价格/成交量序列，按 metric+params 计算指标值。"""

    def __init__(self, hist: pd.DataFrame, quote: dict[str, Any]):
        last_price = _f(quote.get("last_price"))
        last_high = _f(quote.get("high")) if _f(quote.get("high")) is not None else last_price
        last_low = _f(quote.get("low")) if _f(quote.get("low")) is not None else last_price
        last_vol = _f(quote.get("volume")) or 0.0

        if hist is None or hist.empty:
            self.closes = pd.Series([last_price] if last_price is not None else [], dtype=float)
            self.highs = pd.Series([last_high] if last_high is not None else [], dtype=float)
            self.lows = pd.Series([last_low] if last_low is not None else [], dtype=float)
            self.volumes = pd.Series([last_vol], dtype=float)
        else:
            self.closes = pd.concat([hist["close"].astype(float), pd.Series([last_price])], ignore_index=True)
            self.highs = pd.concat([hist["high"].astype(float), pd.Series([last_high])], ignore_index=True)
            self.lows = pd.concat([hist["low"].astype(float), pd.Series([last_low])], ignore_index=True)
            self.volumes = pd.concat([hist["volume"].astype(float), pd.Series([last_vol])], ignore_index=True)

        self._ma_cache: dict[int, pd.Series] = {}
        self._macd_cache: tuple[pd.Series, pd.Series] | None = None
        self._kdj_cache: tuple[pd.Series, pd.Series, pd.Series] | None = None

    # ---- 内部序列 ----
    def _ma(self, n: int) -> pd.Series:
        if n not in self._ma_cache:
            self._ma_cache[n] = self.closes.rolling(n).mean()
        return self._ma_cache[n]

    def _macd(self) -> tuple[pd.Series, pd.Series]:
        if self._macd_cache is None:
            dif = _ema(self.closes, 12) - _ema(self.closes, 26)
            dea = _ema(dif, 9)
            self._macd_cache = (dif, dea)
        return self._macd_cache

    def _kdj(self) -> tuple[pd.Series, pd.Series, pd.Series]:
        if self._kdj_cache is None:
            low9 = self.lows.rolling(9).min()
            high9 = self.highs.rolling(9).max()
            rsv = (self.closes - low9) / (high9 - low9).replace(0, np.nan) * 100
            rsv = rsv.fillna(0.0)
            k = _sma(rsv, 3, 1)
            d = _sma(k, 3, 1)
            j = 3 * k - 2 * d
            self._kdj_cache = (k, d, j)
        return self._kdj_cache

    def _rsi(self, n: int) -> pd.Series:
        delta = self.closes.diff()
        up = delta.clip(lower=0)
        down = (-delta).clip(lower=0)
        # Wilder 平滑
        avg_up = up.ewm(alpha=1 / n, adjust=False).mean()
        avg_down = down.ewm(alpha=1 / n, adjust=False).mean()
        rs = avg_up / avg_down.replace(0, np.nan)
        rsi = 100 - 100 / (1 + rs)
        return rsi.fillna(50.0)

    def _boll(self) -> tuple[pd.Series, pd.Series, pd.Series]:
        mid = self.closes.rolling(20).mean()
        std = self.closes.rolling(20).std()
        return mid + 2 * std, mid, mid - 2 * std

    @staticmethod
    def _cross_up(a: pd.Series, b: pd.Series) -> bool:
        if len(a) < 2:
            return False
        return bool(a.iloc[-1] > b.iloc[-1] and a.iloc[-2] <= b.iloc[-2])

    @staticmethod
    def _cross_down(a: pd.Series, b: pd.Series) -> bool:
        if len(a) < 2:
            return False
        return bool(a.iloc[-1] < b.iloc[-1] and a.iloc[-2] >= b.iloc[-2])

    def _macd_bottom_divergence(self, n: int = 26) -> bool:
        """简化底背离：近 n 日价格新低，但 DIF 高于过去 n 日最低 DIF。"""
        dif, _ = self._macd()
        if len(dif) < n + 1:
            return False
        cur_close = self.closes.iloc[-1]
        prev_low_close = self.closes.iloc[-n - 1:-1].min()
        cur_dif = dif.iloc[-1]
        prev_low_dif = dif.iloc[-n - 1:-1].min()
        return bool(cur_close <= prev_low_close and cur_dif > prev_low_dif)

    def _macd_top_divergence(self, n: int = 26) -> bool:
        """简化顶背离：近 n 日价格新高，但 DIF 低于过去 n 日最高 DIF。"""
        dif, _ = self._macd()
        if len(dif) < n + 1:
            return False
        cur_close = self.closes.iloc[-1]
        prev_high_close = self.closes.iloc[-n - 1:-1].max()
        cur_dif = dif.iloc[-1]
        prev_high_dif = dif.iloc[-n - 1:-1].max()
        return bool(cur_close >= prev_high_close and cur_dif < prev_high_dif)

    def _mac_total(self) -> float:
        """简化 MAC总(0-4)。口径与 ZXW因子/MACD因子.py 的完整实现不完全一致，仅供盘中触发参考。"""
        dif, dea = self._macd()
        mac = 2 * (dif - dea)
        red = bool(mac.iloc[-1] > 0)
        golden = self._cross_up(dif, dea)
        golden_7d = bool((dif.iloc[-7:] > dea.iloc[-7:]).any())
        bottom = self._macd_bottom_divergence()
        top = self._macd_top_divergence()
        if bottom and (red or golden):
            return 4.0
        if red and golden_7d:
            return 3.0
        if golden or red:
            return 2.0
        if bottom or top:
            return 1.0
        return 0.0

    # ---- 指标入口 ----
    def value(self, metric: str, params: dict[str, Any] | None = None) -> float | None:
        p = params or {}
        if len(self.closes) == 0:
            return None
        try:
            return self._compute(metric, p)
        except Exception:
            return None

    def _compute(self, metric: str, p: dict[str, Any]) -> float | None:
        last = self.closes.iloc[-1]
        if metric == "new_high_n":
            n = int(p.get("n", 20))
            if len(self.highs) < n + 1:
                return None
            return 1.0 if self.highs.iloc[-1] > self.highs.iloc[-n - 1:-1].max() else 0.0
        if metric == "new_low_n":
            n = int(p.get("n", 20))
            if len(self.lows) < n + 1:
                return None
            return 1.0 if self.lows.iloc[-1] < self.lows.iloc[-n - 1:-1].min() else 0.0
        if metric == "volume_ratio":
            if len(self.volumes) < 21:
                return None
            base = self.volumes.iloc[-21:-1].mean()
            return float(self.volumes.iloc[-1] / base) if base > 0 else None
        if metric == "price_above_ma":
            n = int(p.get("n", 5))
            if len(self.closes) < n:
                return None
            return 1.0 if last > self._ma(n).iloc[-1] else 0.0
        if metric == "price_below_ma":
            n = int(p.get("n", 5))
            if len(self.closes) < n:
                return None
            return 1.0 if last < self._ma(n).iloc[-1] else 0.0
        if metric == "ma_golden_cross":
            f, s = int(p.get("fast", 5)), int(p.get("slow", 20))
            return 1.0 if self._cross_up(self._ma(f), self._ma(s)) else 0.0
        if metric == "ma_death_cross":
            f, s = int(p.get("fast", 5)), int(p.get("slow", 20))
            return 1.0 if self._cross_down(self._ma(f), self._ma(s)) else 0.0
        if metric in ("ma_bullish", "ma_bearish"):
            m5, m10, m20, m60 = (self._ma(n).iloc[-1] for n in (5, 10, 20, 60))
            if any(x != x for x in (m5, m10, m20, m60)):  # 历史不足，含 NaN
                return 0.0
            if metric == "ma_bullish":
                return 1.0 if m5 > m10 > m20 > m60 else 0.0
            return 1.0 if m5 < m10 < m20 < m60 else 0.0
        if metric == "macd_golden_cross":
            dif, dea = self._macd()
            return 1.0 if self._cross_up(dif, dea) else 0.0
        if metric == "macd_death_cross":
            dif, dea = self._macd()
            return 1.0 if self._cross_down(dif, dea) else 0.0
        if metric == "macd_bottom_divergence":
            return 1.0 if self._macd_bottom_divergence() else 0.0
        if metric == "macd_top_divergence":
            return 1.0 if self._macd_top_divergence() else 0.0
        if metric == "mac_total":
            return self._mac_total()
        if metric in ("kdj_j", "kdj_oversold", "kdj_overbought"):
            _, _, j = self._kdj()
            jv = float(j.iloc[-1])
            if metric == "kdj_j":
                return jv
            if metric == "kdj_oversold":
                return 1.0 if jv < 30 else 0.0
            return 1.0 if jv > 70 else 0.0
        if metric in ("rsi", "rsi_oversold", "rsi_overbought"):
            n = int(p.get("n", 6))
            rv = float(self._rsi(n).iloc[-1])
            if metric == "rsi":
                return rv
            if metric == "rsi_oversold":
                return 1.0 if rv < 30 else 0.0
            return 1.0 if rv > 70 else 0.0
        if metric in ("boll_break_upper", "boll_break_lower"):
            upper, _, lower = self._boll()
            if metric == "boll_break_upper":
                return 1.0 if self._cross_up(self.closes, upper) else 0.0
            return 1.0 if self._cross_down(self.closes, lower) else 0.0
        if metric in ("donchian_break_up", "donchian_break_down"):
            if len(self.closes) < 11:
                return None
            # 唐奇安：REF(HHV(C,10),1) / REF(LLV(C,10),1)（不含当日）
            upper = self.closes.iloc[-11:-1].max()
            lower = self.closes.iloc[-11:-1].min()
            if metric == "donchian_break_up":
                return 1.0 if last > upper and self.closes.iloc[-2] <= upper else 0.0
            return 1.0 if last < lower and self.closes.iloc[-2] >= lower else 0.0
        return None  # 未实现的指标（底背离/抄底/筹码/相对大盘等）


def _f(v: Any) -> float | None:
    try:
        if v is None:
            return None
        f = float(v)
        return f if np.isfinite(f) else None
    except (TypeError, ValueError):
        return None
