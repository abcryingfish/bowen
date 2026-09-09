# -*- coding: utf-8 -*-
"""2010-至今 黄金板块影响因素 最终入库。
新增: 1 个 Driver (QE/流动性周期) + 升级 地缘/矿企 证据等级。
--apply 写库。
"""
import os, sys
from neo4j import GraphDatabase
PW = os.environ.get("NEO4J_PASSWORD")
if not PW: sys.exit("NEO4J_PASSWORD unset")
APPLY = "--apply" in sys.argv
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

SOURCES = {
 "metalorix_2001_2011": "Metalorix 金价历史2001-2011: QE1/QE2+欧债危机+美元弱→金价1921见顶 https://metalorix.com/zh/xuexi/lishi/2001-2011",
 "dfcf_2015_2026": "东方财富财富号 国际金价2015-2026: 美联储加息/降息周期+央行购金+去美元化+地缘 https://caifuhao.eastmoney.com/news/20260520094329405247390 2026-05-20",
 "sohu_2018_2019": "搜狐 2018-2019黄金市场回顾: 2018 美联储加息+强美元双压; 预测2019降息转向 https://www.sohu.com/a/278095977_364059 2018-11-27",
 "wgc_q2_2026": "WGC 2026Q2黄金需求趋势(央行购金289吨+62%) 已存档",
 "wgc_survey2026": "WGC 央行黄金储备调查2025(45%计划增持) 已存档",
 "cnr_20260807": "央广网引外汇局 央行连续21个月增持; 中国占比8.8% vs 全球27%",
 "antai_20260902": "安泰科(新浪) 2026H1 12家矿企归母净利+62%跑赢金价+53%",
 "gold_org_etf_20260709": "WGC(discoveryalert) ETF H1 实持仓+18吨到4047吨; AUM$5260亿-6%",
 "cnfin_wgc_china_20260730": "新华财经(引WGC) 中国Q2需求155吨-41%; H1 518吨-7%>十年均值476吨",
 "wgc_supply_20260316": "WGC(新浪) 黄金供应分析: 2025矿产3672吨+1%见顶趋平; 回收金缓冲",
 "qdii_2023_gold": "QDII基金2023黄金复盘: 2023 央行购金+银行危机→金价+13%",
}

# 1) 新增: 量化宽松与流动性周期
NEW_DRIVERS = [{
 "gid": "driver:macro:qe_liquidity",
 "label": "量化宽松与流动性周期",
 "kind": "macro",
 "dchange": "QE/流动性扩张→利多; QT/紧缩→利空",
 "mechanism": "央行资产负债表扩张/收缩直接改变流动性格局,区别于利率路径(零利率时增量来自QE)。"
   "2010-2012 QE1/QE2/QE3注入流动性→实际利率下行+美元弱→金价升至1921;"
   "2013 Taper Tantrum→缩表预期→金价暴跌28%;"
   "2020 无限QE→实际利率转负→金价破2000;"
   "2022 QT+激进加息→金价回落",
 "ev": "L1",
 "vs": "posthoc_confirmed",
}]

# 2) 升级: 地缘避险(原L3→L1, 历史证据充分)
UPGRADE = {
 "driver:macro:geopolitics": ("L1", "posthoc_confirmed",
   "从2011欧债危机、2016英国脱欧、2018贸易战、2022俄乌冲突到2023中东避险,"
   "地缘避险是长期历史验证的黄金核心驱动"),
 "driver:industry:gold_etf_investment": ("L1", "posthoc_confirmed",
   "历史证据:2013 Taper Tantrum ETF抛售潮(-28%),2020 ETF流入潮,2026 H1实持仓+18吨"),
 "driver:industry:gold_jewelry_demand": ("L1", "posthoc_confirmed",
   "历史证据:2013中国大妈抢金,2025-2026高金价压金饰Q2-41%"),
 "driver:industry:gold_supply": ("L1", "posthoc_confirmed",
   "历史证据:2010-2026金矿产量长期温和增长(<2%/年),供给刚性长期存在"),
}

print("MODE:", "APPLY" if APPLY else "DRY-RUN")
with d.session() as s:
    # 新增
    for x in NEW_DRIVERS:
        gid = x["gid"]
        if APPLY:
            s.run("""
                MERGE (n:GraphNode:Driver {graph_id:$gid})
                ON CREATE SET n.driver_kind=$kind
                SET n.driver_label=$label, n.driver_kind=$kind,
                    n.direction_of_change=$dchange, n.mechanism_text=$mechanism,
                    n.evidence_level=$ev, n.verification_status=$vs,
                    n.source_refs=$srcs, n.retrieved_at='2026-09-03', n.status='active',
                    n.display_name=$dn
            """, gid=gid, label=x["label"], kind=x["kind"], dchange=x["dchange"],
                  mechanism=x["mechanism"], ev=x["ev"], vs=x["vs"],
                  srcs=[SOURCES["metalorix_2001_2011"], SOURCES["dfcf_2015_2026"]],
                  dn="量化宽松流动性")
        print("  +Driver", gid, "|", x["ev"], "/", x["vs"])
    # 补 display_name 新增
    dn_map = {"driver:macro:qe_liquidity": "量化宽松流动性"}
    # 升级
    for gid, (ev, vs, reason) in UPGRADE.items():
        if APPLY:
            s.run("MATCH (n {graph_id:$g}) SET n.evidence_level=$ev, n.verification_status=$vs, n.history_notes=$reason",
                  g=gid, ev=ev, vs=vs, reason=reason)
        print("  +UPGRADE", gid, "->", ev, "/", vs)
    # DRIVES: qe_liquidity -> gold_price + fed_rate_path
    for a in ["driver:macro:qe_liquidity"]:
        for b in ["driver:industry:gold_price", "driver:macro:fed_rate_path"]:
            rid = f"{a}_DRIVES_{b}"
            if APPLY:
                s.run("""
                    MATCH (x {graph_id:$a}), (y {graph_id:$b})
                    MERGE (x)-[r:DRIVES {relationship_id:$rid}]->(y)
                    ON CREATE SET r.kind='causal_rule', r.relation_status='inferred'
                    SET r.direction='前因--后果', r.kind='causal_rule', r.relation_status='inferred'
                """, a=a, b=b, rid=rid)
            print("  +DRIVES", a, "->", b)
    # IMPACTS: qe_liquidity -> gold concept + precious metal
    for sg in ["sector:ths:gold_concept", "sector:ths:precious_metal"]:
        rid = f"driver:macro:qe_liquidity_IMPACTS_{sg}"
        if APPLY:
            s.run("""
                MATCH (x {graph_id:$a}), (y {graph_id:$b})
                MERGE (x)-[r:IMPACTS {relationship_id:$rid}]->(y)
                ON CREATE SET r.kind='causal_rule', r.relation_status='inferred'
                SET r.direction='利多', r.magnitude='强', r.lag='数月-数年(周期维度)',
                    r.kind='causal_rule', r.relation_status='inferred'
            """, a="driver:macro:qe_liquidity", b=sg, rid=rid)
        print("  +IMPACTS", "driver:macro:qe_liquidity", "->", sg)

print("DONE")
d.close()