#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花顺板块成分 → Neo4j 全量同步
====================================
从 latest eligible 成分快照读取 513 板块 + 5220 股票，
MERGE 为 GraphNode:Sector/Stock 节点 + MEMBER_OF 关系。

用法：
    sync_sector_constituents.py --dry-run          # 只打印计划
    sync_sector_constituents.py --apply             # 执行写入
    sync_sector_constituents.py --cleanup-stale     # (dry-run) 列出空壳节点
    sync_sector_constituents.py --cleanup-stale --apply  # 删除空壳节点
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import duckdb
from neo4j import GraphDatabase


# ── 路径 ──────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_BASE = Path(r"D:\database\sector_information\constituent_snapshots_eligible")


# ── 常量 ──────────────────────────────────────────────
PW = os.environ.get("NEO4J_PASSWORD", "")
DRIVER = None
BATCH_SIZE = 500


def get_neo4j():
    global DRIVER
    if DRIVER is None:
        DRIVER = GraphDatabase.driver("bolt://127.0.0.1:7687", auth=("neo4j", PW))
    return DRIVER


# ── 工具 ──────────────────────────────────────────────
def latest_snapshot_path() -> Path:
    files = sorted(SNAPSHOT_BASE.glob("analysis_date=*/part-*.parquet"))
    if not files:
        raise SystemExit(f"错误：未找到成分快照（{SNAPSHOT_BASE}）")
    return files[-1]


def snapshot_date_from_path(path: Path) -> str:
    return path.parent.name.removeprefix("analysis_date=")


def log(msg: str, *args):
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}")
    if args:
        for a in args:
            print(f"       {a}")


# ── 索引 ──────────────────────────────────────────────
def ensure_indexes(*, apply: bool):
    log("确保索引：code 字段...")
    if not apply:
        log("  [DRY-RUN] 跳过索引创建")
        return
    with get_neo4j().session() as s:
        s.run("CREATE INDEX sector_code IF NOT EXISTS FOR (n:GraphNode) ON (n.code)")
        s.run("CREATE INDEX stock_code IF NOT EXISTS FOR (n:GraphNode) ON (n.code)")
    log("  索引已创建")


# ── 清理空壳节点 ────────────────────────────────────
def cleanup_stale(dry_run: bool):
    with get_neo4j().session() as s:
        # 空壳 Sector
        rows = s.run(
            "MATCH (sec:Sector) WHERE sec.graph_id IS NULL "
            "OPTIONAL MATCH (sec)-[r]-(n) "
            "RETURN sec.graph_id AS gid, sec.name AS nm, count(r) AS rels, count(DISTINCT n) AS neighbors"
        ).data()
        log(f"空壳 Sector（graph_id IS NULL）: {len(rows)} 个")
        stale_sector_gids = [r["gid"] for r in rows]

        # 空壳 Stock
        rows = s.run(
            "MATCH (st:Stock) WHERE st.graph_id IS NULL "
            "OPTIONAL MATCH (st)-[r]-(n) "
            "RETURN st.stock_code AS sc, count(r) AS rels, count(DISTINCT n) AS neighbors"
        ).data()
        log(f"空壳 Stock（graph_id IS NULL）: {len(rows)} 个")
        stale_stock_codes = [r["sc"] for r in rows]

        if dry_run:
            log("  [DRY-RUN] 添加 --apply 以清理上述节点")
            return

        # 删除空壳 Sector
        s.run("MATCH (sec:Sector) WHERE sec.graph_id IS NULL DETACH DELETE sec")
        log(f"  已删除空壳 Sector: {len(stale_sector_gids)}")

        # 删除空壳 Stock
        s.run("MATCH (st:Stock) WHERE st.graph_id IS NULL DETACH DELETE st")
        log(f"  已删除空壳 Stock: {len(stale_stock_codes)}")


# ── 全量同步 ────────────────────────────────────────
def sync_snapshot(dry_run: bool):
    path = latest_snapshot_path()
    snap_date = snapshot_date_from_path(path)
    log(f"最新快照: {snap_date}  ({path})")

    # ── 读取股票名称映射 ──
    universe_path = PROJECT_ROOT / "全市场股票代码" / "universe.parquet"
    name_map: dict[str, str] = {}
    if universe_path.is_file():
        conn = duckdb.connect(database=":memory:")
        rows = conn.execute("""
            SELECT
                UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS code,
                COALESCE(CAST(name AS VARCHAR), '') AS name
            FROM read_parquet(?)
            WHERE htsc_code IS NOT NULL
        """, [str(universe_path)]).fetchall()
        conn.close()
        name_map = {str(r[0]): str(r[1]) for r in rows}
        log(f"  股票名称映射: {len(name_map)} 条")

    # ── 读取数据 ──
    conn = duckdb.connect(database=":memory:")
    # 板块列表
    sectors = conn.execute("""
        SELECT DISTINCT
            UPPER(TRIM(CAST(sector_code AS VARCHAR))) AS code,
            COALESCE(CAST(sector_name AS VARCHAR), '') AS name,
            COALESCE(CAST(软件级别 AS VARCHAR), '') AS level
        FROM read_parquet(?)
        WHERE COALESCE(TRY_CAST(eligible AS BOOLEAN), TRUE)
          AND sector_code IS NOT NULL
        ORDER BY code
    """, [str(path)]).fetchall()

    # 股票列表（去重后的全量股票）
    stocks = conn.execute("""
        SELECT DISTINCT
            UPPER(TRIM(CAST(stock_code AS VARCHAR))) AS code,
            UPPER(TRIM(CAST(exchange AS VARCHAR))) AS exchange
        FROM read_parquet(?)
        WHERE COALESCE(TRY_CAST(eligible AS BOOLEAN), TRUE)
          AND stock_code IS NOT NULL
        ORDER BY code
    """, [str(path)]).fetchall()

    # 成分关系（sector → stock 一对多）
    memberships = conn.execute("""
        SELECT DISTINCT
            UPPER(TRIM(CAST(sector_code AS VARCHAR))) AS sector_code,
            UPPER(TRIM(CAST(stock_code AS VARCHAR))) AS stock_code,
            COALESCE(CAST(snapshot_id AS VARCHAR), '') AS snapshot_id
        FROM read_parquet(?)
        WHERE COALESCE(TRY_CAST(eligible AS BOOLEAN), TRUE)
          AND sector_code IS NOT NULL
          AND stock_code IS NOT NULL
        ORDER BY sector_code, stock_code
    """, [str(path)]).fetchall()

    conn.close()

    log(f"  板块: {len(sectors)} 个")
    log(f"  股票: {len(stocks)} 只")
    log(f"  成分: {len(memberships)} 行")

    with get_neo4j().session() as s:
        # ── 同步板块 ──
        log("阶段 1/3: 同步板块节点...")
        batch = []
        for code, name, level in sectors:
            cls_map = {"同花顺软件一级": "同花顺一级板块", "同花顺软件二级": "同花顺二级板块"}
            # 软件级别映射：概念/地域 885/886 也归为一级
            if code.startswith("885"):
                cls = "同花顺概念板块"
            elif code.startswith("886"):
                cls = "同花顺地域板块"
            elif code.startswith("882"):
                cls = "同花顺二级板块"
            else:
                cls = "同花顺一级板块"
            preferred = name  # 中文名
            batch.append({
                "code": code,
                "gid": f"sector:ths:{code.lower().replace('.', '_')}",
                "name": preferred,
                "cls": cls,
                "level": level,
            })
            if len(batch) >= BATCH_SIZE:
                _write_sectors(s, batch, dry_run)
                batch = []
        if batch:
            _write_sectors(s, batch, dry_run)

        # ── 同步股票 ──
        log("阶段 2/3: 同步股票节点...")
        batch = []
        for code, exchange in stocks:
            batch.append({
                "code": code,
                "gid": f"stock:{code}",
                "name": name_map.get(code, ""),
                "exchange": exchange,
            })
            if len(batch) >= BATCH_SIZE:
                _write_stocks(s, batch, dry_run)
                batch = []
        if batch:
            _write_stocks(s, batch, dry_run)

        # ── 同步成分关系 ──
        log("阶段 3/3: 同步 MEMBER_OF 关系...")
        batch = []
        for sector_code, stock_code, snapshot_id in memberships:
            batch.append({
                "sector_code": sector_code,
                "stock_code": stock_code,
                "snapshot_id": snapshot_id or f"snapshot_{snap_date}",
                "valid_from": snap_date,
            })
            if len(batch) >= BATCH_SIZE:
                _write_memberships(s, batch, dry_run)
                batch = []
        if batch:
            _write_memberships(s, batch, dry_run)

    log("同步完成。")


def _write_sectors(session, batch: list, dry_run: bool):
    if dry_run:
        return
    session.run("""
        UNWIND $batch AS row
        MERGE (n:GraphNode {code: row.code})
        ON CREATE SET
            n:Entity:Sector,
            n.graph_id = row.gid,
            n.name = row.name,
            n.classification_system = row.cls,
            n.level = row.level
        ON MATCH SET
            n:Sector,
            n:Entity,
            n.name = coalesce(n.name, row.name),
            n.classification_system = coalesce(n.classification_system, row.cls),
            n.level = coalesce(n.level, row.level)
        """, batch=batch)


def _write_stocks(session, batch: list, dry_run: bool):
    if dry_run:
        return
    session.run("""
        UNWIND $batch AS row
        MERGE (n:GraphNode {code: row.code})
        ON CREATE SET
            n:Entity:Stock,
            n.graph_id = row.gid,
            n.name = row.name,
            n.exchange = row.exchange
        ON MATCH SET
            n:Stock,
            n:Entity,
            n.name = coalesce(nullif(row.name, ''), n.name),
            n.exchange = coalesce(n.exchange, row.exchange)
        """, batch=batch)


def _write_memberships(session, batch: list, dry_run: bool):
    if dry_run:
        return
    session.run("""
        UNWIND $batch AS row
        MATCH (sector:GraphNode {code: row.sector_code})
        MATCH (stock:GraphNode {code: row.stock_code})
        MERGE (stock)-[r:MEMBER_OF]->(sector)
        SET
            r.snapshot_id = row.snapshot_id,
            r.valid_from = row.valid_from,
            r.relation_status = 'observed',
            r.fact_type = 'membership_snapshot'
        """, batch=batch)


# ── 主入口 ──────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="同花顺板块成分 → Neo4j 全量同步")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写入")
    parser.add_argument("--apply", action="store_true", help="执行写入")
    parser.add_argument("--cleanup-stale", action="store_true", help="清理空壳节点（无 graph_id 的 Sector/Stock）")
    args = parser.parse_args()

    if not PW:
        sys.exit("错误：NEO4J_PASSWORD 环境变量未设置")

    if args.cleanup_stale:
        log("=== 清理空壳节点 ===")
        cleanup_stale(dry_run=not args.apply)
        if not args.apply:
            log("提示：加 --apply 以执行清理")
        return

    apply = args.apply
    if not apply:
        log("=== DRY-RUN 模式 (加 --apply 执行) ===")
        log("")

    # 索引
    ensure_indexes(apply=apply)

    # 同步
    sync_snapshot(dry_run=not apply)

    if not apply:
        log("")
        log("=== DRY-RUN 完成，加 --apply 执行写入 ===")


if __name__ == "__main__":
    main()