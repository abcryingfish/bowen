# -*- coding: utf-8 -*-
"""rule_schema 与 ds_parser 的离线验证（不依赖 DeepSeek key）。

用 mock 掉 call_deepseek，验证「自然语言 → 规则 JSON → 硬校验 → 代码解析」整条链路。
运行：.venv\\Scripts\\python.exe 实盘环境\\盘中交易\\test_rule_schema.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ds_parser
import rule_schema
from rule_schema import resolve_stock, validate_rule


def check(name: str, cond: bool, detail: str = "") -> None:
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


# ---- 1. 中文名 / 拼音 / 代码 → htsc_code ----
check("代码直通", resolve_stock("000001.SZ") == "000001.SZ")
check("代码小写归一", resolve_stock("000001.sz") == "000001.SZ")
check("拼音首字母解析", resolve_stock("PAYH") == "000001.SZ", resolve_stock("PAYH") or "None")
check("中文名解析", resolve_stock("平安银行") == "000001.SZ", resolve_stock("平安银行") or "None")
check("简称子串解析", resolve_stock("茅台") == "600519.SH", resolve_stock("茅台") or "None")
check("带空格名称解析", resolve_stock("贵州 茅台") == "600519.SH", resolve_stock("贵州 茅台") or "None")
check("未知标的返回 None", resolve_stock("不存在的股票名XYZ") is None)

# ---- 2. 规则校验：正确规则 ----
ok_rule = {
    "stock": "000001.SZ",
    "logic": "and",
    "conditions": [{"metric": "change_pct", "op": "gt", "value": 10}],
    "action": "buy",
    "position_pct": 5,
    "valid_days": 1,
}
ok, errs = validate_rule(ok_rule)
check("正确规则通过", ok, str(errs))

# ---- 3. 规则校验：各种错误 ----
ok, errs = validate_rule({**ok_rule, "conditions": [{"metric": "不存在的指标", "op": "gt", "value": 1}]})
check("未知 metric 拒绝", not ok)

ok, errs = validate_rule({**ok_rule, "conditions": [{"metric": "change_pct", "op": "??", "value": 1}]})
check("未知 op 拒绝", not ok)

ok, errs = validate_rule({**ok_rule, "conditions": [{"metric": "limit_up", "op": "eq", "value": 3}]})
check("二值信号 value 非 0/1 拒绝", not ok)

ok, errs = validate_rule({**ok_rule, "position_pct": 150})
check("仓位 >100% 拒绝", not ok)

bad_pos = {k: v for k, v in ok_rule.items() if k != "position_pct"}
bad_pos["amount"] = 50000
bad_pos["shares"] = 500
ok, errs = validate_rule(bad_pos)
check("仓位字段多个拒绝", not ok)

ok, errs = validate_rule({**ok_rule, "valid_days": 0})
check("valid_days<1 拒绝", not ok)

ok, errs = validate_rule({**ok_rule, "action": "hold"})
check("未知 action 拒绝", not ok)

# ---- 4. 嵌套条件（复杂规则）----
nested_rule = {
    "stock": "000001.SZ",
    "logic": "and",
    "conditions": [
        {"metric": "macd_golden_cross", "op": "eq", "value": 1},
        {
            "logic": "or",
            "conditions": [
                {"metric": "change_pct", "op": "gt", "value": 9},
                {"metric": "near_limit_up", "op": "eq", "value": 1},
            ],
        },
    ],
    "action": "buy",
    "position_pct": 5,
    "valid_days": 1,
}
ok, errs = validate_rule(nested_rule)
check("嵌套 and/or 规则通过", ok, str(errs))

# ---- 5. 带参数 metric ----
param_rule = {
    "stock": "000001.SZ",
    "logic": "and",
    "conditions": [
        {"metric": "new_high_n", "op": "eq", "value": 1, "params": {"n": 20}},
    ],
    "action": "buy",
    "position_pct": 3,
    "valid_days": 1,
}
ok, errs = validate_rule(param_rule)
check("带参数 metric 通过", ok, str(errs))

ok, errs = validate_rule({
    **param_rule,
    "conditions": [{"metric": "new_high_n", "op": "eq", "value": 1}],  # 缺 params
})
check("缺参数 metric 拒绝", not ok)

# ---- 6. 完整解析链路（mock DeepSeek）----
def fake_call(instruction: str) -> dict:
    return {
        "stock": "安记食品",
        "logic": "and",
        "conditions": [{"metric": "change_pct", "op": "gt", "value": 10}],
        "action": "buy",
        "position_pct": 5,
        "valid_days": 1,
        "raw_text": instruction,
    }


ds_parser.call_deepseek = fake_call
result = ds_parser.parse_instruction("安记食品大涨超过10%的时候考虑买入5%仓位")
check("parse_instruction 链路跑通", result["ok"], str(result["errors"]))
check("parse 后带 stock_code", result["stock_code"] == "603696.SH", result["stock_code"] or "None")

print("\n全部离线验证通过。真实 DeepSeek 调用需设置 DEEPSEEK_API_KEY 后运行 ds_parser.py。")
