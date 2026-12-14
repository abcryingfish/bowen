# -*- coding: utf-8 -*-
"""只读取用户本机当天信号源。

数据来自 D:/database/intraday_signal_web/signal_hits.sqlite 的 first_hits 表；
本模块不读取每日历史日志，也不允许按其他日期查询。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

SIGNAL_HITS_DB = Path(r"D:/database/intraday_signal_web/signal_hits.sqlite")

# 九项可选信号的英文 ID → 中文名（与 实盘环境/README.md 对齐）
SIGNAL_LABELS: dict[str, str] = {
    "hong_historical_bottom": "洪历史大底",
    "hong_near_historical_bottom": "洪近历史大底",
    "hong_major_bottom": "洪大底",
    "hong_small_bottom": "洪小底",
    "hong_mini_bottom": "洪迷你底",
    "hong_ultra_mini_bottom": "洪超迷你底",
    "total_buy_signal": "次买入信号",
    "tdx_five_day_level6_no_concentration": "五日内六级（去掉集中总）",
    "sell_factor_1_5_120": "弱卖因子（1.5-120）",
}


def _label(name: str) -> str:
    return SIGNAL_LABELS.get(name, name)


def _local_today() -> str:
    """返回服务所在机器的本地日期（YYYY-MM-DD）。"""
    return datetime.now().strftime("%Y-%m-%d")


def read_today_signals(trading_day: str | None = None) -> list[dict[str, Any]]:
    """只读取本机当天的 first_hits，不回退到最近交易日。"""
    today = _local_today()
    # 保留参数以兼容已有内部调用；跨日参数不再允许读取其他日期。
    if trading_day is not None and trading_day != today:
        return []
    if not SIGNAL_HITS_DB.exists():
        return []
    con = sqlite3.connect(SIGNAL_HITS_DB.as_uri() + "?mode=ro", uri=True)
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT * FROM first_hits WHERE trading_day=? ORDER BY signal_time",
            (today,),
        ).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        d = dict(r)
        d["signal_label"] = _label(d.get("signal_name", ""))
        out.append(d)
    return out


def signals_for_code(code: str, history_days: int | None = 30) -> list[dict[str, Any]]:
    """只查某只股票本机当天的信号；保留 history_days 参数兼容旧请求。"""
    del history_days
    merged = read_today_signals()
    code = str(code).upper()
    seen: set[tuple] = set()
    rows: list[dict[str, Any]] = []
    for s in merged:
        if str(s.get("htsc_code", "")).upper() != code:
            continue
        key = (s.get("trading_day"), s.get("htsc_code"), s.get("signal_name"), s.get("signal_time"))
        if key in seen:
            continue
        seen.add(key)
        rows.append(s)
    rows.sort(key=lambda x: (x.get("trading_day", ""), x.get("signal_time", "")), reverse=True)
    return rows


def latest_signals_summary(limit: int | None = None) -> dict[str, Any]:
    """当天信号概览；默认返回全部当日明细，最新信号排在前面。"""
    today = read_today_signals()
    by_signal: dict[str, int] = {}
    for s in today:
        name = s.get("signal_name", "")
        by_signal[name] = by_signal.get(name, 0) + 1
    latest = today[::-1]
    if limit is not None:
        latest = latest[:max(0, limit)]
    return {
        "trading_day": _local_today(),
        "total": len(today),
        "by_signal": [{"signal_name": k, "signal_label": _label(k), "count": v}
                      for k, v in sorted(by_signal.items(), key=lambda x: -x[1])],
        "latest": latest,
    }
