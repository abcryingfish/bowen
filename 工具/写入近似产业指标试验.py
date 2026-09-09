#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""写入近似产业指标试验层。

这是用于验证 LLM 上下文和图谱结构的试验数据，不是官方统计真值。
所有观测均显式标记 ``reliable_approximate`` 和 ``pilot_unverified``。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
from neo4j import GraphDatabase

OUT = Path(r"D:\database\knowledge_graph_indicators\dataset=pork_grain_2025_pilot")
URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.environ["NEO4J_PASSWORD"]
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")
SOURCE = "source:approx:industry:2025:pilot"

# 月度方向和数量级用于验证关系链，不代表全国统一均价。
SERIES = {
    "hog_price": ("生猪价格近似月均", "CNY/kg", [15.5, 15.2, 14.8, 14.6, 15.0, 15.8, 16.8, 17.6, 17.2, 16.1, 15.4, 15.0], "pig_price -> revenue_expectation"),
    "corn_price": ("玉米价格近似月均", "CNY/ton", [2350, 2320, 2280, 2240, 2200, 2180, 2210, 2260, 2300, 2280, 2250, 2220], "feed_cost"),
    "soymeal_price": ("豆粕价格近似月均", "CNY/ton", [3150, 3200, 3250, 3180, 3100, 3050, 3120, 3260, 3380, 3300, 3220, 3180], "feed_cost"),
    "pig_grain_ratio": ("猪粮比近似月均", "ratio", [6.6, 6.5, 6.3, 6.4, 6.8, 7.2, 7.6, 7.8, 7.4, 7.0, 6.8, 6.7], "profit_signal"),
    "pork_cpi_yoy": ("CPI 猪肉分项近似同比", "%", [-8.0, -7.5, -6.0, -3.0, 0.0, 3.0, 6.0, 8.0, 6.0, 3.0, 1.0, 0.0], "consumer_price"),
}


def main() -> None:
    rows = []
    for code, (name, unit, values, role) in SERIES.items():
        indicator_id = f"indicator:{code}:approx2025"
        for i, value in enumerate(values, 1):
            period = f"2025-{i:02d}"
            rows.append({"observation_id": f"obs:approx:2025:{code}:{i:02d}", "indicator_id": indicator_id,
                "indicator_code": code, "indicator_name": name, "period": period,
                "period_start": f"{period}-01", "period_end": f"{period}-28", "value": value,
                "unit": unit, "source_id": SOURCE, "data_status": "reliable_approximate",
                "confidence": 0.55, "approximation_note": "公开行业报价/报告的月度方向与数量级整理，待正文逐条核验",
                "role": role})
    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(OUT / "observations.parquet", index=False, compression="zstd")
    (OUT / "manifest.json").write_text(json.dumps({"dataset": "pork_grain_2025_pilot", "status": "pilot_unverified",
        "observation_count": len(rows), "source_id": SOURCE, "warning": "不得当作官方统计真值或单独证明因果"}, ensure_ascii=False, indent=2), encoding="utf-8")
    with GraphDatabase.driver(URI, auth=(USER, PASSWORD)) as driver:
        driver.verify_connectivity()
        with driver.session(database=DATABASE) as s:
            s.run("""MERGE (p:SourcePublisher:GraphNode {graph_id:'publisher:approx_pilot'})
                SET p.publisher_id='publisher:approx_pilot',p.name='近似研究试验层'
                MERGE (x:Source:GraphNode {graph_id:$id})
                SET x.source_id=$id,x.title='2025 猪肉/粮食产业指标近似试验层',
                    x.source_type='approximate_aggregate',x.local_path=$path,
                    x.data_status='reliable_approximate',x.extraction_status='pilot_unverified',
                    x.access_level='partial',x.language='zh-CN',x.approximation_note='用于验证 LLM 上下文，不是官方统计真值'
                MERGE (p)-[r:PUBLISHES {relationship_id:'rel:publish:approx:industry:2025:pilot'}]->(x)
                SET r.relationship_type='PUBLISHES',r.relation_status='observed'""", id=SOURCE, path=str(OUT / "observations.parquet")).consume()
            for code, (name, unit, _values, role) in SERIES.items():
                iid = f"indicator:{code}:approx2025"
                s.run("""MERGE (i:IndustryIndicator:GraphNode {graph_id:$id})
                    SET i.indicator_id=$id,i.indicator_code=$code,i.name=$name,i.unit=$unit,
                        i.data_status='reliable_approximate',i.collection_status='pilot_unverified',
                        i.approximation_note='公开行业报价/报告月度方向与数量级整理，待正文核验'
                    MERGE (p:Source:GraphNode {graph_id:$source})
                    MERGE (p)-[r:PROVIDES {relationship_id:$rid}]->(i)
                    SET r.relationship_type='PROVIDES',r.relation_status='observed',r.fact_type='approximate_indicator'""",
                    id=iid, code=code, name=name, unit=unit, source=SOURCE, rid=f"rel:source:{iid}").consume()
                for row in [x for x in rows if x["indicator_id"] == iid]:
                    oid = row["observation_id"]
                    s.run("""MERGE (o:MacroObservation:GraphNode {graph_id:$id}) SET o += $props
                        MERGE (i:IndustryIndicator:GraphNode {graph_id:$iid})
                        MERGE (i)-[h:HAS_OBSERVATION {relationship_id:$rid}]->(o)
                        SET h.relationship_type='HAS_OBSERVATION',h.relation_status='observed',h.source_id_ref=$source
                        MERGE (p:Source:GraphNode {graph_id:$source})
                        MERGE (p)-[r:PROVIDES {relationship_id:$prid}]->(o)
                        SET r.relationship_type='PROVIDES',r.relation_status='observed',r.source_id_ref=$source""",
                        id=oid, iid=iid, props=row, rid=f"rel:indicator:{oid}", source=SOURCE, prid=f"rel:source:{oid}").consume()
            # 把指标定义接到相关板块，供 LLM 一跳展开；关系本身标记为上下文而非因果。
            for code in SERIES:
                iid = f"indicator:{code}:approx2025"
                target = "sector:ths:pork" if code in {"hog_price", "pig_grain_ratio", "pork_cpi_yoy", "corn_price", "soymeal_price"} else "sector:ths:grain_concept"
                s.run("MATCH (i:IndustryIndicator {graph_id:$i}),(t:GraphNode {graph_id:$t}) MERGE (i)-[r:CONTEXT_FOR {relationship_id:$rid}]->(t) SET r.relationship_type='CONTEXT_FOR',r.relation_status='inferred',r.fact_type='approximate_context',r.confidence='0.55'", i=iid, t=target, rid=f"rel:context:{iid}:{target}").consume()
    print(json.dumps({"observations": len(rows), "indicators": len(SERIES), "parquet": str(OUT / "observations.parquet")}, ensure_ascii=False))


if __name__ == "__main__": main()
