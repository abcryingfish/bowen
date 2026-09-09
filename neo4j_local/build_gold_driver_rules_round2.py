# -*- coding: utf-8 -*-
"""build_gold_driver_rules_round2.py — 黄金 第2轮扩展 Driver 写入(仅新增,不动已有)。
新增 3 个 Driver(all -> gold_price): ETF/实物投资资金流, 实物消费需求(金饰), 黄金供给(矿产+回收)。
使用: neone4j_password env; --apply 写库(否则 dry-run)。MERGE 幂等; 不删不overwrite已有实体。
"""
import os
import sys
from neo4j import GraphDatabase
PW = os.environ.get("NEO4J_PASSWORD")
if not PW:
    sys.exit("NEO4J_PASSWORD unset")
APPLY = "--apply" in sys.argv
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

GOLD_PRICE = "driver:industry:gold_price"

SOURCES = {
 "wgc_etf_20260709": "WGC(discoveryalert) Gold ETF Flows Stay Positive H1 2026: 实物持仓+18t至4047吨/AUM$5260亿-6%/6月净流出$89亿 https://discoveryalert.com/gold-etf-flows-tonnage-aum-h1-2026-trends/ 2026-07-09",
 "cnfin_wgc_china_20260730": "新华财经(cnfin,引WGC) 2026年二季度及上半年中国黄金市场回顾: Q2总需求155吨-41%/H1 518吨-7%>十年均值476吨 https://www.cnfin.com/dz-lb/detail/20260730/4448308_1.html 2026-07-30",
 "nationpress_india_q2_2026": "NationPress/Rediff India Q2 2026 黄金需求-6%(实物),值+50%受关税影响 (引WGC India Focus) https://www.nationpress.com/business/india-gold-demand-drops-6percent-in-q2-2026",
 "wgc_supply_20260316": "WGC 新浪财经 黄金供应会枯竭吗? 2025金矿产量3672吨+1%创新高趋平;2026多数矿企预期减产;回收金价格敏感缓冲;地壳/储量 https://finance.sina.cn/futuremarket/qszx/2026-03-16/detail-inhrequs9891996.d.html 2026-03-16",
}

NEW_DRIVERS = [
 dict(gid="driver:industry:gold_etf_investment",
      label="黄金ETF与实物投资资金流", kind="industry",
      dchange="投资资金净流入→利多;高金价回调吸引实物增持",
      mechanism="全球实物黄金ETF持仓H1净+18吨至4047吨、AUM$5260亿;2026-06单月净流出$89亿但吨数仍净增——价格修正与实物增持背离,显示投资需求结构面韧性,回调被承接",
      ev="mainstream_consensus", srcs=[SOURCES["wgc_etf_20260709"]]),
 dict(gid="driver:industry:gold_jewelry_demand",
      label="实物消费需求(金饰/金条,中国+印度)", kind="industry",
      dchange="高金价压制金饰消费→短期利空/负反馈",
      mechanism="金饰对价格高敏感:中国2026Q2总需求155吨-41%(2022以来最弱Q2)、H1 518吨-7%仍高于十年均值476吨;印度Q2实物-6%但价值+50%(关税) ——金价急涨后消费端观望/缩量,给金价与板块带来需求侧负反馈",
      ev="mainstream_consensus", srcs=[SOURCES["cnfin_wgc_china_20260730"], SOURCES["nationpress_india_q2_2026"]]),
 dict(gid="driver:industry:gold_supply",
      label="黄金供给(矿产金刚性上限+回收金缓冲)", kind="industry",
      dchange="矿产增量有限(供成瘾);回收金随价释放",
      mechanism="2025全球金矿产量3672吨+1%创历史新高但趋平;2026多数矿企预期下滑(地缘/环评/capex致新矿开发难);地上存量~22万吨一回收金金价敏感可作为缓冲;供给每~25吨≈金价±1%——供给增量有限是对价格的中性偏顺风而非掣肘",
      ev="mainstream_consensus", srcs=[SOURCES["wgc_supply_20260316"]]),
]

# 传导: 这三个直接放入金价定价,再经 gold_price 已连到板块/个股。
DRIVES_INTO = [x["gid"] for x in NEW_DRIVERS]  # each -> gold_price

def _w(s, cql, p):
    if APPLY:
        s.run(cql, **p)
    return cql, p

print("MODE:", "APPLY" if APPLY else "DRY-RUN")
with d.session() as s:
    for k in ["Sector", "Driver", "Stock"]:
        print(f"count {k} before:",
              s.run(f"MATCH (n:{k}) RETURN count(n) AS c").single()["c"])
    for x in NEW_DRIVERS:
        _w(s, """
            MERGE (n:GraphNode:Driver {graph_id:$gid})
            ON CREATE SET n.driver_kind=$kind
            SET n.driver_label=$label, n.driver_kind=$kind,
                n.direction_of_change=$dchange, n.mechanism_text=$mechanism,
                n.evidence_level=$ev, n.source_refs=$srcs,
                n.retrieved_at='2026-09-03', n.status='active'
            """, dict(gid=x["gid"], label=x["label"], kind=x["kind"],
                      dchange=x["dchange"], mechanism=x["mechanism"], ev=x["ev"], srcs=x["srcs"]))
        print("  +Driver", x["gid"], "|", x["ev"])
    for a in DRIVES_INTO:
        rid = f"{a}_DRIVES_{GOLD_PRICE}"
        _w(s, """
            MATCH (x {graph_id:$a}), (y {graph_id:$b})
            MERGE (x)-[r:DRIVES {relationship_id:$rid}]->(y)
            ON CREATE SET r.kind='causal_rule', r.relation_status='inferred', r.direction='前因--后果'
            SET r.direction='前因--后果', r.kind='causal_rule', r.relation_status='inferred'
            """, {"a": a, "b": GOLD_PRICE, "rid": rid})
        print("  +DRIVES", a, "->", GOLD_PRICE)
print("DONE mode=", "APPLY" if APPLY else "DRY-RUN(--apply 写库)")
d.close()
