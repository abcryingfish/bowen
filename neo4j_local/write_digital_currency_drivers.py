# -*- coding: utf-8 -*-
"""
数字货币 (885866.THS) 因果驱动规则写入脚本 — DRIVES 多跳 + IMPACTS 落板块
--dry-run: 只打印不写入；--apply: 确认后写入。
"""
import os, sys
from neo4j import GraphDatabase

PW = os.environ["NEO4J_PASSWORD"]
APPLY = "--apply" in sys.argv
DRY = not APPLY
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

SECTOR_GID = "sector:ths:885866_ths"
RETRIEVED_AT = "2026-09-04"

# ── Driver 节点 ──
drivers = [
    dict(gid="driver:policy:digital_yuan_2.0", label="数字人民币2.0体系落地（新框架+计息+智能合约）", kind="policy",
         direction="利多", mechanism="2026年起新一代数字人民币计量框架、管理体系实施，钱包余额计息并加载智能合约，从支付工具升级为M1层次货币，驱动全生态扩容。",
         level="mainstream_consensus", sources="央行陆磊(20251229);计息+智能合约报告(20260116);人民网升级(20260101);东吴证券新方案(20260105);21经济评论(20260110)"),
    dict(gid="driver:policy:digital_yuan_expansion", label="运营机构扩容22→30家+试点扩围+场景推广", kind="policy",
         direction="利多", mechanism="数字人民币运营机构扩容至30家，试点从区域走向全国推广，多场景应用创新被国家发改委全国推广，生态基础扩大。",
         level="mainstream_consensus", sources="央行新增8家银行(2026);发改委深圳推广(202606);移动支付网试点统计(202604);多地成绩单江苏领跑(20260128)"),
    dict(gid="driver:macro:digital_yuan_m1", label="数字人民币M1化、钱包计息改变货币层次", kind="macro",
         direction="利多", mechanism="钱包余额从2026-01-01起计付利息并纳入M1统计，数字人民币从M0补充升级为可计息货币资产，提升持有意愿与生态规模。",
         level="logical_derivation", sources="数字金融专题五问五答;M1化开始计息(20251128);稳步发展数字人民币层次优化(20251105)"),
    dict(gid="driver:industry:digital_yuan_hardware", label="硬件钱包/受理终端改造需求放量", kind="industry_supply",
         direction="利多", mechanism="数币受理要求存量POS/ATM/自助终端改造并新增硬件钱包（卡式、可穿戴），驱动支付终端与安全芯片厂商订单。",
         level="mainstream_consensus", sources="广电运通全栈能力(202605);广发证券全链条研报;国泰海通加速发展"),
    dict(gid="driver:industry:bank_it_renovation", label="银行IT系统改造升级需求", kind="industry_demand",
         direction="利多", mechanism="运营机构扩容与2.0体系要求每家银行建设核心系统、钱包管理、智能合约平台，驱动银行IT服务商订单增长。",
         level="mainstream_consensus", sources="软件服务数币运营扩容研报;银行IT压舱石(20260420);东吴证券新方案;银行数币2.0时代启幕"),
    dict(gid="driver:industry:cross_border_payment", label="跨境支付场景拓展（mBridge出海）", kind="industry_demand",
         direction="利多", mechanism="多边央行数字货币桥(mBridge)进入应用提速期，人民币跨境支付效率提升，跨境支付与金融IT服务商受益。",
         level="mainstream_consensus", sources="新华网借桥出海(20260814);国有大行跨境创新;建行首笔FT跨境支付"),
    dict(gid="driver:tech:smart_contract", label="智能合约可编程性赋能产业支付", kind="technology",
         direction="利多", mechanism="智能合约按条件自动划付，适配政府补贴、供应链金融、预付监管等场景，拓宽数字人民币应用边界并新增平台建设需求。",
         level="logical_derivation", sources="计息+智能合约(20260116);数币2.0智能经济(20260313)"),
    dict(gid="driver:industry:adoption_pace_risk", label="推广节奏慢于预期/商业可持续性挑战", kind="sentiment",
         direction="利空", mechanism="用户使用黏性不足（工资到账即转出）、商户改造意愿受成本收益不确定影响，商业可持续模式未成，短期业绩贡献有限。",
         level="tentative", sources="杨涛厘清挑战;财经封面全球博弈;楚天龙收入占比不足5%"),
]

# ── DRIVES 多跳（前因→后果）──
drives = [
    ("driver:policy:digital_yuan_2.0", "driver:macro:digital_yuan_m1"),
    ("driver:policy:digital_yuan_2.0", "driver:policy:digital_yuan_expansion"),
    ("driver:policy:digital_yuan_2.0", "driver:tech:smart_contract"),
    ("driver:macro:digital_yuan_m1", "driver:industry:bank_it_renovation"),
    ("driver:policy:digital_yuan_expansion", "driver:industry:bank_it_renovation"),
    ("driver:policy:digital_yuan_expansion", "driver:industry:digital_yuan_hardware"),
    ("driver:policy:digital_yuan_expansion", "driver:industry:cross_border_payment"),
    ("driver:tech:smart_contract", "driver:industry:bank_it_renovation"),
    ("driver:tech:smart_contract", "driver:industry:cross_border_payment"),
]

# ── IMPACTS 落到板块（末端资产层）──
impacts = [
    ("driver:policy:digital_yuan_2.0", "利多", "强", "即时"),
    ("driver:policy:digital_yuan_expansion", "利多", "强", "数日"),
    ("driver:macro:digital_yuan_m1", "利多", "中", "数周"),
    ("driver:industry:digital_yuan_hardware", "利多", "中", "数周"),
    ("driver:industry:bank_it_renovation", "利多", "中", "数周"),
    ("driver:industry:cross_border_payment", "利多", "中", "数月"),
    ("driver:tech:smart_contract", "利多", "中", "数月"),
    ("driver:industry:adoption_pace_risk", "利空", "弱", "数周"),
]

def node_params(drv):
    return {
        "gid": drv["gid"], "label": drv["label"], "kind": drv["kind"],
        "direction": drv["direction"], "mechanism": drv["mechanism"],
        "level": drv["level"], "sources": drv["sources"], "retrieved_at": RETRIEVED_AT,
    }

def main():
    if DRY:
        print("=== DRY-RUN：仅打印，不写入 ===\n")
    with d.session() as s:
        for drv in drivers:
            p = node_params(drv)
            if DRY:
                print(f"[DRY] MERGE Driver {drv['gid']} | {drv['label']}")
            else:
                s.run("""
                    MERGE (d:Driver:GraphNode {graph_id: $gid})
                    ON CREATE SET d.driver_label=$label, d.driver_kind=$kind,
                        d.direction_of_change=$direction, d.mechanism_text=$mechanism,
                        d.evidence_level=$level, d.source_refs=$sources,
                        d.retrieved_at=$retrieved_at, d.status='active'
                    ON MATCH SET d.driver_label=$label, d.driver_kind=$kind,
                        d.direction_of_change=$direction, d.mechanism_text=$mechanism,
                        d.evidence_level=$level, d.source_refs=$sources,
                        d.retrieved_at=$retrieved_at, d.status='active'
                """, **p)

        for src, tgt in drives:
            if DRY:
                print(f"[DRY] MERGE ({src})-[:DRIVES]->({tgt})")
            else:
                s.run("""
                    MATCH (a:Driver {graph_id: $src}), (b:Driver {graph_id: $tgt})
                    MERGE (a)-[r:DRIVES]->(b)
                    ON CREATE SET r.relationship_id=$src+'_DRIVES_'+$tgt,
                        r.relationship_type='DRIVES', r.kind='causal_rule',
                        r.relation_status='inferred', r.retrieved_at=$ra
                """, src=src, tgt=tgt, ra=RETRIEVED_AT)

        for gid, direction, magnitude, lag in impacts:
            logic = next(x["mechanism"] for x in drivers if x["gid"] == gid)
            sources = next(x["sources"] for x in drivers if x["gid"] == gid)
            if DRY:
                print(f"[DRY] MERGE ({gid})-[:IMPACTS {direction}/{magnitude}]->({SECTOR_GID})")
            else:
                s.run("""
                    MATCH (d:Driver {graph_id: $dgid})
                    MATCH (sec:Sector {graph_id: $sgid})
                    MERGE (d)-[r:IMPACTS]->(sec)
                    ON CREATE SET r.relationship_id=$dgid+'_IMPACTS_'+$sgid,
                        r.relationship_type='IMPACTS', r.kind='causal_rule',
                        r.direction=$direction, r.magnitude=$magnitude, r.lag=$lag,
                        r.logic=$logic, r.source_refs=$sources,
                        r.relation_status='inferred', r.retrieved_at=$ra
                    ON MATCH SET r.direction=$direction, r.magnitude=$magnitude, r.lag=$lag,
                        r.logic=$logic, r.source_refs=$sources,
                        r.relation_status='inferred', r.retrieved_at=$ra
                """, dgid=gid, sgid=SECTOR_GID, direction=direction, magnitude=magnitude,
                     lag=lag, logic=logic, sources=sources, ra=RETRIEVED_AT)

        if not DRY:
            n = s.run("MATCH (d:Driver) WHERE d.graph_id STARTS WITH 'driver:' AND d.retrieved_at=$ra RETURN count(d) AS c", ra=RETRIEVED_AT).single()["c"]
            r1 = s.run("MATCH (:Driver)-[r:DRIVES]->(:Driver) WHERE r.retrieved_at=$ra RETURN count(r) AS c", ra=RETRIEVED_AT).single()["c"]
            r2 = s.run("MATCH (:Driver)-[r:IMPACTS]->(:Sector {graph_id:$sgid}) RETURN count(r) AS c", sgid=SECTOR_GID).single()["c"]
            print(f"\n写入完成：本轮新增/更新 Driver={n} DRIVES={r1} IMPACTS(该板块)={r2}")

if __name__ == "__main__":
    main()
    if DRY:
        print("\n=== 加 --apply 执行实际写入 ===")
    d.close()
