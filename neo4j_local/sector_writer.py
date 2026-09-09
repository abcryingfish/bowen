# -*- coding: utf-8 -*-
"""
批量板块 Driver 写入器 — 支持共享 Driver 检测 + DRIVES 多跳 + IMPACTS 落板块。
用法：
  python sector_writer.py --dry-run <json_input>   # 只打印不写入
  python sector_writer.py --apply    <json_input>   # 写入 Neo4j

JSON 输入格式（由子 agent 或人工产出）：
{
  "sector_code": "885866.THS",
  "sector_name": "数字货币",
  "retrieved_at": "2026-09-04",
  "drivers": [
    {
      "gid": "driver:policy:digital_yuan_2.0",
      "label": "数字人民币2.0体系落地",
      "kind": "policy",
      "direction": "利多",
      "mechanism": "传导机制说明",
      "evidence_level": "mainstream_consensus",
      "source_refs": "来源1;来源2"
    }
  ],
  "drives": [
    ["driver:policy:digital_yuan_2.0", "driver:macro:digital_yuan_m1"]
  ],
  "impacts": [
    {"gid": "driver:macro:digital_yuan_m1", "direction": "利多", "magnitude": "中", "lag": "数周"},
    {"gid": "driver:industry:adoption_pace_risk", "direction": "利空", "magnitude": "弱", "lag": "数周"}
  ]
}
"""
import os, sys, json
from neo4j import GraphDatabase

PW = os.environ["NEO4J_PASSWORD"]
APPLY = "--apply" in sys.argv
DRY = not APPLY
d = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))

# 共享池匹配函数（仅提示，不自动改 gid — 最终判定由 LLM 语义决定）
def find_shared_hints(drivers: list) -> list[dict]:
    """对每个候选 driver，查询 Neo4j 中是否有语义相似的已有 driver，返回提示信息。"""
    hints = []
    with d.session() as s:
        for drv in drivers:
            # 精确 match
            r = s.run("MATCH (d:Driver {graph_id: $gid}) RETURN d.graph_id AS gid, d.driver_label AS label",
                       gid=drv["gid"]).single()
            if r:
                hints.append({"gid": drv["gid"], "label": drv["label"],
                              "hit": "exact_match", "existing_gid": r["gid"], "existing_label": r["label"]})
                continue
            # 模糊提示（仅用于 macro/policy 类）
            if drv.get("kind") in ("macro", "policy"):
                keywords = [w for w in drv["label"].replace("（", " ").replace("）", " ").split()
                           if len(w) >= 2]
                for kw in keywords:
                    rows = s.run("""
                        MATCH (d:Driver)
                        WHERE d.driver_kind = $kind
                          AND toLower(d.driver_label) CONTAINS toLower($kw)
                        RETURN d.graph_id AS gid, d.driver_label AS label
                        LIMIT 3
                    """, kind=drv["kind"], kw=kw).data()
                    for row in rows:
                        hints.append({"gid": drv["gid"], "label": drv["label"],
                                      "hit": "fuzzy", "existing_gid": row["gid"],
                                      "existing_label": row["label"]})
    return hints


def main():
    input_path = sys.argv[sys.argv.index("--dry-run" if DRY else "--apply") + 1]
    with open(input_path, encoding="utf-8") as f:
        data = json.load(f)

    sector_code = data["sector_code"]
    # 历史遗留的非标准 graph_id 映射（早期手工建节点时的命名，保持不动）
    LEGACY_SECTOR_GID = {
        "885530.THS": "sector:ths:gold_concept",
        "881169.THS": "sector:ths:precious_metal",
    }
    sector_gid = data.get("sector_gid", LEGACY_SECTOR_GID.get(sector_code, f"sector:ths:{sector_code.lower().replace('.', '_')}"))
    retrieved_at = data.get("retrieved_at", "2026-09-04")
    drivers = data["drivers"]
    drives = data.get("drives", [])
    impacts = data.get("impacts", [])

    if DRY:
        print(f"=== DRY-RUN：板块 {sector_code} ({sector_gid}) ===")
        print(f"候选 Driver: {len(drivers)} 个")
        print(f"DRIVES: {len(drives)} 条")
        print(f"IMPACTS: {len(impacts)} 条\n")

        # 阶段1：共享提示（仅 LLM 参考，不自动改 gid）
        hints = find_shared_hints(drivers)
        if hints:
            print("--- 共享 Driver 候选提示（由 LLM 语义判断，脚本不自动复用）---")
            for h in hints:
                if h["hit"] == "exact_match":
                    print(f"  [精确命中] driver '{h['gid']}' 已存在，可直接复用")
                else:
                    print(f"  [模糊候] {h['gid']} ↔ 已有 {h['existing_gid']} ({h['existing_label']})")
        print()

        for drv in drivers:
            print(f"[新建] {drv['gid']} | {drv['label']} | {drv['kind']}")
        for src, tgt in drives:
            print(f"[DRIVES] ({src})-[:DRIVES]->({tgt})")
        for imp in impacts:
            print(f"[IMPACTS] ({imp['gid']})-[:IMPACTS {imp['direction']}/{imp['magnitude']}]->({sector_gid})")
        print(f"\n提示：LLM 在 JSON 中直接指定要复用的已有 gid，写入器即按该 gid 执行 MERGE（不新建）。")

    else:
        with d.session() as s:
            # 先查询已有 gid，避免 ON MATCH 覆盖共享节点属性
            existing = set()
            for r in s.run("MATCH (d:Driver) WHERE d.graph_id IN $gids RETURN d.graph_id AS gid",
                           gids=[drv["gid"] for drv in drivers]).data():
                existing.add(r["gid"])

            # 归一化函数（提前定义，Driver 和 IMPACTS 共用）
            def normalize_direction(v):
                v = (v or "").strip()
                if "利多" in v or "positive" in v.lower() or "bullish" in v.lower() or "up" in v.lower() or "利好" in v:
                    if "利空" in v or "negative" in v.lower() or "bearish" in v.lower() or "down" in v.lower():
                        return "双向"
                    return "利多"
                if "利空" in v or "negative" in v.lower() or "bearish" in v.lower() or "down" in v.lower():
                    return "利空"
                if "双向" in v or "neutral" in v.lower() or "中性" in v or "mixed" in v.lower() or "bidirectional" in v.lower():
                    return "双向"
                if "中性" in v:
                    return "中性"
                return "利多"

            def normalize_magnitude(v):
                v = (v or "").strip()
                try:
                    n = float(v)
                    if n >= 0.7: return "强"
                    if n >= 0.3: return "中"
                    return "弱"
                except ValueError:
                    pass
                if v in ("强", "高", "极强", "极高", "强利多", "强利空", "high", "strong", "major", "extreme", "critical", "very_high"):
                    return "强"
                if v in ("弱", "低", "low", "weak"):
                    return "弱"
                return "中"

            def normalize_lag(v):
                v = (v or "").strip()
                if "数日" in v or "即时" in v or "immediate" in v or "short_term" in v.lower() or "short-term" in v.lower() or "日" in v or "daily" in v.lower() or "当日" in v or "即期" in v:
                    return "数日"
                if "数周" in v or "周" in v or "weekly" in v.lower() or "week" in v.lower():
                    return "数周"
                if "数年" in v or "长期" in v or "long_term" in v.lower() or "long-term" in v.lower() or "年" in v or "年度" in v or "year" in v.lower():
                    return "数年"
                return "数月"

            for drv in drivers:
                if drv["gid"] in existing:
                    # 共享节点：已存在，只加 IMPACTS 关系，不更新属性
                    pass
                else:
                    # 新建节点，direction_of_change 也归一化
                    dir_val = normalize_direction(drv.get("direction", ""))
                    s.run("""
                        MERGE (d:Driver:GraphNode {graph_id: $gid})
                        ON CREATE SET d.driver_label=$label, d.driver_kind=$kind,
                            d.direction_of_change=$dir, d.mechanism_text=$mech,
                            d.evidence_level=$lvl, d.source_refs=$src,
                            d.period=$period, d.retrieved_at=$ra, d.status='active'
                    """, gid=drv["gid"], label=drv["label"], kind=drv["kind"],
                         dir=dir_val, mech=drv["mechanism"],
                         lvl=drv["evidence_level"], src=drv.get("source_refs", ""),
                         period=drv.get("period") or None, ra=retrieved_at)

            # DRIVES 关系
            for src, tgt in drives:
                s.run("""
                    MATCH (a:Driver {graph_id: $src}), (b:Driver {graph_id: $tgt})
                    MERGE (a)-[r:DRIVES]->(b)
                    ON CREATE SET r.relationship_id=$src+'_DRIVES_'+$tgt,
                        r.relationship_type='DRIVES', r.kind='causal_rule',
                        r.relation_status='inferred', r.retrieved_at=$ra
                """, src=src, tgt=tgt, ra=retrieved_at)

            # IMPACTS 关系（使用 JSON 中指定的 gid，LLM 已决定复用还是新建）
            for imp in impacts:
                logic = next((x["mechanism"] for x in drivers if x["gid"] == imp["gid"]), "")
                src_refs = next((x.get("source_refs", "") for x in drivers if x["gid"] == imp["gid"]), "")
                dir_val = normalize_direction(imp.get("direction", ""))
                mag_val = normalize_magnitude(imp.get("magnitude", ""))
                lag_val = normalize_lag(imp.get("lag", ""))
                s.run("""
                    MATCH (d:Driver {graph_id: $dgid})
                    MATCH (sec:Sector {graph_id: $sgid})
                    MERGE (d)-[r:IMPACTS]->(sec)
                    ON CREATE SET r.relationship_id=$dgid+'_IMPACTS_'+$sgid,
                        r.relationship_type='IMPACTS', r.kind='causal_rule',
                        r.direction=$dir, r.magnitude=$mag, r.lag=$lag,
                        r.logic=$logic, r.source_refs=$src,
                        r.relation_status='inferred', r.retrieved_at=$ra
                    ON MATCH SET r.direction=$dir, r.magnitude=$mag, r.lag=$lag,
                        r.logic=$logic, r.source_refs=$src,
                        r.relation_status='inferred', r.retrieved_at=$ra
                """, dgid=imp["gid"], sgid=sector_gid, dir=dir_val,
                     mag=mag_val, lag=lag_val, logic=logic,
                     src=src_refs, ra=retrieved_at)

            # 验证
            n = s.run("MATCH (d:Driver) WHERE d.retrieved_at=$ra RETURN count(d) AS c", ra=retrieved_at).single()["c"]
            r1 = s.run("MATCH (:Driver)-[r:DRIVES]->(:Driver) WHERE r.retrieved_at=$ra RETURN count(r) AS c", ra=retrieved_at).single()["c"]
            r2 = s.run("MATCH (:Driver)-[r:IMPACTS]->(:Sector {graph_id:$sgid}) RETURN count(r) AS c", sgid=sector_gid).single()["c"]
            print(f"\n写入完成：本轮新增/更新 Driver={n} DRIVES={r1} IMPACTS(该板块)={r2}")

    d.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    main()
