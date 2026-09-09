# -*- coding: utf-8 -*-
"""
白酒概念 (885525.THS) 因果驱动规则写入脚本 — DRIVES 多跳 + IMPACTS 落板块
--dry-run: 只打印不写入；--apply: 确认后写入。
"""
import os, sys
from neo4j import GraphDatabase

PW = os.environ["NEO4J_PASSWORD"]
APPLY = "--apply" in sys.argv
DRY = not APPLY
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

SECTOR_GID = "sector:ths:885525_ths"
RETRIEVED_AT = "2026-09-04"

drivers = [
    dict(gid="driver:macro:consumption_recovery", label="消费复苏与内需政策提振", kind="macro",
         direction="利多", mechanism="国内消费刺激与内需政策推进，居民消费信心回升，商务与宴席需求改善，为白酒需求端提供顺周期支撑。",
         level="mainstream_consensus", sources="国金食饮年度策略;食品饮料中期策略(2026);白酒2026中报总结;招商证券调整中后期"),
    dict(gid="driver:industry:baijiu_inventory_cycle", label="白酒库存周期出清（渠道去化接近尾声）", kind="industry_supply",
         direction="利多", mechanism="白酒行业2024-2026持续去库存，渠道库存下半年有望完成去化，报表加速出清后供需拐点渐现。",
         level="mainstream_consensus", sources="白酒2026中报总结报表加速出清;渠道库存下半年去化;白酒Q2深度出清;华创Q2筑底"),
    dict(gid="driver:industry:baijiu_price_stabilization", label="批价筑底、价格体系企稳", kind="industry_supply",
         direction="利多", mechanism="茅台等核心单品批价筑底企稳，价格体系稳定后渠道信心恢复，行业从价格战转向量价平衡。",
         level="mainstream_consensus", sources="2026白酒春节渠道反馈价格筑底;白酒批价指数;五粮液量价良性共振"),
    dict(gid="driver:industry:baijiu_concentration", label="行业集中度提升（龙头份额持续扩大）", kind="industry_demand",
         direction="利多", mechanism="行业下行期中小酒企加速退出，龙头凭借品牌/渠道/资金优势持续抢占份额，集中度提升利于头部酒企。",
         level="mainstream_consensus", sources="中酒协存量博弈格局延续;五大重锤草莽玩家退场;行业重构与分化;华创酒类存量博弈"),
    dict(gid="driver:industry:maotai_reform", label="龙头市场化改革（直营化/i茅台/提价拐点）", kind="industry_demand",
         direction="利多", mechanism="茅台推进市场化改革，直营化与i茅台成效显现(营收占比43.6%)，五粮液等改革提速，龙头经营韧性凸显并打开提价空间。",
         level="mainstream_consensus", sources="茅台上半年营收922.78亿(20260815);i茅台营收占比43.63%;茅台市场化改革提速;五粮液C端破圈;茅台提价王莉回应"),
    dict(gid="driver:policy:consumption_tax", label="消费税改革（后移下划→行业整合加速）", kind="policy",
         direction="中性", mechanism="白酒消费税改革预期推进（征收环节后移、下划地方），重塑渠道利润结构，规范征管加速小厂出清，对规范龙头影响可控。",
         level="logical_derivation", sources="中信建投征税后移下划;社会服务消费税改革深度;新规专访施正文;五大重锤草莽玩家退场"),
    dict(gid="driver:policy:restriction_liquor_ban", label="禁酒令与政务消费限制", kind="policy",
         direction="利空", mechanism="部分机关企事业单位强化禁酒规定，抑制政务/商务白酒消费场景，对高端及次高端需求形成压制。",
         level="mainstream_consensus", sources="禁酒令一周年行业季度报告;新发展环境禁酒政策影响分析;中国白酒季度报告"),
    dict(gid="driver:macro:demographic_decline", label="人口结构变化/年轻化长期挑战", kind="macro",
         direction="利空", mechanism="人口总量下降与老龄化趋势下白酒主力消费人群收缩，年轻消费者白酒偏好降低，长期销量承压，行业进入存量博弈。",
         level="tentative", sources="白酒年轻化低度化讨论;行业三重收缩中期报告;白酒行业黄昏萎缩分化估值重构"),
]

drives = [
    ("driver:macro:consumption_recovery", "driver:industry:baijiu_inventory_cycle"),
    ("driver:industry:baijiu_inventory_cycle", "driver:industry:baijiu_price_stabilization"),
    ("driver:industry:baijiu_price_stabilization", "driver:industry:baijiu_concentration"),
    ("driver:industry:baijiu_concentration", "driver:industry:maotai_reform"),
    ("driver:policy:consumption_tax", "driver:industry:baijiu_concentration"),
]

impacts = [
    ("driver:industry:baijiu_inventory_cycle", "利多", "中", "数日"),
    ("driver:industry:baijiu_price_stabilization", "利多", "中", "数周"),
    ("driver:industry:baijiu_concentration", "利多", "中", "数周"),
    ("driver:industry:maotai_reform", "利多", "中", "数周"),
    ("driver:policy:consumption_tax", "中性", "中", "数月"),
    ("driver:policy:restriction_liquor_ban", "利空", "中", "持续"),
    ("driver:macro:demographic_decline", "利空", "弱", "长期"),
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
            n = s.run("MATCH (d:Driver) WHERE d.retrieved_at=$ra RETURN count(d) AS c", ra=RETRIEVED_AT).single()["c"]
            r1 = s.run("MATCH (:Driver)-[r:DRIVES]->(:Driver) WHERE r.retrieved_at=$ra RETURN count(r) AS c", ra=RETRIEVED_AT).single()["c"]
            r2 = s.run("MATCH (:Driver)-[r:IMPACTS]->(:Sector {graph_id:$sgid}) RETURN count(r) AS c", sgid=SECTOR_GID).single()["c"]
            print(f"\n写入完成：本轮新增/更新 Driver={n} DRIVES={r1} IMPACTS(该板块)={r2}")

if __name__ == "__main__":
    main()
    if DRY:
        print("\n=== 加 --apply 执行实际写入 ===")
    d.close()
