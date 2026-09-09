#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""增量导入 Agent 已核实的新闻到 Neo4j。

该脚本不负责搜索互联网；搜索、事实核验和板块归属由 Agent 完成后写入 JSON。
重复执行同一文件是幂等的，不会清理已有图谱节点。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from neo4j import GraphDatabase


URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.environ["NEO4J_PASSWORD"]
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")
ALLOWED_RELATIONS = {"CITES", "CONTEXT_FOR", "RELATED_TO"}


def _configure_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _date(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("published_at/event_date 不能为空")
    return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()


def load_news(path: Path) -> list[dict[str, object]]:
    with path.open(encoding="utf-8-sig") as handle:
        payload = json.load(handle)
    rows = payload.get("news") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("JSON 顶层必须是数组，或包含 news 数组")
    result = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"第 {index} 条新闻不是对象")
        title, url, publisher = (str(row.get(key) or "").strip() for key in ("title", "url", "publisher"))
        if not title or not url or not publisher:
            raise ValueError(f"第 {index} 条缺少 title/url/publisher")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"第 {index} 条 URL 无效: {url}")
        published = _date(str(row.get("published_at") or row.get("event_date") or ""))
        content = str(row.get("content") or row.get("summary") or title).strip()
        content_hash = str(row.get("content_hash") or _hash(content)).strip()
        source_id = str(row.get("source_id") or f"source:news:{_hash(url)[:24]}")
        event_id = str(row.get("event_id") or f"event:news:{_hash(content_hash + published)[:24]}")
        targets = row.get("target_ids") or []
        if not isinstance(targets, list) or not all(isinstance(item, str) and item.strip() for item in targets):
            raise ValueError(f"第 {index} 条 target_ids 必须是字符串数组")
        result.append({
            "title": title, "url": url, "publisher": publisher, "published_at": published,
            "content": content, "content_hash": content_hash, "source_id": source_id,
            "event_id": event_id, "event_type": str(row.get("event_type") or "news"),
            "summary": str(row.get("summary") or content[:500]),
            "target_ids": [item.strip() for item in targets],
            "source_reliability": str(row.get("source_reliability") or "agent_verified"),
        })
    return result


def ingest(rows: list[dict[str, object]]) -> dict[str, int]:
    with GraphDatabase.driver(URI, auth=(USER, PASSWORD)) as driver:
        driver.verify_connectivity()
        with driver.session(database=DATABASE) as session:
            session.run("CREATE CONSTRAINT graph_id_unique IF NOT EXISTS FOR (n:GraphNode) REQUIRE n.graph_id IS UNIQUE").consume()
            for row in rows:
                session.run("""
                    MERGE (p:SourcePublisher:GraphNode {publisher_id: $publisher_id})
                    SET p.name=$publisher_name, p.publisher_name=$publisher_name, p.graph_id=$publisher_id
                    MERGE (s:Source:GraphNode {source_id: $source_id})
                    SET s += $source_props, s.graph_id=$source_id
                    MERGE (e:Event:GraphNode {event_id: $event_id})
                    SET e += $event_props, e.graph_id=$event_id
                    MERGE (p)-[pr:PUBLISHES {relationship_id: $publish_rel}]->(s)
                    SET pr += $publish_props
                    MERGE (e)-[cr:CITES {relationship_id: $cite_rel}]->(s)
                    SET cr += $cite_props
                """, publisher_id=f"publisher:news:{_hash(str(row['publisher']))[:24]}", publisher_name=row["publisher"],
                    source_id=row["source_id"], event_id=row["event_id"],
                    source_props={"title": row["title"], "url": row["url"], "source_url": row["url"], "publisher": row["publisher"], "published_at": row["published_at"], "content": row["content"], "content_hash": row["content_hash"], "source_reliability": row["source_reliability"], "extraction_status": "agent_verified"},
                    event_props={"event_title": row["title"], "title": row["title"], "event_type": row["event_type"], "event_date": row["published_at"], "summary": row["summary"], "source_url": row["url"], "event_status": "agent_verified"},
                    publish_rel=f"rel:publisher:{_hash(str(row['publisher']))[:16]}:{row['source_id']}",
                    publish_props={"relationship_type": "PUBLISHES", "relation_status": "observed", "fact_type": "source_fact", "source_id_ref": row["source_id"]},
                    cite_rel=f"rel:cites:{row['event_id']}:{row['source_id']}", cite_props={"relationship_type": "CITES", "relation_status": "observed", "fact_type": "source_fact", "source_id_ref": row["source_id"]}).consume()
                for target_id in row["target_ids"]:
                    if not isinstance(target_id, str):
                        continue
                    exists = session.run("MATCH (n:GraphNode {graph_id:$id}) RETURN count(n) AS count", id=target_id).single()["count"]
                    if not exists:
                        raise ValueError(f"新闻 {row['event_id']} 的 target_id 不存在: {target_id}")
                    relation_id = f"rel:context:{row['event_id']}:{target_id}"
                    session.run(f"""MATCH (e:Event:GraphNode {{graph_id:$event_id}}), (t:GraphNode {{graph_id:$target_id}})
                        MERGE (e)-[r:CONTEXT_FOR {{relationship_id:$relationship_id}}]->(t)
                        SET r += $props""", event_id=row["event_id"], target_id=target_id,
                        relationship_id=relation_id, props={"relationship_type": "CONTEXT_FOR", "relation_status": "inferred", "fact_type": "agent_entity_match", "confidence": "pending_review", "relation_reason": "Agent 根据新闻正文和板块实体核验后建立"}).consume()
    return {"news": len(rows), "events": len(rows), "sources": len(rows)}


def main() -> int:
    parser = argparse.ArgumentParser(description="导入 Agent 已核实新闻")
    parser.add_argument("json_path", type=Path)
    args = parser.parse_args()
    try:
        rows = load_news(args.json_path)
        print(json.dumps(ingest(rows), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(f"新闻导入失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    _configure_utf8_output()
    raise SystemExit(main())
