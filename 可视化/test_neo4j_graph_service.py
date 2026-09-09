# -*- coding: utf-8 -*-
from datetime import date

import neo4j_graph_service
from neo4j_graph_service import (
    KnowledgeGraphQueryError,
    _annotation_payload,
    _coerce_iso_date,
    _coerce_limit,
    _node_payload,
    _serialize_value,
)


class FakeNode(dict):
    labels = {"GraphNode", "Entity", "Stock"}
    element_id = "4:test"


def test_serialize_nested_temporal_values() -> None:
    assert _serialize_value({"日期": date(2026, 8, 27), "值": [1, 2]}) == {
        "日期": "2026-08-27",
        "值": [1, 2],
    }


def test_limit_is_bounded_and_invalid_value_uses_default() -> None:
    assert _coerce_limit("1") == 10
    assert _coerce_limit("9999") == 300
    assert _coerce_limit("无效") == 120


def test_iso_date_is_normalized_and_invalid_values_are_ignored() -> None:
    assert _coerce_iso_date("2026-8-7") == ""
    assert _coerce_iso_date("2026-08-07") == "2026-08-07"
    assert _coerce_iso_date("2026-99-99") == ""


def test_node_uses_specific_business_label() -> None:
    payload = _node_payload(FakeNode(graph_id="STK_000001", name="平安银行"))
    assert payload["type"] == "Stock"
    assert payload["labels"] == ["Entity", "Stock"]
    assert payload["title"] == "平安银行"


def test_annotation_payload_keeps_chinese_content() -> None:
    node = FakeNode(annotation_id="annotation:test", label="政策催化", note="等待政策落地确认", target_id="stock:000001.SZ")
    payload = _annotation_payload(node)
    assert payload["label"] == "政策催化"
    assert payload["note"] == "等待政策落地确认"
    assert payload["target_id"] == "stock:000001.SZ"


def test_annotation_save_rejects_empty_content() -> None:
    try:
        neo4j_graph_service.save_knowledge_graph_annotation("stock:000001.SZ", "", "")
    except KnowledgeGraphQueryError as exc:
        assert "不能同时为空" in str(exc)
    else:
        raise AssertionError("空注释应被拒绝")


def test_focus_query_uses_only_defined_aliases(monkeypatch) -> None:
    executed: dict[str, str] = {}

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def run(self, cypher, **_params):
            executed["cypher"] = cypher
            return []

    class FakeDriver:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def session(self, **_kwargs):
            return FakeSession()

    monkeypatch.setattr(neo4j_graph_service.GraphDatabase, "driver", lambda *_args, **_kwargs: FakeDriver())
    neo4j_graph_service.query_knowledge_graph(focus_id="stock:002714.SZ")

    assert "WITH seed AS source, relationship, neighbor AS target" in executed["cypher"]
    assert "RETURN source, relationship, target" in executed["cypher"]
    assert "relationship.start_date" in executed["cypher"]
    assert "relationship.end_date" in executed["cypher"]
    assert "source.start_date" in executed["cypher"]
    assert "target.end_date" in executed["cypher"]


def test_search_query_uses_only_defined_aliases(monkeypatch) -> None:
    executed: dict[str, str] = {}

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def run(self, cypher, **_params):
            executed["cypher"] = cypher
            return []

    class FakeDriver:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def session(self, **_kwargs):
            return FakeSession()

    monkeypatch.setattr(neo4j_graph_service.GraphDatabase, "driver", lambda *_args, **_kwargs: FakeDriver())
    neo4j_graph_service.query_knowledge_graph(query="牧原")

    assert "WITH seed AS source, relationship, neighbor AS target" in executed["cypher"]
    assert "RETURN source, relationship, target" in executed["cypher"]
    assert "valueType(seed[key]) STARTS WITH 'LIST'" in executed["cypher"]
    assert "any(item IN seed[key]" in executed["cypher"]
