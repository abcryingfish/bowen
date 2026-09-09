# -*- coding: utf-8 -*-
"""
build_gold_driver_rules.py — 黄金板块 2025->今 因果驱动规则层 写入 Neo4j。

范围: 2 Sector(885530.THS 黄金概念 / 881169.THS 贵金属) + 10 Stock 实体 + 8 Driver
      + DRIVES/IMPACTS(causal_rule)。
用法:
    .venv\\Scripts\\python.exe neo4j_local\\build_gold_driver_rules.py            # dry-run 只打印
    .venv\\Scripts\\python.exe neo4j_local\\build_gold_driver_rules.py --apply    # 正式写入
原则: MERGE 幂等; 不删任何既有数据; 只写 Neo4j, 不动 Parquet/本地。
密码: 仅从环境 NEO4J_PASSWORD 读; 不落盘/不入日志。
"""
import os
import sys
from neo4j import GraphDatabase

PW = os.environ.get("NEO4J_PASSWORD")
if not PW:
    sys.exit("NEO4J_PASSWORD 未设置")
APPLY = "--apply" in sys.argv
driver = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

# ---- 实体：Sector / Stock（graph_id 形如 sector:ths:* / stock:*.SH ） ----
SECTORS = [
    dict(gid="sector:ths:gold_concept", code="885530.THS", name="黄金概念",
         cls="同花顺概念板块", src="同花顺一级板块导出/本地Parquet index_data_daily"),
    dict(gid="sector:ths:precious_metal", code="881169.THS", name="贵金属",
         cls="同花顺一级板块", src="同花顺一级板块导出/本地Parquet index_data_daily"),
]
# 从 885530 成分 + 本地 universe 核对存在的矿业标的（stock_code, name）
STOCKS = [
    ("601899.SH", "紫金矿业"), ("600547.SH", "山东黄金"), ("600489.SH", "中金黄金"),
    ("600988.SH", "赤峰黄金"), ("000975.SZ", "山金国际"), ("002155.SZ", "湖南黄金"),
    ("000506.SZ", "招金黄金"), ("601069.SH", "西部黄金"), ("001337.SZ", "四川黄金"),
    ("000603.SZ", "盛达资源"),
]

SOURCES = {
    "caixin20260807": "财新网(引国家外汇管理局) 央行7月继续增持近20吨 累计储备超7600万盎司 https://finance.caixin.com/2026-08-07/102472383.html 2026-08-07",
    "cnr20260807": "央广网(引外汇局/王青/温彬) 央行连续第21个月增持黄金 料继续增持是大方向 https://finance.cnr.cn/ycbd/20260807/t20260807_527752531.shtml 2026-08-07",
    "antai20260902": "安泰科(新浪财经) 2026H1国内12家代表黄金矿企净利增幅高于国际金价约9pp https://finance.sina.com.cn/roll/2026-09-02/doc-iniqmshu1383154.shtml 2026-09-02",
    "wgc_q2_2026": "世界黄金协会 全球黄金需求趋势2026Q2(央行购金289吨/同比+62%) https://china.gold.org/goldhub/research/gold-demand-trends/gold-demand-trends-q2-2026",
    "wgc_survey2026": "世界黄金协会 Central Bank Gold Reserves Survey 2026(45%央行计划增持) https://www.gold.org/goldhub/research/central-bank-gold-reserves-survey-2026",
    "local_parquet": "本地 Parquet index_data_daily/sector_staging(行情/财务, cut 2026-08) 数据仅客观涨跌事实",
    "eastmoney_research20260518": "机构研报(东财/新浪) 黄金板块2025年报&26Q1总结:金价调整后有望再创新高 景气持续 https://data.eastmoney.com/report/zw_industry.jshtml?infocode=AP202605181822393951 2026-05-18",
}

# ---- Driver 定义 ----
# kind: macro/industry; direction_of_change: 该变量上升时对黄金资产的引动
DRIVERS = [
    # 金价全球定价锚
    dict(gid="driver:industry:gold_price", label="国际金价(LBMA/COMEX)",
         kind="industry", dchange="金价上涨→利多", mechanism="全球黄金定价中枢,直接决定矿企售价与板块盈利",
         ev="mainstream_consensus", srcs=[SOURCES["antai20260902"], SOURCES["local_parquet"]]),
    # 宏观
    dict(gid="driver:macro:cb_gold_buying", label="各国央行购金(结构净买入)",
         kind="macro", dchange="央行净购金增多→利多", mechanism="央行连续增持形成底部托底与长期需求;中国连续21个月增持、储备占比较低仍有空间",
         ev="mainstream_consensus", srcs=[SOURCES["cnr20260807"], SOURCES["caixin20260807"], SOURCES["wgc_q2_2026"]]),
    dict(gid="driver:macro:fed_rate_path", label="美联储货币政策/降息预期",
         kind="macro", dchange="降息预期升温→利多;鹰派升温→利空", mechanism="美债实际利率与美元走势的上游驱动;2026-06鹰派超预期曾致金价大跌",
         ev="mainstream_consensus", srcs=[SOURCES["cnr20260807"]]),
    dict(gid="driver:macro:usd_index", label="美元指数", kind="macro",
         dchange="美元走弱→利多黄金", mechanism="黄金以美元计价,美元弱则金价强(DXY 7月跌至99.9)",
         ev="mainstream_consensus", srcs=[SOURCES["cnr20260807"]]),
    dict(gid="driver:macro:real_rate", label="实际利率", kind="macro",
         dchange="实际利率上行→利空(持有成本升)", mechanism="无息资产相对实际利率的机会成本;实际利率中枢上移为2026回调机制",
         ev="mainstream_consensus", srcs=[SOURCES["cnr20260807"]]),
    dict(gid="driver:macro:geopolitics", label="地缘政治风险/避险", kind="macro",
         dchange="地缘风险升温→利多", mechanism="避险买盘推升金价;中东等冲突反复支撑(部分表述见权威分析)",
         ev="logical_derivation", srcs=[SOURCES["antai20260902"]]),
    dict(gid="driver:macro:de_dollarization", label="去美元化/储备多元化", kind="macro",
         dchange="去美元化推进→利多", mechanism="央行增持黄金以对冲美元信用风险、优化储备结构;中国黄金占比仅~8.8% vs 全球27%",
         ev="mainstream_consensus", srcs=[SOURCES["cnr20260807"]]),
    # 传导: 矿企经营杠杆(把金价放大到板块/个股盈利)
    dict(gid="driver:industry:miner_profit_leverage", label="矿企盈利经营杠杆(金价→净利放大)",
         kind="industry", dchange="金价上行→板块净利更大幅度上升", mechanism="金价每涨1单位,矿企净利因高毛利弹性更大幅度上升;2026H1 12家归母净利+62%跑赢金价+53%",
         ev="mainstream_consensus", srcs=[SOURCES["antai20260902"], SOURCES["eastmoney_research20260518"], SOURCES["local_parquet"]]),
]

# ---- DRIVES 传导链(前因->后果) ----
DRIVES = [
    ("driver:macro:fed_rate_path", "driver:macro:real_rate"),
    ("driver:macro:fed_rate_path", "driver:macro:usd_index"),
    ("driver:macro:usd_index",   "driver:industry:gold_price"),
    ("driver:macro:real_rate",   "driver:industry:gold_price"),
    ("driver:macro:cb_gold_buying", "driver:industry:gold_price"),
    ("driver:macro:geopolitics",  "driver:industry:gold_price"),
    ("driver:macro:de_dollarization", "driver:macro:cb_gold_buying"),
    ("driver:industry:gold_price", "driver:industry:miner_profit_leverage"),
]

# ---- IMPACTS: Driver -> Sector / Stock ----
# driver_gid -> [(target_gid, direction, magnitude, lag), ...]
IMPACTS_DRIVER_SECTOR = {
    "driver:industry:gold_price": [("利多", "强", "数日-数周")],
    "driver:macro:cb_gold_buying": [("利多", "强", "数月/结构性")],
    "driver:macro:fed_rate_path": [("双向", "强", "数日-数周")],
    "driver:macro:usd_index": [("利空(美元升)", "中", "数日")],
    "driver:macro:real_rate": [("利空(实际利率升)", "中-强", "数周-数月")],
    "driver:macro:geopolitics": [("利多", "中", "即时-数日")],
    "driver:macro:de_dollarization": [("利多", "强", "数月/结构性")],
    "driver:industry:miner_profit_leverage": [("利多", "强", "季报期/数周")],
}
IMPACTS_MINERS = {
    "driver:industry:gold_price": [("利多", "强", "数日-数周")],
    "driver:industry:miner_profit_leverage": [("利多", "强", "季报期")],
}

REL_ATTRS = dict(kind="causal_rule", relation_status="inferred")


def gid_of_stock(code):
    return "stock:" + code


def run(session, cql, params):
    if APPLY:
        session.run(cql, **params)
    return cql, params


def dry_print(tag, text):
    if not APPLY:
        print("  [dry-run]", tag, "|", text)


print("MODE:", "APPLY" if APPLY else "DRY-RUN(不写库)")
with driver.session() as s:
    # ---- 0) before counts ----
    bsec = s.run("MATCH (n:Sector) RETURN count(n) AS c").single()["c"]
    bdrv = s.run("MATCH (n:Driver) RETURN count(n) AS c").single()["c"]
    bstk = s.run("MATCH (n:Stock) RETURN count(n) AS c").single()["c"]
    print("before -> Sector:", bsec, "Driver:", bdrv, "Stock:", bstk)

    # ---- 1) Sector 实体 ----
    for d in SECTORS:
        run(s, """
            MERGE (n:GraphNode:Entity:Sector {graph_id:$gid})
            ON CREATE SET n.name=$name, n.code=$code, n.entity_type='Sector',
               n.classification_system=$cls, n.source_snapshot=$src
            SET n.name=$name, n.code=$code, n.entity_type='Sector',
                n.classification_system=$cls, n.source_snapshot=$src, n.updated_at='2026-09-03'
        """, dict(d, gid=d["gid"], name=d["name"], code=d["code"], cls=d["cls"], src=d["src"]))
        dry_print("Sector MERGE", d["gid"] + " / " + d["name"] + " / " + d["code"])

    # ---- 2) Stock 实体 ----
    for code, name in STOCKS:
        run(s, """
            MERGE (n:GraphNode:Entity:Stock {graph_id:$gid})
            ON CREATE SET n.name=$name, n.code=$code, n.entity_type='Stock',
               n.classification_system='stock', n.source_snapshot='universe.parquet'
            SET n.name=$name, n.code=$code, n.entity_type='Stock',
                n.classification_system='stock', n.source_snapshot='universe.parquet', n.updated_at='2026-09-03'
        """, {"gid": gid_of_stock(code), "name": name, "code": code})
        dry_print("Stock MERGE", gid_of_stock(code) + " / " + name)

    # ---- 3) Driver 节点 ----
    for d in DRIVERS:
        run(s, """
            MERGE (n:GraphNode:Driver {graph_id:$gid})
            ON CREATE SET n.driver_kind=$kind
            SET n.driver_label=$label, n.driver_kind=$kind,
                n.direction_of_change=$dchange, n.mechanism_text=$mechanism,
                n.evidence_level=$ev, n.source_refs=$srcs,
                n.retrieved_at='2026-09-03', n.status='active'
        """, {"gid": d["gid"], "label": d["label"], "kind": d["kind"],
              "dchange": d["dchange"], "mechanism": d["mechanism"],
              "ev": d["ev"], "srcs": d["srcs"]})
        dry_print("Driver MERGE", d["gid"] + " | " + d["ev"])

    # ---- 4) DRIVES ----
    for a, b in DRIVES:
        rid = f"{a}_DRIVES_{b}"
        run(s, """
            MATCH (x {graph_id:$a}), (y {graph_id:$b})
            MERGE (x)-[r:DRIVES {relationship_id:$rid}]->(y)
            ON CREATE SET r.kind='causal_rule', r.relation_status='inferred', r.direction='前因--后果'
            SET r.direction='前因--后果', r.kind='causal_rule', r.relation_status='inferred'
        """, {"a": a, "b": b, "rid": rid})
        dry_print("DRIVES", f"{a} -> {b}")

    # ---- 5) IMPACTS: driver->Sector ----
    sector_gids = {d["gid"]: d for d in SECTORS}
    for drv, specs in IMPACTS_DRIVER_SECTOR.items():
        for sector_gid in [d["gid"] for d in SECTORS]:
            for direction, mag, lag in specs:
                rid = f"{drv}_IMPACTS_{sector_gid}"
                run(s, """
                    MATCH (x {graph_id:$a}), (y {graph_id:$b})
                    MERGE (x)-[r:IMPACTS {relationship_id:$rid}]->(y)
                    ON CREATE SET r.kind='causal_rule', r.relation_status='inferred'
                    SET r.kind='causal_rule', r.relation_status='inferred',
                        r.direction=$direction, r.magnitude=$mag, r.lag=$lag,
                        r.mechanism=$mech
                """, {"a": drv, "b": sector_gid, "rid": rid, "direction": direction,
                      "mag": mag, "lag": lag,
                      "mech": next((x["mechanism"] for x in DRIVERS if x["gid"] == drv), "")})
                dry_print("IMPACTS-Sector", f"{drv} --{direction}/{mag}--> {sector_gid}")

    # ---- 6) IMPACTS: (gold_price & miner_leverage) -> miner stocks ----
    for drv, specs in IMPACTS_MINERS.items():
        for code, _ in STOCKS:
            t = gid_of_stock(code)
            for direction, mag, lag in specs:
                rid = f"{drv}_IMPACTS_{t}"
                run(s, """
                    MATCH (x {graph_id:$a}), (y {graph_id:$b})
                    MERGE (x)-[r:IMPACTS {relationship_id:$rid}]->(y)
                    ON CREATE SET r.kind='causal_rule', r.relation_status='inferred'
                    SET r.kind='causal_rule', r.relation_status='inferred',
                        r.direction=$direction, r.magnitude=$mag, r.lag=$lag
                """, {"a": drv, "b": t, "rid": rid, "direction": direction, "mag": mag, "lag": lag})
                dry_print("IMPACTS-Stock", f"{drv} --{direction}--> {t}")

    # ---- 7) Sector contains Stock (映射关系, 便于前端) ----
    for sg in [d["gid"] for d in SECTORS]:
        for code, name in STOCKS:
            sid = gid_of_stock(code)
            rid = f"{sg}_CONTAINS_{sid}"
            run(s, """
                MATCH (x {graph_id:$a}), (y {graph_id:$b})
                MERGE (x)-[r:CONTAINS {relationship_id:$rid}]->(y)
                ON CREATE SET r.relation_status='observed', r.fact_type='sector_membership'
                SET r.relation_status='observed', r.fact_type='sector_membership'
            """, {"a": sg, "b": sid, "rid": rid})
            dry_print("CONTAINS", f"{sg} -[{name}]-> {sid}")

driver.close()
print("ALL DONE. mode=", "APPLY" if APPLY else "DRY-RUN (加 --apply 才真正写入)")
