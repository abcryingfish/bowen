#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""Neo4j 知识图谱查询、人工注释写入与前端数据适配。"""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from neo4j import GraphDatabase
from pypinyin import Style, pinyin


NEO4J_URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.environ["NEO4J_PASSWORD"]
NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")
DEFAULT_LIMIT = 120
MAX_LIMIT = 300
# These are supporting time-series records, not semantic graph entities. Keep
# them available in Neo4j for analysis, but avoid flooding the graph canvas.
EXCLUDED_OVERVIEW_LABELS = ["PriceObservation", "MarketObservation", "MoveWindow", "UserAnnotation"]
SPECIFIC_LABEL_PRIORITY = (
    "Stock", "Sector", "Index", "Driver", "Event", "Source", "SourcePublisher",
    "IndustryIndicator", "ImpactClaim", "ImpactWindow", "Stage", "Analysis",
    "DataSnapshot", "MacroObservation", "Entity",
)


class KnowledgeGraphError(RuntimeError):
    """知识图谱查询失败。"""


class KnowledgeGraphQueryError(KnowledgeGraphError):
    """知识图谱查询语句错误。"""


def _annotation_payload(node: Any) -> dict[str, Any]:
    properties = dict(node)
    return {
        "annotation_id": str(properties.get("annotation_id") or properties.get("graph_id") or node.element_id),
        "label": str(properties.get("label") or ""),
        "note": str(properties.get("note") or ""),
        "target_id": str(properties.get("target_id") or ""),
        "created_at": _serialize_value(properties.get("created_at")),
        "updated_at": _serialize_value(properties.get("updated_at")),
    }


def list_knowledge_graph_annotations(target_id: str, password: str | None = None) -> dict[str, Any]:
    target_id = str(target_id or "").strip()
    if not target_id:
        raise KnowledgeGraphQueryError("缺少 target_id")
    cypher = """
    MATCH (target)-[:ANNOTATES]-(annotation:UserAnnotation)
    WHERE target.graph_id = $target_id OR target.entity_id = $target_id OR elementId(target) = $target_id
    RETURN annotation
    ORDER BY annotation.updated_at DESC
    """
    try:
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, password or NEO4J_PASSWORD)) as driver:
            with driver.session(database=NEO4J_DATABASE) as session:
                items = [_annotation_payload(record["annotation"]) for record in session.run(cypher, target_id=target_id)]
    except Exception as exc:
        raise KnowledgeGraphError(str(exc)) from exc
    return {"data": items}


def save_knowledge_graph_annotation(target_id: str, label: str, note: str, annotation_id: str | None = None, password: str | None = None) -> dict[str, Any]:
    target_id, label, note = str(target_id or "").strip(), str(label or "").strip(), str(note or "").strip()
    annotation_id = str(annotation_id or "").strip() or f"annotation:{uuid.uuid4().hex}"
    if not target_id:
        raise KnowledgeGraphQueryError("缺少 target_id")
    if not label and not note:
        raise KnowledgeGraphQueryError("标记内容和笔记不能同时为空")
    now = datetime.now().isoformat(timespec="seconds")
    cypher = """
    MATCH (target)
    WHERE target.graph_id = $target_id OR target.entity_id = $target_id OR elementId(target) = $target_id
    MERGE (annotation:GraphNode:UserAnnotation {annotation_id: $annotation_id})
    ON CREATE SET annotation.graph_id = $annotation_id, annotation.created_at = $now
    SET annotation.label = $label, annotation.note = $note,
        annotation.target_id = $target_id, annotation.updated_at = $now
    MERGE (annotation)-[:ANNOTATES]->(target)
    RETURN annotation
    """
    try:
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, password or NEO4J_PASSWORD)) as driver:
            with driver.session(database=NEO4J_DATABASE) as session:
                record = session.run(cypher, target_id=target_id, annotation_id=annotation_id, label=label, note=note, now=now).single()
                if record is None:
                    raise KnowledgeGraphQueryError("目标节点不存在")
                return {"data": _annotation_payload(record["annotation"])}
    except KnowledgeGraphQueryError:
        raise
    except Exception as exc:
        raise KnowledgeGraphError(str(exc)) from exc


def delete_knowledge_graph_annotation(annotation_id: str, target_id: str | None = None, password: str | None = None) -> dict[str, Any]:
    annotation_id = str(annotation_id or "").strip()
    if not annotation_id:
        raise KnowledgeGraphQueryError("缺少 annotation_id")
    cypher = """
    MATCH (annotation:UserAnnotation {annotation_id: $annotation_id})-[relation:ANNOTATES]->(target)
    WHERE $target_id = '' OR target.graph_id = $target_id OR target.entity_id = $target_id OR elementId(target) = $target_id
    DELETE relation, annotation
    RETURN count(annotation) AS deleted
    """
    try:
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, password or NEO4J_PASSWORD)) as driver:
            with driver.session(database=NEO4J_DATABASE) as session:
                deleted = session.run(cypher, annotation_id=annotation_id, target_id=str(target_id or "").strip()).single()["deleted"]
    except Exception as exc:
        raise KnowledgeGraphError(str(exc)) from exc
    return {"data": {"deleted": bool(deleted)}}


def _serialize_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    iso_format = getattr(value, "iso_format", None)
    if callable(iso_format):
        return iso_format()
    if isinstance(value, (list, tuple, set)):
        return [_serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _serialize_value(item) for key, item in value.items()}
    return str(value)


def _first_present(properties: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = properties.get(key)
        if value is not None and str(value).strip():
            return str(_serialize_value(value)).strip()
    return ""


def _node_payload(node: Any) -> dict[str, Any]:
    properties = {str(key): _serialize_value(value) for key, value in dict(node).items()}
    labels = sorted(str(label) for label in node.labels if label != "GraphNode")
    primary_type = next((label for label in SPECIFIC_LABEL_PRIORITY if label in labels), labels[0] if labels else "Node")
    title = _first_present(
        properties,
        (
            "driver_label", "claim_label", "canonical_name", "name", "stock_name", "sector_name", "event_title",
            "title", "stage_name", "indicator_name", "publisher_name", "graph_id",
            "entity_id", "stock_code", "code",
        ),
    ) or primary_type
    identifier = _first_present(
        properties,
        (
            "code", "stock_code", "sector_id", "entity_id", "event_id", "source_id",
            "stage_id", "indicator_id", "snapshot_id", "graph_id",
        ),
    )
    # graph_id 是跨查询、跨物理节点的稳定身份；同一实体可能因历史导入
    # 存在多个 Neo4j element_id，前端不能把这些物理副本渲染成多只股票。
    stable_id = _first_present(properties, ("graph_id", "entity_id")) or str(node.element_id)
    return {
        "id": stable_id,
        "type": primary_type,
        "labels": labels,
        "title": title,
        "identifier": identifier if identifier != title else "",
        "properties": properties,
    }


def _pinyin_initials(text: str) -> str:
    """生成中文名称首字母，供中心候选检索使用。"""
    value = str(text or "").strip()
    if not value:
        return ""
    return "".join(part[0] for part in pinyin(value, style=Style.FIRST_LETTER, errors="ignore") if part).upper()


def _relationship_payload(relationship: Any) -> dict[str, Any]:
    source_properties = dict(relationship.start_node)
    target_properties = dict(relationship.end_node)
    return {
        "id": str(relationship.element_id),
        "type": str(relationship.type),
        "source": str(source_properties.get("graph_id") or source_properties.get("entity_id") or relationship.start_node.element_id),
        "target": str(target_properties.get("graph_id") or target_properties.get("entity_id") or relationship.end_node.element_id),
        "properties": {
            str(key): _serialize_value(value) for key, value in dict(relationship).items()
        },
    }


def _coerce_limit(value: str | int | None) -> int:
    try:
        parsed = int(value or DEFAULT_LIMIT)
    except (TypeError, ValueError):
        parsed = DEFAULT_LIMIT
    return max(10, min(parsed, MAX_LIMIT))


def _coerce_iso_date(value: str | None) -> str:
    """仅接受 ISO 日期，避免把无效条件带入 Cypher。"""
    text = (value or "").strip()[:10]
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def list_knowledge_graph_centers(query: str | None = None, limit: str | int | None = None, password: str | None = None) -> dict[str, Any]:
    """返回可作为中心展开的股票与板块候选项。"""
    search_text = (query or "").strip()[:80]
    search_lower = search_text.lower()
    row_limit = max(5, min(_coerce_limit(limit), 30))
    cypher = """
    MATCH (node)
    WHERE (node:Stock OR node:Sector)
      AND ($search_query = '' OR any(key IN keys(node)
          WHERE CASE
            WHEN valueType(node[key]) STARTS WITH 'LIST' THEN
              any(item IN node[key] WHERE toLower(toString(item)) CONTAINS $search_query)
            ELSE toLower(toString(node[key])) CONTAINS $search_query
          END))
    RETURN node
    ORDER BY CASE WHEN node:Sector THEN 0 ELSE 1 END, coalesce(node.display_name, node.canonical_name, node.name, node.stock_code, node.sector_id)
    LIMIT $limit
    """
    try:
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, password or NEO4J_PASSWORD)) as driver:
            with driver.session(database=NEO4J_DATABASE) as session:
                # 拉丁字母查询需要在 Python 侧匹配中文名称首字母，因此先取较大的候选窗口。
                # 中文名称/首字母匹配统一在 Python 层完成，避免 Neo4j toLower 对中文环境差异。
                # 2026-09-04: 全量同步后 Stock+Sector 共约 5735 节点，提升 fetch_limit 覆盖全部。
                cypher_query = ""
                fetch_limit = 10000
                candidates = [_node_payload(record["node"]) for record in session.run(cypher, search_query=cypher_query, limit=fetch_limit)]
                enriched = []
                for node in candidates:
                    properties = node.get("properties") or {}
                    code = str(properties.get("code") or properties.get("stock_code") or node.get("identifier") or "").strip().upper()
                    name = str(properties.get("display_name") or properties.get("name") or properties.get("stock_name") or properties.get("sector_name") or node.get("title") or "").strip()
                    initials = str(properties.get("pinyin_initials") or "").strip().upper() or _pinyin_initials(name)
                    node["code"] = code
                    node["name"] = name
                    node["pinyin_initials"] = initials
                    if search_lower and not (
                        search_lower in code.lower()
                        or search_lower in name.lower()
                        or search_lower in initials.lower()
                    ):
                        continue
                    enriched.append(node)
                enriched.sort(key=lambda node: (
                    0 if node.get("type") == "Sector" else 1,
                    0 if search_lower and str(node.get("code") or "").lower().startswith(search_lower) else 1,
                    str(node.get("name") or node.get("title") or ""),
                ))
                items = enriched[:row_limit]
    except Exception as exc:
        raise KnowledgeGraphError(str(exc)) from exc
    return {"data": items, "meta": {"query": search_text, "limit": row_limit}}


def query_knowledge_graph(
    *,
    query: str | None = None,
    node_type: str | None = None,
    focus_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    password: str | None = None,
    limit: str | int | None = None,
) -> dict[str, Any]:
    """读取概览、搜索结果或指定节点的一跳邻居。"""
    search_text = (query or "").strip()[:80]
    selected_type = (node_type or "").strip()[:80]
    selected_focus = (focus_id or "").strip()[:200]
    selected_date_from = _coerce_iso_date(date_from)
    selected_date_to = _coerce_iso_date(date_to)
    if selected_date_from and selected_date_to and selected_date_from > selected_date_to:
        selected_date_from, selected_date_to = selected_date_to, selected_date_from
    row_limit = _coerce_limit(limit)
    params = {
        "search_query": search_text.lower(),
        "node_type": selected_type,
        "focus_id": selected_focus,
        "limit": row_limit,
        "excluded": EXCLUDED_OVERVIEW_LABELS,
        "date_from": selected_date_from,
        "date_to": selected_date_to,
    }

    # 时间筛选优先使用事件 start_date/end_date；没有时兼容关系有效期和分析日期。
    # 完全没有日期的基础关系持续显示，避免误隐藏静态归属关系。
    temporal_predicate = """
      (
        ($date_from = '' AND $date_to = '')
        OR (
          coalesce(toString(relationship.end_date), toString(target.end_date), toString(source.end_date), toString(relationship.valid_to), toString(relationship.as_of_date), toString(target.event_date), toString(source.event_date), toString(target.analysis_date), toString(source.analysis_date)) IS NOT NULL
          AND ($date_from = '' OR coalesce(toString(relationship.end_date), toString(target.end_date), toString(source.end_date), toString(target.period_end), toString(source.period_end), toString(relationship.valid_to), toString(relationship.as_of_date), toString(target.event_date), toString(source.event_date), toString(target.analysis_date), toString(source.analysis_date)) >= $date_from)
          AND ($date_to = '' OR coalesce(toString(relationship.start_date), toString(source.start_date), toString(target.start_date), toString(source.period_start), toString(target.period_start), toString(relationship.valid_from), toString(relationship.as_of_date), toString(source.event_date), toString(target.event_date), toString(source.analysis_date), toString(target.analysis_date)) <= $date_to)
        )
        OR (
          relationship.start_date IS NULL AND relationship.end_date IS NULL
          AND source.start_date IS NULL AND source.end_date IS NULL AND target.start_date IS NULL AND target.end_date IS NULL
          AND relationship.valid_from IS NULL AND relationship.valid_to IS NULL AND relationship.as_of_date IS NULL
          AND source.analysis_date IS NULL AND target.analysis_date IS NULL
          AND source.event_date IS NULL AND target.event_date IS NULL
        )
      )
    """

    if selected_focus:
        cypher = f"""
        MATCH (seed)
        WHERE (elementId(seed) = $focus_id
           OR seed.graph_id = $focus_id
           OR seed.entity_id = $focus_id)
          AND none(label IN labels(seed) WHERE label IN $excluded OR toLower(label) = 'movewindow')
        OPTIONAL MATCH (seed)-[relationship]-(neighbor)
        WHERE neighbor IS NULL
           OR none(label IN labels(neighbor) WHERE label IN $excluded OR toLower(label) = 'movewindow')
        WITH seed AS source, relationship, neighbor AS target
        WHERE relationship IS NULL OR {temporal_predicate}
        // 优先返回 IMPACTS/DRIVES 等语义关系，避免 MEMBER_OF 挤占 LIMIT
        RETURN source, relationship, target
        ORDER BY CASE type(relationship)
          WHEN 'IMPACTS' THEN 0
          WHEN 'DRIVES' THEN 1
          WHEN 'AFFECTS' THEN 2
          WHEN 'SUPPORTS' THEN 3
          WHEN 'HAS_STAGE' THEN 4
          WHEN 'FRAMES' THEN 5
          WHEN 'REPRESENTED_BY_INDEX' THEN 6
          WHEN 'TARGETS' THEN 7
          WHEN 'MEMBER_OF' THEN 8
          ELSE 9
        END
        """
    elif search_text:
        cypher = f"""
        MATCH (seed)
        WHERE none(label IN labels(seed) WHERE label IN $excluded OR toLower(label) = 'movewindow')
          AND ($node_type = '' OR $node_type IN labels(seed))
          AND any(key IN keys(seed)
                  WHERE CASE
                    WHEN valueType(seed[key]) STARTS WITH 'LIST' THEN
                      any(item IN seed[key] WHERE toLower(toString(item)) CONTAINS $search_query)
                    ELSE toLower(toString(seed[key])) CONTAINS $search_query
                  END)
        WITH seed LIMIT 12
        OPTIONAL MATCH (seed)-[relationship]-(neighbor)
        WHERE neighbor IS NULL
           OR none(label IN labels(neighbor) WHERE label IN $excluded OR toLower(label) = 'movewindow')
        WITH seed AS source, relationship, neighbor AS target
        WHERE relationship IS NULL OR {temporal_predicate}
        RETURN source, relationship, target
        LIMIT $limit
        """
    else:
        cypher = f"""
        MATCH (source)-[relationship]->(target)
        WHERE none(label IN labels(source) WHERE label IN $excluded OR toLower(label) = 'movewindow')
          AND none(label IN labels(target) WHERE label IN $excluded OR toLower(label) = 'movewindow')
          AND ($node_type = '' OR $node_type IN labels(source) OR $node_type IN labels(target))
          AND {temporal_predicate}
        RETURN source, relationship, target
        LIMIT $limit
        """

    nodes: dict[str, dict[str, Any]] = {}
    relationships: dict[str, dict[str, Any]] = {}
    try:
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, password or NEO4J_PASSWORD)) as driver:
            with driver.session(database=NEO4J_DATABASE) as session:
                records = session.run(cypher, **params)
                for record in records:
                    for key in ("source", "target"):
                        node = record.get(key)
                        if node is not None:
                            payload = _node_payload(node)
                            nodes[payload["id"]] = payload
                    relationship = record.get("relationship")
                    if relationship is not None:
                        payload = _relationship_payload(relationship)
                        relationships[payload["id"]] = payload
    except Exception as exc:  # Neo4j driver 的连接/认证/查询异常统一转成稳定 API 错误。
        if "Statement.SyntaxError" in str(exc) or "Variable `" in str(exc):
            raise KnowledgeGraphQueryError(str(exc)) from exc
        raise KnowledgeGraphError(str(exc)) from exc

    type_counts: dict[str, int] = {}
    for node in nodes.values():
        type_counts[node["type"]] = type_counts.get(node["type"], 0) + 1
    return {
        "data": {
            "nodes": list(nodes.values()),
            "relationships": list(relationships.values()),
            "type_counts": type_counts,
        },
        "meta": {
            "query": search_text,
            "node_type": selected_type,
            "focus_id": selected_focus,
            "date_from": selected_date_from,
            "date_to": selected_date_to,
            "limit": row_limit,
            "excluded_overview_labels": EXCLUDED_OVERVIEW_LABELS,
        },
    }
