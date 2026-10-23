# -*- coding: utf-8 -*-
"""规则引擎：读当日行情缓存 + 历史日线，检验规则条件是否触发。

- 直接指标（无需历史）：price / change_pct / open_change_pct / amount，从 latest_quote 单条算。
- 历史指标：均线/量比/N日新高新低/MACD/KDJ/RSI/布林/唐奇安，由 indicators.IndicatorContext 算。
- 未实现的复杂指标（底背离/抄底/筹码/相对大盘）返回 None → 不触发，不误报。

数据源（均只读，不碰写入逻辑）：
  - D:/database/temp_today_data/market_cache_YYYY-MM-DD.sqlite 的 latest_quote
  - D:/database/stock_basic_data_daily 历史日线
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import indicators
from order_executor import change_percent_limit
from rule_schema import validate_rule

CACHE_DIR = Path(r"D:\database\temp_today_data")

# 可直接从 latest_quote 计算的指标（无需历史序列）
_DIRECT_METRICS = {"price", "change_pct", "open_change_pct", "amount"}

_QUOTE_FIELDS = (
    "htsc_code", "last_price", "open", "high", "low", "last_close",
    "amount", "volume", "pvolume", "ask_price", "bid_price",
)


def latest_cache_path(trading_day: str | None = None) -> Path | None:
    """返回最新一日的行情缓存路径（默认取最近一个 .sqlite，排除 -wal/-shm）。"""
    if trading_day:
        p = CACHE_DIR / f"market_cache_{trading_day}.sqlite"
        return p if p.exists() else None
    files = sorted(CACHE_DIR.glob("market_cache_*.sqlite"), reverse=True)
    return files[0] if files else None


def load_quotes(db_path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """读 latest_quote → {htsc_code: {...}}。"""
    path = Path(db_path) if db_path else latest_cache_path()
    if path is None or not path.exists():
        return {}
    con = sqlite3.connect(str(path))
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(f"SELECT {', '.join(_QUOTE_FIELDS)} FROM latest_quote").fetchall()
    finally:
        con.close()
    return {r["htsc_code"]: dict(r) for r in rows}


def _num(v: Any) -> float | None:
    try:
        if v is None:
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def compute_metric(quote: dict[str, Any], metric: str, params: dict | None = None) -> float | None:
    """直接从 quote 计算指标值；无法计算返回 None。"""
    if quote is None:
        return None
    try:
        if metric == "price":
            return _num(quote.get("last_price"))
        if metric == "change_pct":
            last, prev = _num(quote.get("last_price")), _num(quote.get("last_close"))
            return (last / prev - 1) * 100 if last is not None and prev else None
        if metric == "open_change_pct":
            opn, prev = _num(quote.get("open")), _num(quote.get("last_close"))
            return (opn / prev - 1) * 100 if opn is not None and prev else None
        if metric == "amount":
            return _num(quote.get("amount"))
        if metric == "turnover":
            cap = _num(quote.get("circulating_capital"))
            vol = _num(quote.get("pvolume"))  # 股（累计成交量）
            if vol is None:
                vol = _num(quote.get("volume"))
                if vol is not None:
                    vol = vol * 100  # 手 → 股
            return vol / cap * 100 if vol is not None and cap else None
        if metric == "position_pnl_pct":
            cost = _num(quote.get("position_cost"))
            last = _num(quote.get("last_price"))
            return (last / cost - 1) * 100 if last is not None and cost else None
        if metric in ("drop_from_high_pct", "rise_from_low_pct"):
            last = _num(quote.get("last_price"))
            if metric == "drop_from_high_pct":
                base = _num(quote.get("high"))
            else:
                base = _num(quote.get("low"))
            return (last / base - 1) * 100 if last is not None and base else None
        if metric in ("limit_up", "limit_down", "near_limit_up"):
            last, prev = _num(quote.get("last_price")), _num(quote.get("last_close"))
            limit = change_percent_limit(str(quote.get("htsc_code", "")))
            if last is None or not prev or limit is None:
                return None
            change = (last / prev - 1) * 100
            if metric == "limit_up":
                return 1.0 if change >= limit else 0.0
            if metric == "limit_down":
                return 1.0 if change <= -limit else 0.0
            return 1.0 if change >= limit - 0.5 else 0.0  # near_limit_up
        if metric in ("time_after", "time_before"):
            from datetime import datetime
            target = str((params or {}).get("time", "")).strip()
            if not target:
                return None
            now = datetime.now().strftime("%H:%M")
            if metric == "time_after":
                return 1.0 if now >= target else 0.0
            return 1.0 if now <= target else 0.0
    except Exception:
        return None
    return None


def collect_metrics(conditions: list[dict[str, Any]]) -> set[str]:
    """递归收集规则里所有叶子条件的 metric。"""
    out: set[str] = set()
    for c in conditions:
        if "conditions" in c:
            out |= collect_metrics(c.get("conditions", []))
        elif c.get("metric"):
            out.add(c["metric"])
    return out


def _apply_op(actual: float, op: str, expected: float) -> bool:
    if op == "gt":
        return actual > expected
    if op == "gte":
        return actual >= expected
    if op == "lt":
        return actual < expected
    if op == "lte":
        return actual <= expected
    if op == "eq":
        return abs(actual - expected) < 1e-9
    return False  # cross_up/cross_down 在指标里已处理，这里不适用


def eval_condition(quote: dict[str, Any], ctx: indicators.IndicatorContext | None, cond: dict[str, Any]) -> bool:
    """评估单个条件节点（叶子或嵌套组）。"""
    if "conditions" in cond:  # 嵌套组
        logic = cond.get("logic", "and")
        subs = cond.get("conditions", [])
        if not subs:
            return False
        results = [eval_condition(quote, ctx, c) for c in subs]
        return all(results) if logic == "and" else any(results)

    metric = cond.get("metric")
    op = cond.get("op")
    expected = cond.get("value")
    params = cond.get("params")

    actual = compute_metric(quote, metric, params)
    if actual is None and ctx is not None:
        actual = ctx.value(metric, params)
    if actual is None:
        return False  # 无法计算视为不触发，不误报
    return _apply_op(actual, op, float(expected))


def evaluate_rule(
    rule: dict[str, Any],
    db_path: Path | str | None = None,
    *,
    quotes: dict[str, dict[str, Any]] | None = None,
    history_cache: dict[str, indicators.IndicatorContext] | None = None,
    position_costs: dict[str, float] | None = None,
) -> dict:
    """评估整条规则。返回 {triggered, stock_code, snapshot, errors}。

    quotes：预加载的 {code: quote}；history_cache：可复用的 {code: IndicatorContext}，
    position_costs：{code: 持仓平均成本}（供 position_pnl_pct 指标）。
    均为 None 时内部现读。
    """
    ok, errors = validate_rule(rule)
    if not ok:
        return {"triggered": False, "stock_code": None, "snapshot": None, "errors": errors}

    code = rule.get("stock_code")
    if quotes is None:
        quotes = load_quotes(db_path)
    quote = quotes.get(code)
    if quote is None:
        return {"triggered": False, "stock_code": code, "snapshot": None,
                "errors": [f"行情缓存无 {code} 的当日报价"]}
    metrics = collect_metrics(rule.get("conditions", []))
    if "turnover" in metrics:
        cap = indicators.load_circulating_capital(code)
        if cap:
            quote = dict(quote)
            quote["circulating_capital"] = cap
    if position_costs and code in position_costs and position_costs[code] > 0:
        quote = dict(quote)
        quote["position_cost"] = position_costs[code]
    ctx = None
    if metrics - _DIRECT_METRICS:
        if history_cache is not None and code in history_cache:
            ctx = history_cache[code]
        else:
            hist = indicators.load_history(code)
            ctx = indicators.IndicatorContext(hist, quote)
            if history_cache is not None:
                history_cache[code] = ctx

    logic = rule.get("logic", "and")
    conds = rule.get("conditions", [])
    results = [eval_condition(quote, ctx, c) for c in conds]
    triggered = all(results) if logic == "and" else any(results)

    snapshot = {
        "htsc_code": code,
        "last_price": quote.get("last_price"),
        "last_close": quote.get("last_close"),
        "change_pct": compute_metric(quote, "change_pct"),
        "amount": quote.get("amount"),
        "position_pnl_pct": compute_metric(quote, "position_pnl_pct"),
    }
    return {"triggered": triggered, "stock_code": code, "snapshot": snapshot, "errors": []}


if __name__ == "__main__":
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    path = latest_cache_path()
    print(f"行情缓存: {path}")
    print(f"覆盖股票数: {len(load_quotes(path))}")

    demos = [
        ("000001.SZ 涨幅>0", {
            "stock": "000001.SZ", "stock_code": "000001.SZ", "logic": "and",
            "conditions": [{"metric": "change_pct", "op": "gt", "value": 0}],
            "action": "buy", "position_pct": 5, "valid_days": 1,
        }),
        ("000001.SZ 站上5日线", {
            "stock": "000001.SZ", "stock_code": "000001.SZ", "logic": "and",
            "conditions": [{"metric": "price_above_ma", "op": "eq", "value": 1, "params": {"n": 5}}],
            "action": "buy", "position_pct": 5, "valid_days": 1,
        }),
        ("000001.SZ MACD金叉", {
            "stock": "000001.SZ", "stock_code": "000001.SZ", "logic": "and",
            "conditions": [{"metric": "macd_golden_cross", "op": "eq", "value": 1}],
            "action": "buy", "position_pct": 5, "valid_days": 1,
        }),
    ]
    for name, rule in demos:
        r = evaluate_rule(rule, path)
        print(f"\n{name}:")
        print(json.dumps(r, ensure_ascii=False, indent=2))
