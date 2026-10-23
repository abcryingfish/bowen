# -*- coding: utf-8 -*-
"""DeepSeek 解析器：判断用户意图并处理（三态）。

- trade：明确交易指令 → 结构化规则（白名单硬校验）
- clarify：想交易但信息不足 → 返回澄清问题
- discuss：讨论/咨询（问建议、问看法）→ 返回分析回复

每次解析写入调试 log（jsonl）：D:/database/intraday_trade/ds_parse_log.jsonl
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import requests

from rule_schema import (
    ACTION_WHITELIST,
    METRIC_WHITELIST,
    OP_WHITELIST,
    resolve_stock,
    validate_rule,
)

DEEPSEEK_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/chat/completions")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")

LOG_PATH = Path(r"D:\database\intraday_trade\ds_parse_log.jsonl")


def _metric_whitelist_text() -> str:
    lines = []
    for mid, (desc, needs_params, param_spec) in sorted(METRIC_WHITELIST.items()):
        if needs_params:
            params = ", ".join(f"{k}={v}" for k, v in (param_spec or {}).items())
            lines.append(f"- {mid}: {desc}（params: {params}）")
        else:
            lines.append(f"- {mid}: {desc}")
    return "\n".join(lines)


SYSTEM_PROMPT = f"""你是股票盘中交易助手。用户每说一句话，你要先判断他的意图属于下面三种之一，
再按对应格式输出。只输出一个 JSON 对象，不要解释、前后缀或 markdown。

## 三种意图

1. trade —— 明确交易指令：有股票、买卖方向、触发条件（例如"安记食品涨幅超过10%就买入5%"）。
2. clarify —— 想交易但信息不足：缺股票、或缺买卖方向、或缺触发条件（例如只说"平安银行"）。
3. discuss —— 讨论/咨询：用户在问建议、问看法、聊思路，不是明确要下单（例如"贵州茅台现在怎么样""现在适合买吗""帮我分析一下白酒板块"）。

## 意图判断要点
- 出现"怎么样/该不该/怎么看/适合吗/帮我分析/你觉得/聊聊"等 → discuss。
- 明确有"买入/卖出/清仓/涨超X%就买/跌破X就卖"等可执行动作+条件 → trade。
- 有交易意图但信息不全 → clarify。

## 三种输出格式

### trade（支持单个或多个股票）
单个股票：
{{"status":"trade","stock":"股票中文名或6位代码","logic":"and 或 or",
 "conditions":[条件数组],"action":"buy/sell/add/reduce/clear",
 "position_pct":数字,"valid_days":数字,"raw_text":"用户原始指令"}}
（position_pct 可换成 amount(金额元) 或 shares(股数)）

多个股票（用户说"买A和B各200股"之类，一条指令涉及多只股票）：
{{"status":"trade","rules":[{{"stock":"招金黄金","logic":"and","conditions":[...],"action":"buy","shares":200,"valid_days":1,"raw_text":"用户原始指令"}},
 {{"stock":"贵州茅台","logic":"and","conditions":[...],"action":"buy","shares":200,"valid_days":1,"raw_text":"用户原始指令"}}]}}
rules 数组里每个元素是一条完整规则，字段同上；所有规则共用相同的动作和条件时也要逐条写全。

### clarify
{{"status":"clarify","questions":["问题1","问题2"]}}
questions 中文、简短、具体。

### discuss
{{"status":"discuss","reply":"你的分析和建议（中文、简洁、直接给结论和理由）"}}
discuss 时不要反问用户下单信息，只针对他的问题给分析建议。

## 条件节点（叶子）
{{"metric":"指标ID","op":"运算符","value":数值,"params":{{可选参数}}}}
嵌套组：{{"logic":"and/or","conditions":[子条件...]}}

## metric 白名单（trade 时只能用这些 ID）
{_metric_whitelist_text()}

## op 白名单
gt(>) gte(>=) lt(<) lte(<=) eq(==) cross_up(上穿) cross_down(下穿)

## trade 规则
1. 0/1 二值信号 value 只能是 0 或 1。
2. 涨跌幅、换手率、仓位用百分数数值（10 表示 10%）；金额用元（50000 表示 5 万）。
3. "大涨超过10%" → {{"metric":"change_pct","op":"gt","value":10}}
4. "买入5%仓位" → "action":"buy","position_pct":5；"清仓" → "action":"clear" 且仓位省略。
5. 多个条件用 logic 表达："A 且 B"=and，"A 或 B"=or。
6. 只说"买入"未提仓位 → position_pct=5；只说"卖出"未提数量 → action="clear"。
7. 用户说"立即买入/直接买/各买X股"（没提触发条件，就是马上成交）→ conditions 用恒真条件
   [{{"metric":"change_pct","op":"gt","value":-100}}]，表示立即触发。

## 示例
指令：安记食品大涨超过10%的时候考虑买入5%仓位
输出：{{"status":"trade","stock":"安记食品","logic":"and","conditions":[{{"metric":"change_pct","op":"gt","value":10}}],"action":"buy","position_pct":5,"valid_days":1,"raw_text":"安记食品大涨超过10%的时候考虑买入5%仓位"}}

指令：平安银行
输出：{{"status":"clarify","questions":["请问是买入还是卖出？","请问触发条件是什么（例如涨幅超过5%、跌破20日均线）？"]}}

指令：买入招金黄金和贵州茅台，各买200股
输出：{{"status":"trade","rules":[{{"stock":"招金黄金","logic":"and","conditions":[{{"metric":"change_pct","op":"gt","value":-100}}],"action":"buy","shares":200,"valid_days":1,"raw_text":"买入招金黄金和贵州茅台，各买200股"}},{{"stock":"贵州茅台","logic":"and","conditions":[{{"metric":"change_pct","op":"gt","value":-100}}],"action":"buy","shares":200,"valid_days":1,"raw_text":"买入招金黄金和贵州茅台，各买200股"}}]}}

指令：贵州茅台现在怎么样，适合买吗
输出：{{"status":"discuss","reply":"贵州茅台当前…（给出走势、位置、量能等分析和是否适合的建议，以及理由）"}}"""


def _log(entry: dict) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def call_deepseek(messages: list[dict]) -> dict:
    """调 DeepSeek，返回其输出的 dict（未校验）。"""
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("未设置环境变量 DEEPSEEK_API_KEY，无法调用 DeepSeek")
    resp = requests.post(
        DEEPSEEK_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": DEEPSEEK_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "stream": False,
        },
        timeout=90,
    )
    resp.raise_for_status()
    payload = resp.json()
    content = payload["choices"][0]["message"]["content"]
    return json.loads(content)


def _ensure_condition(rule: dict) -> dict:
    """立即买入/卖出（用户没提触发条件）→ 补恒真条件，表示立即触发。"""
    if not rule.get("conditions"):
        rule["conditions"] = [{"metric": "change_pct", "op": "gt", "value": -100}]
    return rule


def parse_instruction(instruction: str, history: list[dict] | None = None) -> dict:
    """解析一句话。返回：
      - trade：{ok, mode:"trade", rule, stock_code, errors}
      - clarify：{ok:False, mode:"clarify", need_clarification:True, questions}
      - discuss：{ok:False, mode:"discuss", is_discussion:True, reply}
    """
    result: dict = {
        "ok": False,
        "mode": "error",
        "need_clarification": False,
        "is_discussion": False,
        "instruction": instruction,
        "rule": None,
        "stock_code": None,
        "questions": [],
        "reply": None,
        "errors": [],
    }
    messages = list(history or []) + [{"role": "user", "content": instruction}]

    try:
        raw = call_deepseek(messages)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"DeepSeek 调用失败: {exc}")
        _log({"ts": _ts(), "instruction": instruction, "history": history, "error": str(exc)})
        return result

    _log({"ts": _ts(), "instruction": instruction, "history": history, "ds_raw": raw})

    if not isinstance(raw, dict):
        result["errors"].append(f"DeepSeek 输出不是 JSON 对象: {raw!r}")
        return result

    status = raw.get("status")

    # 讨论/咨询
    if status == "discuss":
        result["mode"] = "discuss"
        result["is_discussion"] = True
        result["reply"] = raw.get("reply") or ""
        return result

    # 信息不足 → 澄清
    if status == "clarify":
        result["mode"] = "clarify"
        result["need_clarification"] = True
        result["questions"] = raw.get("questions") or []
        if not result["questions"]:
            result["questions"] = ["请问还缺少哪些信息？"]
        return result

    # trade（默认，兼容 status 缺失）
    result["mode"] = "trade"
    raw_rules = raw.get("rules")
    if isinstance(raw_rules, list) and raw_rules:
        # 多股票：逐条校验
        parsed = []
        all_ok = True
        for r in raw_rules:
            _ensure_condition(r)
            ok, errs = validate_rule(r)
            code = resolve_stock(str(r.get("stock", "")))
            if code:
                r["stock_code"] = code
            elif ok:
                errs.append(f"标的 {r.get('stock')!r} 无法解析为唯一代码")
            item_ok = ok and bool(code) and not errs
            parsed.append({"rule": r, "stock_code": code, "ok": item_ok, "errors": errs})
            all_ok = all_ok and item_ok
        result["rules"] = parsed
        result["ok"] = all_ok
        if not all_ok:
            result["errors"] = ["部分规则解析失败，请逐个检查"]
        return result

    # 单股票
    _ensure_condition(raw)
    ok, errors = validate_rule(raw)
    code = resolve_stock(str(raw.get("stock", "")))
    if code:
        raw["stock_code"] = code
    elif ok:
        errors.append(f"标的 {raw.get('stock')!r} 无法解析为唯一代码")

    result["rule"] = raw
    result["errors"] = errors
    result["stock_code"] = code
    result["ok"] = ok and bool(code) and not errors
    return result


def _ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


def main() -> int:
    if len(sys.argv) > 1:
        instruction = " ".join(sys.argv[1:])
    else:
        instruction = input("请输入: ").strip()
    if not instruction:
        print("输入为空")
        return 1
    result = parse_instruction(instruction)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
