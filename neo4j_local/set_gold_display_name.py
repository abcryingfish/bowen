# -*- coding: utf-8 -*-
"""补 disp_name 给 11 黄金driver + 2 sector + 10 矿股。--apply 写。幂等。"""
import os, sys
from neo4j import GraphDatabase
PW = os.environ.get("NEO4J_PASSWORD")
if not PW: sys.exit("NEO4J_PASSWORD unset")
APPLY = "--apply" in sys.argv
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

DN = "display_name"

DRIVER = {
 "driver:industry:gold_price": "黄金价格",
 "driver:macro:cb_gold_buying": "央行购金",
 "driver:macro:fed_rate_path": "美联储降息预期",
 "driver:macro:usd_index": "美元指数",
 "driver:macro:real_rate": "美国实际利率",
 "driver:macro:geopolitics": "地缘避险",
 "driver:macro:de_dollarization": "去美元化",
 "driver:industry:miner_profit_leverage": "矿企盈利弹性",
 "driver:industry:gold_etf_investment": "黄金ETF资金流",
 "driver:industry:gold_jewelry_demand": "金饰消费需求",
 "driver:industry:gold_supply": "黄金供给",
}

SECTOR = {
 "sector:ths:gold_concept": "黄金概念",
 "sector:ths:precious_metal": "贵金属",
}

STOCK = {
 "stock:601899.SH": "紫金矿业", "stock:600547.SH": "山东黄金",
 "stock:600489.SH": "中金黄金", "stock:600988.SH": "赤峰黄金",
 "stock:000975.SZ": "山金国际", "stock:002155.SZ": "湖南黄金",
 "stock:000506.SZ": "招金黄金", "stock:601069.SH": "西部黄金",
 "stock:001337.SZ": "四川黄金", "stock:000603.SZ": "盛达资源",
}

def sets(sess, pairs):
    for gid, dn in pairs.items():
        if APPLY:
            sess.run("MATCH (n {graph_id:$g}) SET n."+DN+"=$dn", g=gid, dn=dn)
        else:
            print("  [dry] set", DN, "=',"+dn+"'  on", gid)

print("MODE:", "APPLY" if APPLY else "DRY-RUN")
with d.session() as s:
    print("-- drivers"); sets(s, DRIVER)
    print("-- sectors"); sets(s, SECTOR)
    print("-- stocks");  sets(s, STOCK)
print("DONE")
d.close()
