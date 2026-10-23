# -*- coding: utf-8 -*-
"""rule_engine 单元测试（用 mock quote，不依赖真实行情缓存）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rule_engine import _apply_op, compute_metric, eval_condition, evaluate_rule


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


QUOTE = {
    "htsc_code": "000001.SZ",
    "last_price": 11.73,
    "open": 11.60,
    "high": 11.90,
    "low": 11.58,
    "last_close": 11.59,
    "amount": 1243459800.0,
    "volume": 105000000,
    "ask_price": 11.74,
    "bid_price": 11.73,
}

# ---- compute_metric（直接指标）----
check("price", compute_metric(QUOTE, "price") == 11.73)
check("change_pct", abs(compute_metric(QUOTE, "change_pct") - 1.20794) < 0.001,
      str(compute_metric(QUOTE, "change_pct")))
check("open_change_pct", abs(compute_metric(QUOTE, "open_change_pct") - (11.60 / 11.59 - 1) * 100) < 1e-9)
check("amount", compute_metric(QUOTE, "amount") == 1243459800.0)
check("position_pnl_pct 计算",
      abs(compute_metric({**QUOTE, "position_cost": 10.0}, "position_pnl_pct") - (11.73 / 10.0 - 1) * 100) < 0.01)
check("无持仓成本 position_pnl_pct 返回 None", compute_metric(QUOTE, "position_pnl_pct") is None)
check("需历史的指标在 compute_metric 返回 None", compute_metric(QUOTE, "ma_golden_cross") is None)
check("last_close=0 时 change_pct 为 None",
      compute_metric({**QUOTE, "last_close": 0}, "change_pct") is None)

# ---- _apply_op ----
check("gt", _apply_op(1.21, "gt", 1.0) is True)
check("gte 边界", _apply_op(1.0, "gte", 1.0) is True)
check("lt", _apply_op(0.5, "lt", 1.0) is True)
check("lte 边界", _apply_op(1.0, "lte", 1.0) is True)
check("eq", _apply_op(1.0, "eq", 1.0) is True)
check("eq 不相等", _apply_op(1.1, "eq", 1.0) is False)

# ---- eval_condition（直接指标，ctx=None）----
check("叶子条件", eval_condition(QUOTE, None, {"metric": "change_pct", "op": "gt", "value": 0}) is True)
check("叶子不满足", eval_condition(QUOTE, None, {"metric": "change_pct", "op": "gt", "value": 5}) is False)
check("嵌套 and 满足", eval_condition(QUOTE, None, {
    "logic": "and", "conditions": [
        {"metric": "change_pct", "op": "gt", "value": 0},
        {"metric": "amount", "op": "gt", "value": 1000000},
    ]}) is True)
check("嵌套 and 不满足", eval_condition(QUOTE, None, {
    "logic": "and", "conditions": [
        {"metric": "change_pct", "op": "gt", "value": 0},
        {"metric": "change_pct", "op": "gt", "value": 5},
    ]}) is False)
check("嵌套 or 满足", eval_condition(QUOTE, None, {
    "logic": "or", "conditions": [
        {"metric": "change_pct", "op": "gt", "value": 5},
        {"metric": "change_pct", "op": "gt", "value": 0},
    ]}) is True)
check("无 ctx 时历史指标不触发",
      eval_condition(QUOTE, None, {"metric": "ma_golden_cross", "op": "eq", "value": 1}) is False)

# ---- evaluate_rule（mock load_quotes）----
import rule_engine
rule_engine.load_quotes = lambda db_path=None: {"000001.SZ": QUOTE}
rule = {
    "stock": "000001.SZ", "stock_code": "000001.SZ",
    "logic": "and",
    "conditions": [{"metric": "change_pct", "op": "gt", "value": 0}],
    "action": "buy", "position_pct": 5, "valid_days": 1,
}
res = rule_engine.evaluate_rule(rule)
check("evaluate_rule 触发", res["triggered"] is True, str(res))
check("evaluate_rule 带 snapshot", res["snapshot"]["change_pct"] is not None)

res = rule_engine.evaluate_rule({**rule, "conditions": [{"metric": "change_pct", "op": "gt", "value": 5}]})
check("evaluate_rule 不触发", res["triggered"] is False)

print("\nrule_engine 单元测试全部通过。")
