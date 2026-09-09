#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补齐粮食板块 2025 阶段和成分股阶段，并增量写入 Neo4j。

行情事实来自本地 Parquet；阶段只表示价格区间事实。事件解释关系使用
``CANDIDATE_EXPLAINS``，不把时间重叠误写成统计因果。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import duckdb
import pandas as pd
from neo4j import GraphDatabase

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = ROOT / "temp" / "同花顺软件板块导出" / "同花顺软件板块成分股.csv"
INDEX_BASE = Path(r"D:\database\index_data_daily")
STOCK_BASE = Path(r"D:\database\stock_basic_data_daily")
OUT = Path(r"D:\database\knowledge_graph_timeseries\dataset=grain_concept_2025")
URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.environ["NEO4J_PASSWORD"]
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")
SECTOR = "sector:ths:grain_concept"
SECTOR_CODE = "885995.THS"
SNAPSHOT = "snapshot:grain_concept:2025:v1"


def load(base: Path, codes: list[str]) -> pd.DataFrame:
    glob = str(base / "year=2025" / "month=*/merged.parquet").replace("\\", "/")
    quoted = ",".join("'" + x.replace("'", "''") + "'" for x in codes)
    q = f"""SELECT htsc_code,time,open,high,low,close,volume,value
            FROM read_parquet('{glob}',hive_partitioning=1,union_by_name=true)
            WHERE htsc_code IN ({quoted})
            AND CAST(time AS DATE) BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
            ORDER BY htsc_code,time"""
    return duckdb.connect().execute(q).fetchdf()


def threshold(close: pd.Series, stock: bool) -> float:
    vol = float(close.pct_change().dropna().std() or 0.0)
    return min(0.15, max(0.06 if stock else 0.035, vol * (10 ** 0.5) * 1.5))


def segments(frame: pd.DataFrame, cut: float) -> list[tuple[int, int]]:
    values = frame.close.astype(float).tolist()
    if len(values) < 2:
        return []
    bounds, direction, extreme, anchor = [0], 0, 0, values[0]
    for i, value in enumerate(values[1:], 1):
        if direction == 0:
            change = value / anchor - 1 if anchor else 0
            if change >= cut:
                direction, extreme = 1, i
            elif change <= -cut:
                direction, extreme = -1, i
        elif direction > 0:
            if value >= values[extreme]:
                extreme = i
            elif value / values[extreme] - 1 <= -cut:
                if extreme > bounds[-1]: bounds.append(extreme)
                direction, extreme = -1, i
        else:
            if value <= values[extreme]:
                extreme = i
            elif value / values[extreme] - 1 >= cut:
                if extreme > bounds[-1]: bounds.append(extreme)
                direction, extreme = 1, i
    bounds.append(len(values) - 1)
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]


def eid(code: str) -> str:
    if code == SECTOR_CODE: return SECTOR
    if code == "000001.SH": return "index:000001.SH"
    if code == "399001.SZ": return "index:399001.SZ"
    return f"stock:{code}"


def ret(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> float | None:
    w = frame[(frame.time >= start) & (frame.time <= end)]
    return float(w.iloc[-1].close / w.iloc[0].close - 1) if len(w) > 1 and w.iloc[0].close else None


def main() -> None:
    members = pd.read_csv(MEMBERS, encoding="utf-8-sig")
    members = members[members["指数代码"].astype(str).eq("885995")].copy()
    members["股票代码"] = members["股票代码"].astype(str)
    members = members[~members["股票代码"].str.endswith(".BJ")].drop_duplicates("股票代码")
    codes = sorted(members["股票代码"].tolist())
    index = load(INDEX_BASE, [SECTOR_CODE, "000001.SH", "399001.SZ"])
    stocks = load(STOCK_BASE, codes)
    all_prices = pd.concat([index, stocks], ignore_index=True)
    all_prices["time"] = pd.to_datetime(all_prices.time)
    by = {c: g.sort_values("time").reset_index(drop=True) for c, g in all_prices.groupby("htsc_code")}
    rows = []
    for code, frame in by.items():
        if len(frame) < 2: continue
        is_stock = code not in {SECTOR_CODE, "000001.SH", "399001.SZ"}
        market_code = "000001.SH" if code in {SECTOR_CODE, "000001.SH"} or code.endswith(".SH") else "399001.SZ"
        for seq, (left, right) in enumerate(segments(frame, threshold(frame.close, is_stock)), 1):
            w = frame.iloc[left:right + 1]; start, end = w.iloc[0].time, w.iloc[-1].time
            r = float(w.iloc[-1].close / w.iloc[0].close - 1)
            mr = ret(by[market_code], start, end)
            sr = ret(by[SECTOR_CODE], start, end)
            object_id = eid(code)
            rows.append({"stage_id": f"stage:{object_id}:grain2025:{seq:03d}", "object_id": object_id,
                "object_type": "Sector" if code == SECTOR_CODE else ("Index" if code in {"000001.SH", "399001.SZ"} else "Stock"),
                "stage_type": "up" if r >= .02 else ("down" if r <= -.02 else "range"),
                "period_start": str(start.date()), "period_end": str(end.date()), "return_rate": r,
                "market_benchmark_id": eid(market_code), "market_return_rate": mr,
                "sector_return_rate": sr, "excess_vs_market": r - mr if mr is not None else None,
                "excess_vs_sector": r - sr if sr is not None else None,
                "max_drawdown": float((w.close / w.close.cummax() - 1).min()),
                "volatility": float(w.close.pct_change().std() or 0), "trading_days": len(w),
                "stage_method": "adaptive_zigzag_v2", "reversal_threshold": threshold(frame.close, is_stock),
                "source_snapshot_id": SNAPSHOT, "dataset": "grain_concept_2025"})
    OUT.mkdir(parents=True, exist_ok=True)
    stage_df = pd.DataFrame(rows)
    stage_df.to_parquet(OUT / "stages.parquet", index=False, compression="zstd")
    members_hash = hashlib.sha256(MEMBERS.read_bytes()).hexdigest()
    (OUT / "manifest.json").write_text(json.dumps({"dataset": "grain_concept_2025", "sector": SECTOR,
        "index": SECTOR_CODE, "member_count": len(codes), "stage_count": len(rows),
        "data_cutoff": "2025-12-31", "membership_file": str(MEMBERS), "membership_sha256": members_hash,
        "stage_method": "adaptive_zigzag_v2", "causal_status": "candidate_explanation_only"}, ensure_ascii=False, indent=2), encoding="utf-8")
    with GraphDatabase.driver(URI, auth=(USER, PASSWORD)) as driver:
        driver.verify_connectivity()
        with driver.session(database=DATABASE) as s:
            s.run("CREATE CONSTRAINT graph_id_unique IF NOT EXISTS FOR (n:GraphNode) REQUIRE n.graph_id IS UNIQUE").consume()
            s.run("MERGE (n:DataSnapshot:GraphNode {graph_id:$id}) SET n.snapshot_id=$id,n.dataset='grain_concept_2025',n.data_cutoff='2025-12-31',n.stage_method='adaptive_zigzag_v2'", id=SNAPSHOT).consume()
            source_id = "source:local:grain_stages:2025"
            s.run("""MERGE (p:SourcePublisher:GraphNode {graph_id:'publisher:local_parquet'})
                SET p.publisher_id='publisher:local_parquet',p.name='本地 Parquet 数据'
                MERGE (x:Source:GraphNode {graph_id:$id})
                SET x.source_id=$id,x.source_type='derived_timeseries',x.title='2025 粮食概念板块阶段 Parquet',
                    x.local_path=$path,x.published_at='2025-12-31',x.retrieved_at=$retrieved,
                    x.language='zh-CN',x.extraction_status='completed',x.access_level='full_text'
                MERGE (p)-[r:PUBLISHES {relationship_id:'rel:publish:source:local:grain_stages:2025'}]->(x)
                SET r.relationship_type='PUBLISHES',r.relation_status='observed',r.source_id_ref=$id""",
                id=source_id, path=str(OUT / "stages.parquet"), retrieved=pd.Timestamp.utcnow().date().isoformat()).consume()
            for row in rows:
                s.run("MERGE (n:Stage:GraphNode {graph_id:$id}) SET n += $p", id=row["stage_id"], p=row)
                s.run("MATCH (a:GraphNode {graph_id:$a}),(b:GraphNode {graph_id:$b}) MERGE (a)-[r:HAS_STAGE {relationship_id:$rid}]->(b) SET r.relationship_type='HAS_STAGE',r.relation_status='observed',r.source_id_ref=$src", a=row["object_id"], b=row["stage_id"], rid=f"rel:has_stage:{row['stage_id']}", src=source_id).consume()
                s.run("MATCH (a:GraphNode {graph_id:$a}),(b:GraphNode {graph_id:$b}) MERGE (a)-[r:BENCHMARKED_AGAINST {relationship_id:$rid}]->(b) SET r.relationship_type='BENCHMARKED_AGAINST',r.relation_status='observed',r.source_id_ref=$src", a=row["stage_id"], b=row["market_benchmark_id"], rid=f"rel:benchmark:{row['stage_id']}", src=SNAPSHOT).consume()
            # 年度官方统计与所有重叠粮食板块阶段只形成候选解释，不宣称因果已证实。
            for row in rows:
                if row["object_id"] != SECTOR: continue
                s.run("MATCH (c:ImpactClaim {graph_id:'impact:event:official:2025:grain_output:sector:ths:grain_concept'}),(st:Stage {graph_id:$stage}) MERGE (c)-[r:CANDIDATE_EXPLAINS {relationship_id:$rid}]->(st) SET r.relationship_type='CANDIDATE_EXPLAINS',r.relation_status='inferred',r.fact_type='time_overlap',r.confidence='low',r.relation_reason='官方年度产量统计覆盖该阶段；仅作为事后候选解释，需结合价格/库存/政策时点复核',r.valid_from=$start,r.valid_to=$end", stage=row["stage_id"], rid=f"rel:candidate:grain_output:{row['stage_id']}", start=row["period_start"], end=row["period_end"]).consume()
    print(json.dumps({"member_count": len(codes), "stage_count": len(rows), "parquet": str(OUT / 'stages.parquet')}, ensure_ascii=False))


if __name__ == "__main__": main()
