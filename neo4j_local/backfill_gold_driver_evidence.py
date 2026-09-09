# -*- coding: utf-8 -*-
"""Backfill verification_status 到黄金 Driver, 使与新证据规范一致。--apply 写库。"""
import os, sys
from neo4j import GraphDatabase
PW = os.environ.get("NEO4J_PASSWORD")
if not PW: sys.exit("NEO4J_PASSWORD unset")
APPLY = "--apply" in sys.argv
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

# evidence_level 已在库; 这里补 verification_status + 规整 evidence_level 枚举
# 原库 gold driver evidence_level: mainstream_consensus(10) 与 logical_derivation(geopolitics)。
# 按新规范统一 evidence_level 语义 + verification_status。
MAP = {
 # gid: (evidence_level, verification_status)
 "driver:industry:gold_price":            ("L1", "posthoc_confirmed"),
 "driver:macro:cb_gold_buying":           ("L1", "posthoc_confirmed"),
 "driver:macro:fed_rate_path":            ("L1", "posthoc_confirmed"),
 "driver:macro:usd_index":                ("L1", "posthoc_confirmed"),
 "driver:macro:real_rate":                ("L1", "posthoc_confirmed"),
 "driver:macro:geopolitics":              ("L3", "posthoc_pending"),   # 地缘避险:推理+互证,但避险买盘事后难定量坐实
 "driver:macro:de_dollarization":         ("L1", "posthoc_confirmed"),
 "driver:industry:miner_profit_leverage": ("L1", "posthoc_confirmed"),
 "driver:industry:gold_etf_investment":   ("L1", "posthoc_confirmed"),
 "driver:industry:gold_jewelry_demand":   ("L1", "posthoc_confirmed"),
 "driver:industry:gold_supply":           ("L1", "posthoc_confirmed"),
}
with d.session() as s:
    for gid, (el, vs) in MAP.items():
        if APPLY:
            s.run("MATCH (n {graph_id:$g}) SET n.evidence_level=$el, n.verification_status=$vs", g=gid, el=el, vs=vs)
        else:
            print("  [dry]", gid, "->", el, "/", vs)
print("DONE mode=", "APPLY" if APPLY else "DRY-RUN")
d.close()
