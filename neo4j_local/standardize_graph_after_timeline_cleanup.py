"""将现有图谱切换到事件汇总模型；直接执行，不创建中间 JSON 或快照。"""
import os
from neo4j import GraphDatabase

URI = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
USER = os.getenv("NEO4J_USER", "neo4j")
PASSWORD = os.environ["NEO4J_PASSWORD"]
DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")


def main() -> None:
    driver = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    with driver.session(database=DATABASE) as session:
        statements = [
            "MATCH (n:Event) SET n.event_category = CASE WHEN n.event_category IS NOT NULL AND n.event_category <> 'uncategorized' THEN n.event_category WHEN toLower(coalesce(n.event_type, '')) CONTAINS 'report' OR toLower(coalesce(n.event_status, '')) CONTAINS 'statistic' THEN '财报' WHEN toLower(coalesce(n.event_type, '')) CONTAINS 'policy' THEN '政策' WHEN toLower(coalesce(n.event_type, '')) CONTAINS 'price' OR toLower(coalesce(n.event_type, '')) CONTAINS 'hog' THEN '产业数据' ELSE '其他' END",
            "MATCH (n:ImpactClaim) SET n.claim_category = coalesce(n.claim_category, 'impact_inference')",
            "MATCH ()-[r]->() WHERE NOT type(r) IN ['CONTAINS', 'AFFECTS', 'SUPPORTED_BY', 'ABOUT', 'OPPOSED_BY', 'EXPOSED_TO', 'RELATED_TO', 'DERIVED_FROM'] DELETE r",
        ]
        for statement in statements:
            session.run(statement).consume()
    driver.close()
    print("standardization_ok")


if __name__ == "__main__":
    main()
