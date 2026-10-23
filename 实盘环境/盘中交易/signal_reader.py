# -*- coding: utf-8 -*-
"""读取用户自有信号源。

- 当天信号：D:/database/intraday_signal_web/signal_hits.sqlite（first_hits 表）
- 历史信号：实盘环境/每日信号log/每日信号_YYYY-MM-DD.log（JSON 行）

信号字段：trading_day / htsc_code / signal_name / signal_time / source_tick_ts / last_price
（log 另有 signal_label 中文名、signal_value 信号值）
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SIGNAL_HITS_DB = Path(r"D:/database/intraday_signal_web/signal_hits.sqlite")
SIGNAL_LOG_DIR = Path(r"C:\Users\Administrator\Desktop\python_venv\实盘环境\每日信号log")

# 九项可选信号的英文 ID → 中文名（与 实盘环境/README.md 对齐）
SIGNAL_LABELS: dict[str, str] = {
    "hong_historical_bottom": "洪历史大底",
    "hong_near_historical_bottom": "洪近历史大底",
    "hong_major_bottom": "洪大底",
    "hong_small_bottom": "洪小底",
    "hong_mini_bottom": "洪迷你底",
    "hong_ultra_mini_bottom": "洪超迷你底",
    "total_buy_signal": "总买入信号",
    "tdx_five_day_level6_no_concentration": "五日内六级（去掉集中总）",
    "sell_factor_1_5_120": "弱卖因子（1.5-120）",
}


def _label(name: str) -> str:
    return SIGNAL_LABELS.get(name, name)


def read_today_signals(trading_day: str | None = None) -> list[dict[str, Any]]:
    """读 signal_hits.sqlite 的 first_hits；trading_day 缺省返回最新交易日。"""
    if not SIGNAL_HITS_DB.exists():
        return []
    con = sqlite3.connect(str(SIGNAL_HITS_DB))
    try:
        con.row_factory = sqlite3.Row
        if trading_day:
            rows = con.execute(
                "SELECT * FROM first_hits WHERE trading_day=? ORDER BY signal_time",
                (trading_day,),
            ).fetchall()
        else:
            latest = con.execute("SELECT MAX(trading_day) FROM first_hits").fetchone()[0]
            rows = con.execute(
                "SELECT * FROM first_hits WHERE trading_day=? ORDER BY signal_time",
                (latest,),
            ).fetchall() if latest else []
    finally:
        con.close()
    out = []
    for r in rows:
        d = dict(r)
        d["signal_label"] = _label(d.get("signal_name", ""))
        out.append(d)
    return out


def read_history_signals(days: int | None = None) -> list[dict[str, Any]]:
    """读全部历史每日信号log（合并所有 log 文件），按时间排序。days 限制最近 N 个文件。"""
    logs = sorted(SIGNAL_LOG_DIR.glob("每日信号_*.log"))
    if days:
        logs = logs[-days:]
    out: list[dict[str, Any]] = []
    for path in logs:
        try:
            with path.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    obj.setdefault("signal_label", _label(obj.get("signal_name", "")))
                    out.append(obj)
        except OSError:
            continue
    out.sort(key=lambda x: (x.get("trading_day", ""), x.get("signal_time", "")))
    return out


def signals_for_code(code: str, history_days: int | None = 30) -> list[dict[str, Any]]:
    """查某只股票的信号（当天 + 历史），按 交易日+代码+信号名+时间 去重。"""
    today = read_today_signals()
    hist = read_history_signals(days=history_days)
    merged = hist + today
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


def latest_signals_summary(limit: int = 100) -> dict[str, Any]:
    """当天信号概览：总数、按信号类型统计、最新若干条。"""
    today = read_today_signals()
    by_signal: dict[str, int] = {}
    for s in today:
        name = s.get("signal_name", "")
        by_signal[name] = by_signal.get(name, 0) + 1
    return {
        "trading_day": today[0].get("trading_day") if today else None,
        "total": len(today),
        "by_signal": [{"signal_name": k, "signal_label": _label(k), "count": v}
                      for k, v in sorted(by_signal.items(), key=lambda x: -x[1])],
        "latest": today[-limit:][::-1] if today else [],
    }
