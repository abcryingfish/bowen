# -*- coding: utf-8 -*-
"""trade_store 与 TradeEngine 单元测试（用临时库，不碰生产数据）。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 测试模式：忽略交易时段限制，让 poll_once 能触发
os.environ["TRADE_TEST_MODE"] = "1"

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rule_engine
from trade_service import TradeEngine
from trade_store import TradeStore


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


tmpdir = Path(tempfile.mkdtemp())
db = tmpdir / "trade_test.db"
store = TradeStore(db)

# ---- 规则增删改查 ----
rule = {
    "stock": "000001.SZ", "stock_code": "000001.SZ",
    "logic": "and",
    "conditions": [{"metric": "change_pct", "op": "gt", "value": 0}],
    "action": "buy", "position_pct": 5, "valid_days": 1,
}
rid = store.add_rule("平安银行涨幅大于0时买入5%", rule)
check("add_rule 返回 id", bool(rid))
rules = store.list_rules()
check("list_rules 有1条", len(rules) == 1)
check("rule_json 还原", rules[0]["rule"]["action"] == "buy")

check("set_rule_status paused", store.set_rule_status(rid, "paused") is True)
check("paused 后 enabled 列表为空", len(store.list_rules(status="enabled")) == 0)
check("set_rule_status enabled", store.set_rule_status(rid, "enabled") is True)

# ---- 触发 / 聊天 ----
store.mark_rule_triggered(rid)
check("get_triggered_day 有值", store.get_triggered_day(rid) is not None)

alert_id = store.add_alert({"id": rid, "stock_code": "000001.SZ", "stock_name": "平安银行",
                            "action": "buy", "position": "5%"},
                           {"last_price": 11.73, "change_pct": 1.21})
check("add_alert 返回 id", bool(alert_id))
check("pending 列表有1条", len(store.list_alerts(status="pending")) == 1)
check("resolve_alert confirmed", store.resolve_alert(alert_id, "confirmed") is True)
check("resolve 后 pending 为空", len(store.list_alerts(status="pending")) == 0)

store.add_chat("user", "已确认买入5%")
store.add_chat("system", "测试触发")
check("chat 有记录", len(store.list_chat()) >= 3)

check("delete_rule", store.delete_rule(rid) is True)
check("删除后无规则", len(store.list_rules()) == 0)

# ---- TradeEngine.poll_once（mock 行情）----
rule2 = dict(rule)
rid2 = store.add_rule("平安银行涨幅大于0时买入5%", rule2)
engine = TradeEngine(store)
QUOTE = {"htsc_code": "000001.SZ", "last_price": 11.73, "open": 11.6, "high": 11.9,
         "low": 11.58, "last_close": 11.59, "amount": 1e9, "volume": 1e8}
rule_engine.load_quotes = lambda db_path=None: {"000001.SZ": QUOTE}
engine.poll_once()
check("poll_once 触发生成 alert", len(store.list_alerts(status="pending")) == 1, str(store.list_alerts()))
check("poll_once 触发写 chat", len(store.list_chat()) >= 4)
# 当日去重：再 poll 一次不应重复触发
engine.poll_once()
check("当日去重不重复触发", len(store.list_alerts(status="pending")) == 1)

store.close()

# ---- 持仓维护 ----
store2 = TradeStore(tmpdir / "pos_test.db")
store2.record_trade("600519.SH", "buy", 500, 1000.0)
store2.record_trade("600519.SH", "buy", 300, 1100.0)
pos = store2.get_position("600519.SH")
check("买入后持仓 800 股", pos is not None and pos["shares"] == 800, str(pos))
expected_cost = (500 * 1000 + 300 * 1100) / 800
check("加仓后平均成本正确", pos is not None and abs(pos["avg_cost"] - expected_cost) < 1e-6, str(pos))

store2.record_trade("600519.SH", "sell", 300, 1200.0)
pos = store2.get_position("600519.SH")
check("卖出后持仓 500 股", pos is not None and pos["shares"] == 500, str(pos))
check("卖出后成本不变", pos is not None and abs(pos["avg_cost"] - expected_cost) < 1e-6)

store2.record_trade("600519.SH", "sell", 500, 1200.0)
check("清仓后持仓为空", store2.get_position("600519.SH") is None)
check("成交记录 4 笔", len(store2.list_trades()) == 4)
check("持仓列表为空", len(store2.list_positions()) == 0)
store2.close()

print("\ntrade_store / TradeEngine 单元测试全部通过。")
