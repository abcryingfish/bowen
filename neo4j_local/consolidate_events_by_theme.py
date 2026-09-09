"""将高度重复的事件按主题合并为历史汇总面，并物理删除重复 Event。"""
import os
from collections import defaultdict
from datetime import date
from neo4j import GraphDatabase

URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.getenv("NEO4J_PASSWORD")
if not PASSWORD:
    raise RuntimeError("请先设置 NEO4J_PASSWORD 环境变量")
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")

THEMES = {
    "hog_price_weekly": ("供给收缩推动猪价回升", "产业数据"),
    "feed_price_weekly": ("饲料价格变化", "产业数据"),
    "hog_industry_analysis": ("产能去化与供需变化", "产业数据"),
    "feed_quality_policy": ("饲料质量监管政策", "政策"),
    "feed_industry_quality_competition": ("饲料行业质量与竞争", "产业数据"),
    "hog_cycle_cost_demand_explanation": ("规模化重塑猪周期", "产业数据"),
    "frozen_pork_reserve_and_cycle": ("中央冻猪肉轮换收储", "政策"),
    "feed_and_hog_price_weekly": ("饲料成本变化", "产业数据"),
}


def clean_date(value):
    if value is None:
        return None
    text = str(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def main():
    driver = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    merged = 0
    groups_report = []
    with driver.session(database=DATABASE) as session:
        events = [dict(r) for r in session.run("MATCH (e:Event) RETURN e.graph_id AS id, e.event_type AS event_type, e.title AS title, e.event_date AS event_date, e.start_date AS start_date, e.end_date AS end_date, e.published_at AS published_at")]
        groups = defaultdict(list)
        for event in events:
            key = event.get("event_type") or ("title:" + str(event.get("title") or event["id"]))
            groups[key].append(event)
        for key, members in groups.items():
            if len(members) <= 1:
                continue
            members.sort(key=lambda x: (str(x.get("event_date") or x.get("published_at") or "9999"), x["id"]))
            canonical = members[0]
            ids = [x["id"] for x in members]
            dates = [clean_date(x.get(k)) for x in members for k in ("event_date", "start_date", "end_date", "published_at")]
            dates = [x for x in dates if x]
            titles = list(dict.fromkeys(str(x.get("title") or "") for x in members if x.get("title")))
            label, category = THEMES.get(key, (canonical.get("title") or "历史事件汇总", "其他"))
            session.run("MATCH (e:Event {graph_id:$id}) SET e.title=$title, e.event_title=$title, e.driver_label=$title, e.label_semantics='causal_driver_summary', e.event_category=$category, e.canonical_event=true, e.canonical_key=$key, e.event_count=$count, e.source_event_ids=$ids, e.title_variants=$titles, e.start_date=$start, e.end_date=$end, e.period_label=$period", id=canonical["id"], title=label, category=category, key=key, count=len(members), ids=ids, titles=titles, start=min(dates).isoformat() if dates else None, end=max(dates).isoformat() if dates else None, period=f"{min(dates).isoformat()}至{max(dates).isoformat()}" if dates else None).consume()
            duplicates = set(ids[1:])
            rels = list(session.run("MATCH (e:Event)-[r]-(n) WHERE e.graph_id IN $ids RETURN e.graph_id AS eid, type(r) AS rel_type, properties(r) AS props, startNode(r).graph_id AS sid, endNode(r).graph_id AS tid", ids=ids))
            for rel in rels:
                if rel["eid"] == canonical["id"]:
                    continue
                start = canonical["id"] if rel["sid"] in duplicates else rel["sid"]
                end = canonical["id"] if rel["tid"] in duplicates else rel["tid"]
                if not start or not end or start == end:
                    continue
                if rel["rel_type"] not in {"CONTAINS", "AFFECTS", "SUPPORTED_BY", "ABOUT", "OPPOSED_BY", "EXPOSED_TO", "RELATED_TO", "DERIVED_FROM"}:
                    continue
                query = f"MATCH (a {{graph_id:$start}}), (b {{graph_id:$end}}) MERGE (a)-[r:{rel['rel_type']}]->(b) SET r += $props"
                session.run(query, start=start, end=end, props=rel["props"] or {}).consume()
            session.run("MATCH (e:Event) WHERE e.graph_id IN $ids AND NOT e.graph_id=$canonical DETACH DELETE e", ids=list(duplicates), canonical=canonical["id"]).consume()
            merged += len(duplicates)
            groups_report.append({"theme": label, "kept": canonical["id"], "before": len(members), "deleted": len(duplicates)})
        session.run("MATCH (e:Event) SET e.canonical_event = coalesce(e.canonical_event, true), e.event_count = coalesce(e.event_count, 1), e.topic_scope = coalesce(e.topic_scope, 'historical_summary')").consume()
        session.run("MATCH (c:ImpactClaim), (e:Event) WHERE c.graph_id STARTS WITH 'impact:' AND replace(c.graph_id, 'impact:', '') STARTS WITH e.graph_id MERGE (c)-[:DERIVED_FROM]->(e)").consume()
        session.run("MATCH (n:ImpactWindow) DETACH DELETE n").consume()
    driver.close()
    print({"merged_deleted": merged, "groups": groups_report})


if __name__ == "__main__":
    main()
