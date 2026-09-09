# -*- coding: utf-8 -*-
"""
猪肉 (885573.THS) 因果驱动规则写入脚本 — DRIVES 多跳 + IMPACTS 落板块
--dry-run: 只打印不写入；--apply: 确认后写入。
"""
import os, sys
from neo4j import GraphDatabase

PW = os.environ["NEO4J_PASSWORD"]
APPLY = "--apply" in sys.argv
DRY = not APPLY
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

SECTOR_GID = "sector:ths:885573_ths"
RETRIEVED_AT = "2026-09-04"

drivers = [
    dict(gid="driver:macro:hog_price_cycle", label="猪周期触底回升（产能去化拐点）", kind="macro",
         direction="利多", mechanism="生猪价格磨底近40个月后触底，能繁母猪存栏逼近调控红线，周期反转预期升温，养殖板块估值修复窗口打开。",
         level="mainstream_consensus", sources="国信周期触底上行(2026);农业26半年报拐点已现;猪价反弹资本市场抢跑;生猪2026下半年展望"),
    dict(gid="driver:industry:breeding_capacity_reduction", label="能繁母猪存栏逼近红线、产能加速去化", kind="industry_supply",
         direction="利多", mechanism="能繁母猪存栏较调控目标仅差约30万头，行业连续深度亏损驱动产能加速去化，供给收缩奠定下一轮上行基础。",
         level="mainstream_consensus", sources="能繁母猪仅差30万头触及红线;产能底部渐近猪价趋势性反转;东方财富生猪产能去化;Mysteel供需失衡调控"),
    dict(gid="driver:policy:hog_market_regulation", label="国家收储/约谈托市、政策护航产能出清", kind="policy",
         direction="利多", mechanism="官方多次约谈头部猪企并开展多轮收储托市，明确稳产能防大起大落导向，为产能出清提供政策护航。",
         level="mainstream_consensus", sources="7场国家级会议数十轮收储;一年超7场约谈多轮收储托市;生猪旬报政策积极调控;光明肉业政策主基调"),
    dict(gid="driver:industry:feed_cost", label="饲料成本（玉米/豆粕）波动影响养殖利润", kind="upstream_cost",
         direction="中性", mechanism="玉米、豆粕等大宗原料价格上涨推高养殖完全成本，挤压养殖利润；原料回落则利好成本改善，方向随原料价格波动。",
         level="mainstream_consensus", sources="饲料压顶中小猪场换粮渡难关;农林牧渔大宗原料涨价影响;豆粕玉米价格上涨2026危即机;全国饲料市场行情"),
    dict(gid="driver:industry:producer_losses", label="上市猪企深度亏损→产能出清加速", kind="industry_supply",
         direction="利多", mechanism="牧原半年亏60亿、22家上市猪企21家亏损，持续亏损倒逼落后产能退出，行业产能出清信号密集释放。",
         level="mainstream_consensus", sources="养殖一哥上半年亏60亿;22家猪企21家亏损;15家猪企预亏超150亿;猪价创近10年新低"),
    dict(gid="driver:industry:cost_leader_expansion", label="成本领先龙头逆势扩产、份额提升", kind="industry_demand",
         direction="利多", mechanism="周期底部成本领先的头部猪企（牧原/温氏）凭借资金与成本优势逆势扩张，行业集中度与龙头份额持续提升。",
         level="logical_derivation", sources="温氏新希望成本突围迎修复;猪价触底信号温氏新希望修复;猪周期这次不一样"),
    dict(gid="driver:macro:demand_weakness", label="猪肉需求低迷（消费降级/蛋白替代）", kind="industry_demand",
         direction="利空", mechanism="宏观经济偏弱下猪肉消费需求不足，叠加鸡肉等蛋白替代品分流，需求端对猪价上行形成制约。",
         level="mainstream_consensus", sources="猪肉为何跌跌不休;需求影响啤酒兑现中报;生猪行业存量博弈;肉蛋白替代长期空间"),
    dict(gid="driver:industry:meat_processing_margin", label="猪价低位利好肉制品加工（双汇量利双增）", kind="industry_demand",
         direction="利多", mechanism="生猪价格低位使肉制品加工企业原料成本下降，双汇发展等销量与利润双增，屠宰加工环节受益于猪价下行。",
         level="mainstream_consensus", sources="双汇发展量增利稳费用优化;双汇量利双增韧性凸显;双汇68亿存货;双汇2026中报销量稳健"),
    dict(gid="driver:industry:disease_outbreak_risk", label="疫病（非洲猪瘟等）供给冲击风险", kind="sentiment",
         direction="中性", mechanism="非洲猪瘟等疫病若局部暴发将造成供给冲击与猪价剧烈波动，是周期上行的潜在催化或下行风险变量。",
         level="tentative", sources="ASF outbreak contained;FMD and ASF losses;农林牧渔周报深亏产能去化"),
]

drives = [
    ("driver:policy:hog_market_regulation", "driver:industry:breeding_capacity_reduction"),
    ("driver:industry:breeding_capacity_reduction", "driver:macro:hog_price_cycle"),
    ("driver:industry:producer_losses", "driver:macro:hog_price_cycle"),
    ("driver:industry:feed_cost", "driver:industry:producer_losses"),
    ("driver:macro:hog_price_cycle", "driver:industry:cost_leader_expansion"),
    ("driver:macro:hog_price_cycle", "driver:industry:meat_processing_margin"),
]

impacts = [
    ("driver:macro:hog_price_cycle", "利多", "强", "数周"),
    ("driver:industry:breeding_capacity_reduction", "利多", "中", "数月"),
    ("driver:policy:hog_market_regulation", "利多", "中", "数日"),
    ("driver:industry:producer_losses", "利多", "中", "数月"),
    ("driver:industry:cost_leader_expansion", "利多", "中", "数月"),
    ("driver:industry:meat_processing_margin", "利多", "中", "即时"),
    ("driver:macro:demand_weakness", "利空", "中", "持续"),
    ("driver:industry:feed_cost", "中性", "中", "数周"),
    ("driver:industry:disease_outbreak_risk", "中性", "弱", "不确定"),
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
