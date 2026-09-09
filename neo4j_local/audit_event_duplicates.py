import os
from neo4j import GraphDatabase

driver = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", os.environ["NEO4J_PASSWORD"]))
with driver.session(database="neo4j") as s:
    print([dict(r) for r in s.run("MATCH (e:Event) RETURN coalesce(e.event_type, 'NULL') AS event_type, count(e) AS count ORDER BY count DESC")])
    for r in s.run("MATCH (e:Event) RETURN e.graph_id AS id,e.event_type AS event_type,e.event_date AS event_date,e.title AS title ORDER BY event_type,e.event_date"):
        print(repr(dict(r)))
driver.close()
