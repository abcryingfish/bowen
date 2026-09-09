#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""采集并导入 2025 猪肉/粮食官方统计事实。

数据来自国家统计局 2025 年国民经济和社会发展统计公报。公报发表于
2026-02-28，因此所有事实标记为 retrospective_post_period，不用于模拟
2025 年当时已经公开的预期，只用于事后核验和修正 demo 数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup
import duckdb
import pandas as pd
from neo4j import GraphDatabase


URL = "https://www.stats.gov.cn/sj/zxfbhjd/202602/t20260228_1962662.html"
PUBLISHED_AT = "2026-02-28"
ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_ROOT = Path(r"D:\database\sector_information\evidence_content\official\2026-02-28")
URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.environ["NEO4J_PASSWORD"]
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")


def fetch_source() -> tuple[str, str]:
    response = requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    response.raise_for_status()
    response.encoding = "utf-8"
    raw = response.text
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())
    if "粮食产量" not in text or "猪肉产量" not in text:
        raise RuntimeError("官方页面正文未包含预期的粮食/猪肉事实")
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    raw_path = EVIDENCE_ROOT / "nbs_2025_national_economic_statistics.html"
    text_path = EVIDENCE_ROOT / "nbs_2025_national_economic_statistics.txt"
    raw_path.write_text(raw, encoding="utf-8")
    text_path.write_text(text, encoding="utf-8")
    return str(text_path), hashlib.sha256(text_path.read_bytes()).hexdigest()


def number(text: str, pattern: str) -> tuple[float, float]:
    match = re.search(pattern, text)
    if not match:
        raise RuntimeError(f"未找到事实：{pattern}")
    return float(match.group(1)), float(match.group(2))


def facts(text: str) -> list[dict[str, object]]:
    specs = [
        ("grain_output", "全年粮食产量", "万吨", r"全年粮食产量\s*([\d.]+)\s*万吨，.*?增产\s*([\d.]+)%"),
        ("corn_output", "玉米产量", "万吨", r"玉米产量\s*([\d.]+)\s*万吨，.*?增产\s*([\d.]+)%"),
        ("soybean_output", "大豆产量", "万吨", r"大豆产量\s*([\d.]+)\s*万吨，.*?增产\s*([\d.]+)%"),
        ("pork_output", "猪肉产量", "万吨", r"猪肉产量\s*([\d.]+)\s*万吨，.*?增长\s*([\d.]+)%"),
        ("hog_inventory", "年末生猪存栏", "万头", r"年末生猪存栏\s*([\d.]+)\s*万头，.*?增长\s*([\d.]+)%"),
        ("hog_slaughter", "全年生猪出栏", "万头", r"全年生猪出栏\s*([\d.]+)\s*万头，.*?增长\s*([\d.]+)%"),
        ("cpi_yoy", "居民消费价格指数同比", "%", r"全年居民消费价格与上年持平"),
    ]
    result: list[dict[str, object]] = []
    for code, name, unit, pattern in specs:
        if code == "cpi_yoy":
            value, yoy = 0.0, 0.0
        else:
            value, yoy = number(text, pattern)
        result.append({"code": code, "name": name, "value": value, "yoy_pct": yoy, "unit": unit})
    return result


def main() -> None:
    raw_path, content_hash = fetch_source()
    text = Path(raw_path).read_text(encoding="utf-8")
    source_id = "source:nbs:2025:annual_statistics:official"
    facts_rows = facts(text)
    with GraphDatabase.driver(URI, auth=(USER, PASSWORD)) as driver:
        driver.verify_connectivity()
        with driver.session(database=DATABASE) as session:
            session.run("CREATE CONSTRAINT graph_id_unique IF NOT EXISTS FOR (n:GraphNode) REQUIRE n.graph_id IS UNIQUE").consume()
            session.run("""
                MERGE (p:SourcePublisher:GraphNode {publisher_id:'publisher:nbs'})
                SET p.name='国家统计局', p.graph_id='publisher:nbs'
                MERGE (s:Source:GraphNode {source_id:$source_id})
                SET s += $props, s.graph_id=$source_id
                MERGE (p)-[r:PUBLISHES {relationship_id:$publish_id}]->(s)
                SET r += $rel_props
            """, source_id=source_id, publish_id=f"rel:publish:{source_id}",
                props={"title": "2025年国民经济和社会发展统计公报", "url": URL, "published_at": PUBLISHED_AT,
                       "retrieved_at": datetime.now(timezone.utc).date().isoformat(), "raw_content_path": raw_path,
                       "content_hash": f"sha256:{content_hash}", "language": "zh-CN", "access_level": "full_text",
                       "extraction_status": "completed", "temporal_status": "retrospective_post_period",
                       "source_reliability": "official"},
                rel_props={"relationship_type": "PUBLISHES", "relation_status": "observed", "fact_type": "source_fact", "source_id_ref": source_id}).consume()
            for row in facts_rows:
                indicator_id = f"indicator:{row['code']}"
                observation_id = f"obs:official:2025:{row['code']}"
                session.run("""
                    MERGE (i:IndustryIndicator:GraphNode {indicator_id:$indicator_id})
                    SET i.name=$name, i.indicator_code=$code, i.unit=$unit, i.collection_status='completed', i.graph_id=$indicator_id
                    MERGE (o:MacroObservation:GraphNode {observation_id:$observation_id})
                    SET o += $props, o.graph_id=$observation_id
                    MERGE (i)-[h:HAS_OBSERVATION {relationship_id:$has_id}]->(o)
                    SET h += $h_props
                    MERGE (s:Source:GraphNode {source_id:$source_id})
                    MERGE (s)-[p:PROVIDES {relationship_id:$provides_id}]->(o)
                    SET p += $p_props
                """, indicator_id=indicator_id, observation_id=observation_id, name=row["name"], code=row["code"], unit=row["unit"], source_id=source_id,
                    props={"indicator_id": indicator_id, "indicator_code": row["code"], "indicator_name": row["name"], "period": "2025", "period_start": "2025-01-01", "period_end": "2025-12-31", "value": row["value"], "yoy_pct": row["yoy_pct"], "unit": row["unit"], "source_id": source_id, "data_status": "official_full_text", "temporal_status": "retrospective_post_period"},
                    has_id=f"rel:indicator:{observation_id}", h_props={"relationship_type": "HAS_OBSERVATION", "relation_status": "observed", "fact_type": "official_statistic", "source_id_ref": source_id},
                    provides_id=f"rel:source:{observation_id}", p_props={"relationship_type": "PROVIDES", "relation_status": "observed", "fact_type": "official_statistic", "source_id_ref": source_id}).consume()
            # 删除本次对象的 demo 产业观测、事件、论点和窗口；保留真实行情阶段。
            session.run("""
                MATCH (n)
                WHERE (n:MacroObservation AND n.observation_id STARTS WITH 'obs:macro:pork:')
                   OR (n:Event AND n.event_id STARTS WITH 'event:pork:')
                   OR (n:ImpactClaim AND n.impact_id STARTS WITH 'impact:event:pork:')
                   OR (n:ImpactWindow AND n.impact_window_id STARTS WITH 'window:event:pork:')
                DETACH DELETE n
            """).consume()
            # 建立粮食概念板块实体和沪深成分边界（排除北交所）。
            sector_id = "sector:ths:grain_concept"
            index_id = "index:ths:885995"
            session.run("""
                MERGE (s:Entity:Sector:GraphNode {entity_id:$id})
                SET s += $props, s.graph_id=$id
                MERGE (i:Entity:Index:GraphNode {entity_id:$index_id})
                SET i += $index_props, i.graph_id=$index_id
                MERGE (s)-[r:REPRESENTED_BY_INDEX {relationship_id:'rel:sector:grain:index'}]->(i)
                SET r.relationship_type='REPRESENTED_BY_INDEX', r.relation_status='observed', r.fact_type='local_index'
            """, id=sector_id, index_id=index_id,
                props={"entity_type": "Sector", "code": "885995.THS", "name": "粮食概念", "classification_system": "同花顺软件一级"},
                index_props={"entity_type": "Index", "code": "885995.THS", "name": "粮食概念板块指数", "classification_system": "同花顺软件一级"}).consume()
            member_path = ROOT / "temp" / "同花顺软件板块导出" / "同花顺软件板块成分股.csv"
            member_rows = pd.read_csv(member_path, encoding="utf-8-sig")
            member_rows = member_rows[member_rows["指数代码"].astype(str).eq("885995")]
            for _, member in member_rows.iterrows():
                code = str(member["股票代码"])
                if code.endswith(".BJ"):
                    continue
                sid = f"stock:{code}"
                session.run("""
                    MERGE (n:Entity:Stock:GraphNode {entity_id:$id})
                    SET n.entity_type='Stock', n.code=$code, n.name=$name, n.graph_id=$id
                    MERGE (s:Sector:GraphNode {graph_id:$sector_id})
                    MERGE (n)-[r:MEMBER_OF {relationship_id:$rel_id}]->(s)
                    SET r.relationship_type='MEMBER_OF', r.relation_status='observed', r.fact_type='membership_snapshot', r.valid_from='2025-01-01', r.valid_to='2025-12-31', r.source_id_ref=$source_id
                """, id=sid, code=code, name=str(member.get("股票简称") or "待确认"), sector_id=sector_id, rel_id=f"rel:member:{code}:grain", source_id=source_id).consume()
            # 将官方事实组织为两个可审计的年度事件，避免把事后统计误写成当期舆论。
            event_specs = [
                ("event:official:2025:grain_output", "粮食产量创纪录", "粮食产量 71488 万吨，同比增长 1.2%；玉米和大豆产量分别增长 2.1% 和 1.3%。", "sector:ths:grain_concept"),
                ("event:official:2025:pork_output", "猪肉供给增加", "猪肉产量 5938 万吨，同比增长 4.1%；年末生猪存栏增长 0.5%，全年出栏增长 2.4%。", "sector:ths:pork"),
            ]
            values = {row["code"]: row for row in facts_rows}
            for event_id, title, description, target_id in event_specs:
                window_id = f"window:{event_id}"
                claim_id = f"impact:{event_id}:{target_id}"
                positive = target_id == sector_id
                session.run("""
                    MATCH (target:GraphNode {graph_id:$target_id})
                    MERGE (e:Event:GraphNode {event_id:$event_id})
                    SET e += $event_props, e.graph_id=$event_id
                    MERGE (w:ImpactWindow:GraphNode {impact_window_id:$window_id})
                    SET w += $window_props, w.graph_id=$window_id
                    MERGE (c:ImpactClaim:GraphNode {impact_id:$claim_id})
                    SET c += $claim_props, c.graph_id=$claim_id
                    MERGE (e)-[ew:HAS_IMPACT_WINDOW {relationship_id:$ew_id}]->(w)
                    SET ew += $rel_props
                    MERGE (w)-[wc:FRAMES {relationship_id:$wc_id}]->(c)
                    SET wc += $rel_props
                    WITH e,w,c,target
                    MERGE (c)-[ct:TARGETS {relationship_id:$ct_id}]->(target)
                    SET ct += $rel_props
                """, event_id=event_id, window_id=window_id, claim_id=claim_id, target_id=target_id,
                    event_props={"title": title, "description": description, "event_status": "official_statistic", "event_time_precision": "annual_retrospective", "source_ids": json.dumps([source_id], ensure_ascii=False)},
                    window_props={"title": title, "impact_start": "2025-01-01", "impact_end": "2025-12-31", "time_precision": "annual_retrospective", "window_status": "retrospective", "data_status": "official_full_text"},
                    claim_props={"title": title, "label": description, "mechanism_text": description, "direction": "positive" if positive else "negative", "claim_status": "observed_statistic", "evidence_level": "direct", "evidence_ids": json.dumps([source_id], ensure_ascii=False), "affected_entity_ids": json.dumps([target_id], ensure_ascii=False)},
                    ew_id=f"rel:event_window:{event_id}", wc_id=f"rel:window_claim:{event_id}", ct_id=f"rel:claim_target:{claim_id}", rel_props={"relation_status": "observed", "fact_type": "official_statistic", "confidence": "1.0", "source_id_ref": source_id}).consume()
                session.run("""
                    MATCH (o:MacroObservation {graph_id:$observation_id}), (c:ImpactClaim {graph_id:$claim_id})
                    MERGE (o)-[r:SUPPORTS {relationship_id:$rel_id}]->(c)
                    SET r.relationship_type='SUPPORTS', r.relation_status='observed', r.fact_type='official_statistic', r.confidence='1.0', r.source_id_ref=$source_id
                """, observation_id=f"obs:official:2025:{'grain_output' if target_id == sector_id else 'pork_output'}", claim_id=claim_id, rel_id=f"rel:official_support:{claim_id}", source_id=source_id).consume()
            print(json.dumps({"source_id": source_id, "raw_content_path": raw_path, "facts": facts_rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
