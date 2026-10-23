# -*- coding: utf-8 -*-
"""order_executor 纯逻辑与模拟执行器单元测试。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from order_executor import (
    SimulatedExecutor,
    change_percent_limit,
    compute_shares,
    is_limit_hit,
    round_lot,
)


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


# ---- round_lot ----
check("round_lot 100.9→100", round_lot(100.9) == 100)
check("round_lot 250→200", round_lot(250) == 200)
check("round_lot 99→0", round_lot(99) == 0)
check("round_lot 500→500", round_lot(500) == 500)

# ---- 涨跌停阈值 ----
check("主板 9.5%", change_percent_limit("600519.SH") == 9.5)
check("深主板 9.5%", change_percent_limit("000001.SZ") == 9.5)
check("创业板 19.5%", change_percent_limit("300750.SZ") == 19.5)
check("科创板 19.5%", change_percent_limit("688981.SH") == 19.5)
check("北交所 None", change_percent_limit("920001.BJ") is None)
check("is_limit_hit 涨停", is_limit_hit("600519.SH", 10.0) is True)
check("is_limit_hit 未触及", is_limit_hit("600519.SH", 5.0) is False)
check("is_limit_hit 跌停", is_limit_hit("300750.SZ", -20.0) is True)

# ---- 股数换算 ----
check("shares 直通", compute_shares({"shares": 300}, 10.0) == 300)
check("shares 取整", compute_shares({"shares": 350}, 10.0) == 300)
check("amount 换算", compute_shares({"amount": 50000}, 10.0) == 5000)
check("position_pct 换算", compute_shares({"position_pct": 5}, 10.0, total_asset=1000000) == 5000)
check("position_pct 无资产", compute_shares({"position_pct": 5}, 10.0, total_asset=None) == 0)
check("空仓位", compute_shares(None, 10.0) == 0)
check("价格<=0", compute_shares({"shares": 100}, 0.0) == 0)

# ---- 模拟执行器 ----
ex = SimulatedExecutor()
check("模拟执行器可用", ex.is_available() is True)
res = ex.place_order("600519.SH", "buy", {"position_pct": 5},
                    {"last_price": 1288.0, "change_pct": 1.98}, total_asset=1000000)
check("模拟下单 ok", res["ok"] is True, str(res))
check("模拟下单标记 simulated", res["simulated"] is True)
check("模拟下单股数", res["shares"] == round_lot(1000000 * 0.05 / 1288.0), str(res))

print("\norder_executor 单元测试全部通过。")
