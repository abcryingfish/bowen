# -*- coding: utf-8 -*-
"""
Driver 共享池工具 — 查询辅助（只读）。**共享判定由 LLM 语义判断，本工具不自动决定复用。**

用法：
  python driver_registry.py --list-shared        # 列出共享池（中性 macro/policy driver）
  python driver_registry.py --match "消费复苏"    # 按关键词检索已有 driver（候选参考）
  python driver_registry.py --sector 885866.THS  # 查某板块已挂 driver

批量研究流程（子 agent 研究 → LLM 父 agent 归一）：
  1. 子 agent 产出候选 driver 列表（含 label/kind/方向/证据/来源 + shared_candidates 标注）
  2. LLM 父 agent 用本工具查询已有 driver 作为参考
  3. LLM 语义判断是否同一因素：是 → 写入 JSON 指定复用已有 gid；否 → 指定新 gid
  4. sector_writer.py 按 JSON 中 LLM 指定的 gid 执行 MERGE（幂等，已有则更新属性+加关系）
"""
import os, sys, json
from neo4j import GraphDatabase

PW = os.environ["NEO4J_PASSWORD"]
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

# 共享池候选：macro/policy 类 driver 均列为候选，是否可共享由 LLM 语义判断（脚本不过滤）
SHARED_KINDS = ("macro", "policy")


def list_shared():
    rows = d.session().run("""
        MATCH (d:Driver)
        WHERE d.driver_kind IN $kinds
        RETURN d.graph_id AS gid, d.driver_label AS label, d.driver_kind AS kind,
               d.direction_of_change AS dir, d.evidence_level AS lvl
        ORDER BY d.graph_id
    """, kinds=list(SHARED_KINDS)).data()
    print(f"共享池候选（macro/policy 类，是否可共享由 LLM 语义判断）：{len(rows)} 个")
    for r in rows:
        print(f"  {r['gid']} | {r['label']} | dir={r['dir']}")
    return rows


def match(keyword: str):
    """按关键词模糊匹配现有 driver（label 包含关键词）。"""
    rows = d.session().run("""
        MATCH (d:Driver)
        WHERE toLower(d.driver_label) CONTAINS toLower($kw)
           OR toLower(d.graph_id) CONTAINS toLower($kw)
        RETURN d.graph_id AS gid, d.driver_label AS label, d.driver_kind AS kind,
               d.direction_of_change AS dir, d.evidence_level AS lvl
        ORDER BY d.graph_id
    """, kw=keyword).data()
    print(f"匹配 '{keyword}'：{len(rows)} 个")
    for r in rows:
        print(f"  {r['gid']} | {r['label']} | {r['kind']} | dir={r['dir']}")
    return rows


def sector_drivers(sector_code: str):
    """查某板块已挂的 driver。sector_code 形如 885866.THS。"""
    gid = f"sector:ths:{sector_code.lower().replace('.', '_')}"
    rows = d.session().run("""
        MATCH (sec:Sector {graph_id: $sgid})<-[:IMPACTS]-(drv:Driver)
        RETURN drv.graph_id AS gid, drv.driver_label AS label, drv.driver_kind AS kind
        ORDER BY drv.graph_id
    """, sgid=gid).data()
    print(f"板块 {sector_code} ({gid}) 已挂 driver：{len(rows)} 个")
    for r in rows:
        print(f"  {r['gid']} | {r['label']} | {r['kind']}")
    return rows


if __name__ == "__main__":
    if "--list-shared" in sys.argv:
        list_shared()
    elif "--match" in sys.argv:
        match(sys.argv[sys.argv.index("--match") + 1])
    elif "--sector" in sys.argv:
        sector_drivers(sys.argv[sys.argv.index("--sector") + 1])
    else:
        print(__doc__)
    d.close()
