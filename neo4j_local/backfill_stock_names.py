"""按交易所证券代码从东方财富公开证券清单补全 Neo4j 股票简称。"""
import json
import re
import urllib.parse
import urllib.request
import os
from neo4j import GraphDatabase

BASE_PARAMS = {
    "fid": "f12", "po": 1, "pz": 100, "np": 1, "fltt": 2,
    "invt": 2, "fs": "m:0+t:6,m:0+t:80,m:0+t:81,m:1+t:2,m:1+t:23",
    "fields": "f12,f14",
}


def exchange(code: str) -> str:
    return "SH" if code.startswith(("6", "68")) else "BJ" if code.startswith(("4", "8", "92")) else "SZ"


def main() -> None:
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        raise RuntimeError("请先设置 NEO4J_PASSWORD 环境变量")
    driver = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", password))
    updated = 0
    unmatched = []
    with driver.session(database="neo4j") as session:
        rows = list(session.run("MATCH (n:Stock) WHERE n.name IS NULL OR trim(toString(n.name)) = '' OR n.name CONTAINS '待确认' OR n.name CONTAINS '\\uFFFD' RETURN n.graph_id AS id"))
        for row in rows:
            code = row["id"].split(":", 1)[-1].split(".", 1)[0]
            prefix = "sh" if exchange(code) == "SH" else "sz"
            request = urllib.request.Request(f"https://quote.eastmoney.com/{prefix}{code}.html", headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    html = response.read().decode("utf-8", errors="replace")
                match = re.search(r"<title>\s*([^<(]+)\(", html)
                name = match.group(1).strip() if match else None
            except Exception:
                name = None
            if name:
                session.run("MATCH (n:Stock {graph_id: $id}) SET n.name = $name, n.title = $name, n.name_status = 'verified_eastmoney', n.name_updated_at = datetime()", id=row["id"], name=name).consume()
                updated += 1
            else:
                unmatched.append(row["id"])
    driver.close()
    print(json.dumps({"candidate_count": len(rows), "updated": updated, "unmatched": unmatched}, ensure_ascii=False))


if __name__ == "__main__":
    main()
