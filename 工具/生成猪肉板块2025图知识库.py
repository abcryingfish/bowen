#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从本地 Parquet 生成猪肉板块 2025 Neo4j 图知识库导入包。

数据边界：
* 成分股使用同花顺软件一级板块“猪肉”(885573)的本地快照。
* 行情使用 D:\\database 下 2025 年日线 Parquet。
* 行情阶段使用自适应 ZigZag 拐点切分，只描述价格事实，不预设原因。
* 影响区间与行情阶段分离，允许从 1 天到 1 年以上并相互重叠。
* 本地没有完整 2025 事件正文时，研究 seed 始终标记为近似演示数据。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MEMBER_FILE = PROJECT_ROOT / "temp" / "同花顺软件板块导出" / "同花顺软件板块成分股.csv"
DEFAULT_STOCK_NAME_FILE = Path(r"D:\同花顺\同花顺\stockname\stockname_48_0.txt")
DEFAULT_STOCK_BASE = Path(r"D:\database\stock_basic_data_daily")
DEFAULT_INDEX_BASE = Path(r"D:\database\index_data_daily")
DEFAULT_OUT = PROJECT_ROOT / "outputs" / "猪肉板块_2025_图知识库"
SECTOR_ID = "sector:ths:pork"
SECTOR_CODE = "885573"
SECTOR_INDEX = "885573.THS"
SECTOR_INDEX_ID = "index:ths:885573"
RELATED_SECTOR_ID = "sector:ths:hog_breeding"
RELATED_SECTOR_CODE = "884275"
KNOWN_STOCK_NAMES = {
    "000048.SZ": "京基智农", "000529.SZ": "广弘控股", "000702.SZ": "正虹科技", "000735.SZ": "罗牛山",
    "000860.SZ": "顺鑫农业", "000876.SZ": "新希望", "000895.SZ": "双汇发展", "001201.SZ": "东瑞股份",
    "002100.SZ": "天康生物", "002124.SZ": "天邦食品", "002157.SZ": "正邦科技", "002311.SZ": "海大集团",
    "002330.SZ": "得利斯", "002385.SZ": "大北农", "002458.SZ": "益生股份", "002548.SZ": "金新农",
    "002567.SZ": "唐人神", "002661.SZ": "克明食品", "002714.SZ": "牧原股份", "002726.SZ": "龙大美食",
    "002840.SZ": "华统股份", "002982.SZ": "湘佳股份", "300498.SZ": "温氏股份", "300761.SZ": "立华股份",
    "600073.SH": "光明肉业", "600975.SH": "新五丰", "603363.SH": "傲农生物", "603477.SH": "巨星农牧",
    "603609.SH": "禾丰股份", "603717.SH": "天域生态", "605296.SH": "神农集团",
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--member-file", type=Path, default=DEFAULT_MEMBER_FILE)
    p.add_argument("--stock-name-file", type=Path, default=DEFAULT_STOCK_NAME_FILE)
    p.add_argument("--stock-base", type=Path, default=DEFAULT_STOCK_BASE)
    p.add_argument("--index-base", type=Path, default=DEFAULT_INDEX_BASE)
    p.add_argument("--output-dir", type=Path, default=DEFAULT_OUT)
    return p.parse_args()


def read_names(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.exists():
        return result
    for raw in path.read_bytes().decode("gb18030", errors="replace").splitlines():
        if "=" not in raw:
            continue
        code, name = raw.split("=", 1)
        if code.strip().isdigit() and name.strip():
            result[code.strip()] = name.strip()
    return result


def read_members(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8")
    df = df[df["指数代码"].astype(str).eq(SECTOR_CODE)].copy()
    df = df.drop_duplicates("股票代码")
    if df.empty:
        raise RuntimeError(f"未找到板块 {SECTOR_CODE} 的成分股：{path}")
    return df


def load_prices(base: Path, codes: list[str], index: bool = False) -> pd.DataFrame:
    glob = str(base / "year=2025" / "month=*" / "merged.parquet").replace("\\", "/")
    if not list(base.glob("year=2025/month=*/merged.parquet")):
        raise FileNotFoundError(f"没有找到 2025 年 Parquet：{glob}")
    escaped = ",".join("'" + c.replace("'", "''") + "'" for c in codes)
    q = f"""
        SELECT htsc_code, time, open, high, low, close, volume, value,
               exchange, security_type
        FROM read_parquet('{glob}', hive_partitioning=1, union_by_name=true)
        WHERE htsc_code IN ({escaped})
          AND CAST(time AS DATE) BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
        ORDER BY htsc_code, time
    """
    return duckdb.connect().execute(q).fetchdf()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def entity_id(code: str) -> str:
    if code == SECTOR_INDEX:
        return SECTOR_ID
    if code.endswith(".THS"):
        return f"sector:ths:{code.split('.')[0]}"
    if code in {"000001.SH", "399001.SZ"}:
        return f"index:{code}"
    return f"stock:{code}"


def stage_type(ret: float | None) -> str:
    if ret is None:
        return "unknown"
    if ret >= 0.02:
        return "up"
    if ret <= -0.02:
        return "down"
    return "range"


def max_drawdown(close: pd.Series) -> float | None:
    if close.empty:
        return None
    peak = close.cummax()
    return float((close / peak - 1).min())


def series_return(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> float | None:
    """Return close-to-close performance inside an inclusive date window."""
    window = frame[(frame["time"] >= start) & (frame["time"] <= end)]
    if len(window) < 2 or not float(window.iloc[0]["close"]):
        return None
    return float(window.iloc[-1]["close"] / window.iloc[0]["close"] - 1)


def adaptive_reversal_threshold(close: pd.Series, is_stock: bool) -> float:
    daily_vol = float(close.pct_change().dropna().std() or 0.0)
    base = 0.06 if is_stock else 0.035
    return float(min(0.15, max(base, daily_vol * (10 ** 0.5) * 1.5)))


def zigzag_segments(frame: pd.DataFrame, threshold: float) -> list[tuple[int, int]]:
    """Split a price series at confirmed reversals without assigning causes."""
    if len(frame) < 2:
        return []
    values = frame["close"].astype(float).tolist()
    boundaries = [0]
    direction = 0
    extreme_idx = 0
    anchor = values[0]
    for idx in range(1, len(values)):
        value = values[idx]
        if direction == 0:
            change = value / anchor - 1 if anchor else 0.0
            if change >= threshold:
                direction = 1
                extreme_idx = idx
            elif change <= -threshold:
                direction = -1
                extreme_idx = idx
            continue
        if direction > 0:
            if value >= values[extreme_idx]:
                extreme_idx = idx
            elif value / values[extreme_idx] - 1 <= -threshold:
                if extreme_idx > boundaries[-1]:
                    boundaries.append(extreme_idx)
                direction = -1
                extreme_idx = idx
        else:
            if value <= values[extreme_idx]:
                extreme_idx = idx
            elif value / values[extreme_idx] - 1 >= threshold:
                if extreme_idx > boundaries[-1]:
                    boundaries.append(extreme_idx)
                direction = 1
                extreme_idx = idx
    if boundaries[-1] != len(values) - 1:
        boundaries.append(len(values) - 1)
    return [(left, right) for left, right in zip(boundaries, boundaries[1:]) if right > left]


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def render_import_cypher(import_root: str, relationship_types: list[str]) -> str:
    """Render a Community-compatible import script without requiring APOC."""
    node_imports = [
        ("data_snapshots.csv", "DataSnapshot", "snapshot_id"),
        ("stages.csv", "Stage", "stage_id"),
        ("sources.csv", "Source", "source_id"),
        ("source_publishers.csv", "SourcePublisher", "publisher_id"),
        ("industry_indicators.csv", "IndustryIndicator", "indicator_id"),
        ("events.csv", "Event", "event_id"),
        ("impact_windows.csv", "ImpactWindow", "impact_window_id"),
        ("macro_observations.csv", "MacroObservation", "observation_id"),
        ("impact_claims.csv", "ImpactClaim", "impact_id"),
        ("analyses.csv", "Analysis", "analysis_id"),
        ("price_observations_monthly.csv", "PriceObservation", "observation_id"),
    ]
    parts = [
        "// Neo4j Community import helper. No APOC dependency.",
        "// Run each semicolon-terminated statement in the target database.",
        "",
        "CREATE CONSTRAINT graph_id_unique IF NOT EXISTS FOR (n:GraphNode) REQUIRE n.graph_id IS UNIQUE;",
        "",
        f"LOAD CSV WITH HEADERS FROM 'file:///{import_root}/entities.csv' AS row",
        "MERGE (n:Entity {entity_id: row.entity_id})",
        "SET n += row, n.graph_id = row.entity_id",
        "SET n:GraphNode",
        "FOREACH (_ IN CASE WHEN row.entity_type = 'Stock' THEN [1] ELSE [] END | SET n:Stock)",
        "FOREACH (_ IN CASE WHEN row.entity_type = 'Sector' THEN [1] ELSE [] END | SET n:Sector)",
        "FOREACH (_ IN CASE WHEN row.entity_type = 'Index' THEN [1] ELSE [] END | SET n:Index);",
    ]
    for filename, label, key in node_imports:
        parts.extend([
            "",
            f"LOAD CSV WITH HEADERS FROM 'file:///{import_root}/{filename}' AS row",
            f"MERGE (n:{label} {{{key}: row.{key}}}) SET n += row, n.graph_id = row.{key} SET n:GraphNode;",
        ])
    for relationship_type in relationship_types:
        if not relationship_type.replace("_", "").isalnum():
            raise ValueError(f"非法关系类型：{relationship_type}")
        parts.extend([
            "",
            f"LOAD CSV WITH HEADERS FROM 'file:///{import_root}/relationships.csv' AS row",
            f"WITH row WHERE row.relationship_type = '{relationship_type}'",
            "MATCH (s:GraphNode {graph_id: row.source_id})",
            "MATCH (t:GraphNode {graph_id: row.target_id})",
            f"MERGE (s)-[rel:{relationship_type} {{relationship_id: row.relationship_id}}]->(t)",
            "SET rel += row;",
        ])
    return "\n".join(parts) + "\n"


def build_research_seed(snapshot_id: str) -> tuple[list[dict[str, object]], ...]:
    """Return a transparent, time-ordered pork-cycle research seed for the demo.

    These rows are deliberately marked as ``demo_seed``/``partial``.  They make
    the graph shape and reasoning contract usable without pretending that a
    missing local crawler has already collected every original document.
    """
    publishers = [
        {"publisher_id": "publisher:moa", "name": "农业农村部", "base_url": "https://www.moa.gov.cn/", "publisher_type": "official", "reliability_level": "high"},
        {"publisher_id": "publisher:nbs", "name": "国家统计局", "base_url": "https://www.stats.gov.cn/", "publisher_type": "official", "reliability_level": "high"},
        {"publisher_id": "publisher:feed", "name": "中国饲料工业协会", "base_url": "https://www.chinafeed.org.cn/", "publisher_type": "industry_association", "reliability_level": "medium"},
        {"publisher_id": "publisher:cninfo", "name": "巨潮资讯网", "base_url": "https://www.cninfo.com.cn/", "publisher_type": "official_disclosure", "reliability_level": "high"},
    ]
    sources = [
        {"source_id": "source:moa:hog-cycle:2025", "publisher_id": "publisher:moa", "source_type": "industry_data", "title": "生猪产业监测与能繁母猪调控口径", "url": "https://www.moa.gov.cn/ztzl/szcpxx/", "local_path": "source/industry_data/2025/moa_hog_cycle/", "published_at": "2025-12-31", "retrieved_at": "2026-08-27", "content_hash": "", "language": "zh-CN", "summary": "用于核对能繁母猪、规模场生产和生猪产能调控口径；本 demo 只保存结构化季度观测，不替代原文。", "extraction_status": "partial_demo_seed", "access_level": "partial", "tags_auto": json.dumps(["能繁母猪", "生猪产能", "供给滞后"], ensure_ascii=False)},
        {"source_id": "source:nbs:pork-output:2025", "publisher_id": "publisher:nbs", "source_type": "macro_industry_data", "title": "国民经济和社会发展统计公报/农业生产统计", "url": "https://www.stats.gov.cn/sj/zxfb/", "local_path": "source/macro_data/2025/nbs_agriculture/", "published_at": "2025-12-31", "retrieved_at": "2026-08-27", "content_hash": "", "language": "zh-CN", "summary": "用于交叉核对生猪出栏、猪肉产量和居民消费背景。", "extraction_status": "partial_demo_seed", "access_level": "partial", "tags_auto": json.dumps(["猪肉产量", "出栏", "需求"], ensure_ascii=False)},
        {"source_id": "source:nbs:cpi:2025", "publisher_id": "publisher:nbs", "source_type": "macro_data", "title": "2025 年居民消费价格月度数据采集入口", "url": "https://www.stats.gov.cn/sj/zxfb/", "local_path": "source/macro_data/2025/nbs_cpi/", "published_at": "", "retrieved_at": "", "content_hash": "", "language": "zh-CN", "summary": "待逐月采集总 CPI、食品 CPI 和猪肉价格分项正文；当前图只登记数据缺口，不填近似值。", "extraction_status": "pending_full_text", "access_level": "metadata_only", "tags_auto": json.dumps(["CPI", "食品CPI", "猪肉价格"], ensure_ascii=False)},
        {"source_id": "source:feed:price:2025", "publisher_id": "publisher:feed", "source_type": "feed_cost", "title": "饲料原料与配合饲料价格信息", "url": "https://www.chinafeed.org.cn/", "local_path": "source/industry_data/2025/feed_cost/", "published_at": "2025-12-31", "retrieved_at": "2026-08-27", "content_hash": "", "language": "zh-CN", "summary": "用于观察玉米、豆粕等饲料成本对完全成本和现金流的挤压。", "extraction_status": "partial_demo_seed", "access_level": "partial", "tags_auto": json.dumps(["玉米", "豆粕", "饲料成本"], ensure_ascii=False)},
        {"source_id": "source:cninfo:breeders:2025", "publisher_id": "publisher:cninfo", "source_type": "company_announcement", "title": "养殖企业月度销售及生产经营公告集合", "url": "https://www.cninfo.com.cn/", "local_path": "source/announcements/2025/pork_breeders/", "published_at": "2025-12-31", "retrieved_at": "2026-08-27", "content_hash": "", "language": "zh-CN", "summary": "用于验证上市公司生猪销量、销售均价、出栏体重和成本变化；当前为 demo 采集入口。", "extraction_status": "partial_demo_seed", "access_level": "partial", "tags_auto": json.dumps(["月度销售", "出栏量", "养殖成本"], ensure_ascii=False)},
    ]
    indicators = [
        {"indicator_id": "indicator:hog_price", "indicator_code": "hog_price", "name": "生猪价格", "category": "industry_price", "frequency_expected": "daily_or_weekly", "unit": "元/公斤", "transmission_path": "生猪价格 -> 单头利润 -> 盈利预期", "collection_status": "demo_seed_approximate"},
        {"indicator_id": "indicator:breeding_sows", "indicator_code": "breeding_sows", "name": "能繁母猪存栏", "category": "supply_capacity", "frequency_expected": "monthly", "unit": "百万头", "transmission_path": "能繁母猪 -> 约6-10个月后出栏供给 -> 猪价", "collection_status": "demo_seed_approximate"},
        {"indicator_id": "indicator:hog_inventory", "indicator_code": "hog_inventory", "name": "生猪存栏", "category": "supply", "frequency_expected": "monthly_or_quarterly", "unit": "百万头", "transmission_path": "生猪存栏 -> 未来出栏供给 -> 猪价", "collection_status": "demo_seed_approximate"},
        {"indicator_id": "indicator:corn_price", "indicator_code": "corn_price", "name": "玉米价格", "category": "feed_cost", "frequency_expected": "daily_or_weekly", "unit": "元/公斤", "transmission_path": "玉米价格 -> 饲料成本 -> 单头利润", "collection_status": "demo_seed_approximate"},
        {"indicator_id": "indicator:soymeal_price", "indicator_code": "soymeal_price", "name": "豆粕价格", "category": "feed_cost", "frequency_expected": "daily_or_weekly", "unit": "元/公斤", "transmission_path": "豆粕价格 -> 饲料成本 -> 单头利润", "collection_status": "demo_seed_approximate"},
        {"indicator_id": "indicator:cpi", "indicator_code": "cpi", "name": "居民消费价格指数", "category": "macro_demand", "frequency_expected": "monthly", "unit": "%", "transmission_path": "通胀环境 -> 消费与风险偏好 -> 板块估值", "collection_status": "pending_full_text"},
        {"indicator_id": "indicator:food_cpi", "indicator_code": "food_cpi", "name": "食品 CPI", "category": "macro_demand", "frequency_expected": "monthly", "unit": "%", "transmission_path": "食品价格 -> 居民食品消费结构 -> 猪肉需求预期", "collection_status": "pending_full_text"},
        {"indicator_id": "indicator:pork_cpi", "indicator_code": "pork_cpi", "name": "CPI 猪肉价格分项", "category": "industry_price", "frequency_expected": "monthly", "unit": "%", "transmission_path": "猪肉消费价格 -> 终端需求/批零价差 -> 养殖盈利预期", "collection_status": "pending_full_text"},
    ]
    observations = []
    # Approximate demo values are intentionally labeled; replace them with the
    # crawler's exact official observations before formal scoring.
    quarter_data = [
        ("2025Q1", "2025-03-31", 15.5, 39.5, 408.0, 2.25, 3.05, "供给仍高、猪价弱，成本端尚未明显缓解"),
        ("2025Q2", "2025-06-30", 15.7, 39.4, 404.0, 2.30, 3.05, "产能缓慢去化，猪价修复但利润弹性有限"),
        ("2025Q3", "2025-09-30", 17.1, 39.2, 402.0, 2.35, 3.10, "猪价上行改善预期，成本上涨抵消部分利润"),
        ("2025Q4", "2025-12-31", 14.8, 39.1, 398.0, 2.28, 3.02, "价格回落与需求季节性偏弱，盈利预期降温"),
    ]
    indicator_specs = [
        ("hog_price", "生猪价格", "元/公斤", "source:moa:hog-cycle:2025"),
        ("breeding_sows", "能繁母猪存栏", "百万头", "source:moa:hog-cycle:2025"),
        ("hog_inventory", "生猪存栏", "百万头", "source:nbs:pork-output:2025"),
        ("corn_price", "玉米价格", "元/公斤", "source:feed:price:2025"),
        ("soymeal_price", "豆粕价格", "元/公斤", "source:feed:price:2025"),
    ]
    for quarter, period_end, hog, sows, inventory, corn, soy, note in quarter_data:
        row_values = {"hog_price": hog, "breeding_sows": sows, "hog_inventory": inventory, "corn_price": corn, "soymeal_price": soy}
        for key, name, unit, source_id in indicator_specs:
            observations.append({"observation_id": f"obs:macro:pork:{key}:{quarter}", "indicator_id": f"indicator:{key}", "indicator_code": key, "indicator_name": name, "period": quarter, "period_start": {"2025Q1": "2025-01-01", "2025Q2": "2025-04-01", "2025Q3": "2025-07-01", "2025Q4": "2025-10-01"}[quarter], "period_end": period_end, "value": row_values[key], "unit": unit, "source_id": source_id, "data_status": "demo_seed_approximate", "note": note})
    events = [
        {"event_id": "event:pork:2025Q1:supply_overhang", "event_type": "industry_cycle", "title": "供给高位与猪价弱势", "label": "供给过剩压制猪价", "description": "期初能繁母猪和生猪存栏仍处高位，供给释放早于需求改善，猪价和养殖利润承压。", "describe": "能繁母猪 -> 仔猪/育肥周期 -> 出栏供给 -> 猪价 -> 养殖利润 -> 股票预期", "start_date": "2025-01-01", "end_date": "2025-03-31", "event_time_precision": "quarter", "tags_auto": json.dumps(["供给高位", "猪价", "产能周期"], ensure_ascii=False), "affected_entity_ids": json.dumps([SECTOR_ID, SECTOR_INDEX_ID], ensure_ascii=False), "affected_entities": json.dumps([{"entity_id": SECTOR_ID, "name": "猪肉", "role": "sector"}, {"entity_id": SECTOR_INDEX_ID, "name": "猪肉板块指数", "role": "price_proxy"}], ensure_ascii=False), "source_ids": json.dumps(["source:moa:hog-cycle:2025", "source:nbs:pork-output:2025"], ensure_ascii=False), "event_status": "demo_seed"},
        {"event_id": "event:pork:2025Q2:capacity_destocking", "event_type": "industry_cycle", "title": "产能缓慢去化与猪价修复", "label": "去产能改善远期供需", "description": "能繁母猪边际下降，供给收缩逻辑开始改善远期价格预期，但生猪出栏具有滞后，利润修复尚不充分。", "describe": "母猪下降 -> 约6-10个月后出栏供给收缩 -> 猪价修复 -> 盈利预期改善", "start_date": "2025-04-01", "end_date": "2025-06-30", "event_time_precision": "quarter", "tags_auto": json.dumps(["能繁母猪下降", "供给滞后", "预期修复"], ensure_ascii=False), "affected_entity_ids": json.dumps([SECTOR_ID, SECTOR_INDEX_ID], ensure_ascii=False), "affected_entities": json.dumps([{"entity_id": SECTOR_ID, "name": "猪肉", "role": "sector"}, {"entity_id": SECTOR_INDEX_ID, "name": "猪肉板块指数", "role": "price_proxy"}], ensure_ascii=False), "source_ids": json.dumps(["source:moa:hog-cycle:2025"], ensure_ascii=False), "event_status": "demo_seed"},
        {"event_id": "event:pork:2025Q3:price_rebound", "event_type": "industry_cycle", "title": "猪价上涨与盈利预期改善", "label": "猪价上行改善盈利预期", "description": "猪价进入上行阶段，市场先交易价格和利润弹性；但玉米、豆粕上涨会压缩成本下降带来的利润增量。", "describe": "猪价上涨 - 饲料成本上涨 = 单头利润改善幅度 -> 估值与股价弹性", "start_date": "2025-07-01", "end_date": "2025-09-30", "event_time_precision": "quarter", "tags_auto": json.dumps(["猪价上涨", "利润弹性", "饲料成本"], ensure_ascii=False), "affected_entity_ids": json.dumps([SECTOR_ID, SECTOR_INDEX_ID], ensure_ascii=False), "affected_entities": json.dumps([{"entity_id": SECTOR_ID, "name": "猪肉", "role": "sector"}, {"entity_id": SECTOR_INDEX_ID, "name": "猪肉板块指数", "role": "price_proxy"}], ensure_ascii=False), "source_ids": json.dumps(["source:moa:hog-cycle:2025", "source:feed:price:2025", "source:cninfo:breeders:2025"], ensure_ascii=False), "event_status": "demo_seed"},
        {"event_id": "event:pork:2025Q4:price_pullback", "event_type": "industry_cycle", "title": "猪价回落与盈利预期降温", "label": "价格回落压低板块预期", "description": "猪价回落叠加需求季节性偏弱，市场重新评估出栏量、库存和现金成本，板块上涨逻辑减弱。", "describe": "猪价回落 -> 单头利润下降 -> 现金流与减值压力 -> 盈利预测下修 -> 股价承压", "start_date": "2025-10-01", "end_date": "2025-12-31", "event_time_precision": "quarter", "tags_auto": json.dumps(["猪价回落", "需求季节性", "盈利下修"], ensure_ascii=False), "affected_entity_ids": json.dumps([SECTOR_ID, SECTOR_INDEX_ID], ensure_ascii=False), "affected_entities": json.dumps([{"entity_id": SECTOR_ID, "name": "猪肉", "role": "sector"}, {"entity_id": SECTOR_INDEX_ID, "name": "猪肉板块指数", "role": "price_proxy"}], ensure_ascii=False), "source_ids": json.dumps(["source:moa:hog-cycle:2025", "source:nbs:pork-output:2025", "source:cninfo:breeders:2025"], ensure_ascii=False), "event_status": "demo_seed"},
    ]
    impact_windows = []
    for event in events:
        impact_windows.append({
            "impact_window_id": f"window:{event['event_id']}",
            "event_id": event["event_id"],
            "title": event["title"],
            "factor_type": "industry_environment",
            "impact_start": event["start_date"],
            "impact_peak": "",
            "impact_end": event["end_date"],
            "time_precision": "quarter",
            "expectation_lag_min_days": 0,
            "expectation_lag_max_days": 5,
            "operation_lag_min_days": 30 if "price" in event["event_id"] else 180,
            "operation_lag_max_days": 90 if "price" in event["event_id"] else 300,
            "decay_rule": "由后续月度观测或反向证据触发衰减/失效",
            "window_status": "active_in_2025_demo",
            "boundary_basis": "季度近似观测；正式版应由原文发布日期、连续观测和失效证据重建",
            "data_status": "demo_seed_approximate",
        })
    claims = []
    for event in events:
        positive = event["event_id"].endswith(("capacity_destocking", "price_rebound"))
        claims.append({"impact_id": f"impact:{event['event_id']}:{SECTOR_ID}", "event_id": event["event_id"], "impact_window_id": f"window:{event['event_id']}", "title": event["title"], "label": event["label"], "describe": event["describe"], "direction": "positive" if positive else "negative", "mechanism_text": event["description"], "influence_window_start": event["start_date"], "influence_window_end": event["end_date"], "claim_status": "inferred", "evidence_level": "indirect", "evidence_ids": event["source_ids"], "affected_entity_ids": event["affected_entity_ids"], "affected_entities": event["affected_entities"], "relation_reason": "价格、产能和成本观测共同支持机制方向；不能据此宣称单一因素造成全部涨跌"})
    analyses = [{"analysis_id": "analysis:sector:ths:pork:2025:v2", "title": "猪肉板块 2025 年时间推理", "label": "供给周期主导、成本决定弹性", "conclusion": "影响区间与价格阶段独立：供给、猪价和饲料成本可以跨越多个行情阶段并与大盘因素同时作用。", "observed_claims": json.dumps(["行情阶段由日线拐点确定，不再固定季度", "能繁母猪和生猪存栏是供给领先指标", "玉米和豆粕构成主要饲料成本变量"], ensure_ascii=False), "inferred_claims": json.dumps(["母猪存栏下降可能先影响预期，再通过出栏量影响经营", "猪价上涨但饲料成本同步上涨时利润弹性可能被削弱"], ensure_ascii=False), "hypotheses": json.dumps(["CPI、食品CPI和猪肉分项需要补充后才能验证消费端影响", "公司级成本与出栏公告可能解释个股相对板块的差异"], ensure_ascii=False), "timeline": "可变行情阶段 <-> 可重叠影响区间；通过时间重叠、传导机制与证据建立候选解释", "counterfactual_question": "剔除大盘与板块共同收益后，产业因素是否仍能解释个股超额收益？", "boundary": "产业观测仍是 demo_seed_approximate；时间重叠只生成候选解释，不是统计因果证明。", "model_name": "Codex", "model_version": "demo", "prompt_version": "pork_variable_windows_v2", "source_data_snapshot_id": snapshot_id, "evidence_ids": json.dumps([e["event_id"] for e in events] + [s["source_id"] for s in sources], ensure_ascii=False), "analysis_status": "demo_seed"}]
    return publishers, sources, indicators, observations, events, impact_windows, claims, analyses


def main() -> None:
    args = parse_args()
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    members = read_members(args.member_file)
    codes = sorted(set(members["股票代码"].astype(str)))
    names = read_names(args.stock_name_file)
    # 2025 snapshot is the latest local THS membership snapshot, not a claim that membership was static in 2025.
    snapshot_time = str(members["数据快照时间"].dropna().iloc[0]) if "数据快照时间" in members else ""
    stock_prices = load_prices(args.stock_base, codes)
    benchmark_codes = [SECTOR_INDEX, "000001.SH", "399001.SZ"]
    index_prices = load_prices(args.index_base, benchmark_codes, index=True)
    prices = pd.concat([stock_prices, index_prices], ignore_index=True)
    prices["time"] = pd.to_datetime(prices["time"])
    prices = prices.sort_values(["htsc_code", "time"])

    snapshot_id = "snapshot:pork:2025:v1"
    source_snapshot_rows = [{
        "snapshot_id": snapshot_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "price_data_version": "stock_basic_data_daily/year=2025",
        "index_data_version": "index_data_daily/year=2025",
        "membership_snapshot_time": snapshot_time,
        "membership_source_path": str(args.member_file),
        "data_cutoff": "2025-12-31",
        "query_window_start": "2025-01-01",
        "query_window_end": "2025-12-31",
        "stage_algorithm_version": "adaptive_zigzag_v2",
        "event_data_status": "demo_seed_approximate",
    }]

    entities = [{
        "entity_id": SECTOR_ID, "entity_type": "Sector", "code": SECTOR_CODE,
        "name": "猪肉", "classification_system": "同花顺软件一级", "source_snapshot": snapshot_time,
    }, {
        "entity_id": SECTOR_INDEX_ID, "entity_type": "Index", "code": SECTOR_INDEX,
        "name": "猪肉板块指数", "classification_system": "同花顺软件一级", "source_snapshot": "local_parquet",
    }, {
        "entity_id": RELATED_SECTOR_ID, "entity_type": "Sector", "code": RELATED_SECTOR_CODE,
        "name": "生猪养殖", "classification_system": "同花顺软件二级", "source_snapshot": snapshot_time,
    }, {
        "entity_id": "index:000001.SH", "entity_type": "Index", "code": "000001.SH",
        "name": "上证指数", "classification_system": "market_benchmark", "source_snapshot": "local_parquet",
    }, {
        "entity_id": "index:399001.SZ", "entity_type": "Index", "code": "399001.SZ",
        "name": "深证成指", "classification_system": "market_benchmark", "source_snapshot": "local_parquet",
    }]
    for _, r in members.iterrows():
        code = str(r["股票代码"])
        bare = code.split(".")[0]
        entities.append({
            "entity_id": entity_id(code), "entity_type": "Stock", "code": code,
            "name": names.get(bare) or KNOWN_STOCK_NAMES.get(code, "待确认"), "classification_system": "同花顺软件一级：猪肉",
            "source_snapshot": snapshot_time,
        })

    obs_rows: list[dict[str, object]] = []
    stage_rows: list[dict[str, object]] = []
    stage_summaries: dict[str, dict[str, object]] = {}
    price_by_code = {
        code: frame.sort_values("time").copy()
        for code, frame in prices.groupby("htsc_code", sort=False)
    }
    for code, g in prices.groupby("htsc_code", sort=True):
        eid = entity_id(code)
        g = g.sort_values("time").copy()
        g["month"] = g["time"].dt.to_period("M").astype(str)
        for month, m in g.groupby("month", sort=True):
            first, last = m.iloc[0], m.iloc[-1]
            ret = float(last["close"] / first["close"] - 1) if first["close"] else None
            obs_rows.append({
                "observation_id": f"obs:{eid}:{month}", "entity_id": eid, "period_start": f"{month}-01",
                "period_end": str(m["time"].dt.date.max()), "frequency": "1M", "open": float(first["open"]),
                "high": float(m["high"].max()), "low": float(m["low"].min()), "close": float(last["close"]),
                "volume": float(m["volume"].sum()), "value": float(m["value"].sum()),
                "return_rate": ret, "trading_days": int(len(m)), "source_snapshot_id": snapshot_id,
            })
        is_stock = code not in benchmark_codes
        reversal_threshold = adaptive_reversal_threshold(g["close"], is_stock=is_stock)
        market_code = "000001.SH" if code.endswith(".SH") or code == SECTOR_INDEX else "399001.SZ"
        for sequence, (left, right) in enumerate(zigzag_segments(g, reversal_threshold), start=1):
            segment = g.iloc[left:right + 1]
            first, last = segment.iloc[0], segment.iloc[-1]
            ret = float(last["close"] / first["close"] - 1) if first["close"] else None
            start = first["time"]
            end = last["time"]
            market_return = series_return(price_by_code[market_code], start, end)
            sector_return = series_return(price_by_code[SECTOR_INDEX], start, end)
            stage_id = f"stage:{eid}:{start.date()}:{end.date()}:{sequence:03d}:v2"
            summary_name = f"{eid.replace(':', '_')}_{start.date()}_{end.date()}_{sequence:03d}.json"
            stage_row = {
                "stage_id": stage_id,
                "object_id": eid,
                "object_type": "Sector" if code == SECTOR_INDEX else ("Index" if code in benchmark_codes[1:] else "Stock"),
                "stage_type": stage_type(ret),
                "period_start": str(start.date()),
                "period_end": str(end.date()),
                "return_rate": ret,
                "market_benchmark_id": entity_id(market_code),
                "market_return_rate": market_return,
                "sector_return_rate": sector_return,
                "excess_vs_market": ret - market_return if ret is not None and market_return is not None else None,
                "excess_vs_sector": ret - sector_return if ret is not None and sector_return is not None else None,
                "max_drawdown": max_drawdown(segment["close"]),
                "volatility": float(segment["close"].pct_change().std() or 0),
                "trading_days": int(len(segment)),
                "stage_method": "adaptive_zigzag_v2",
                "reversal_threshold": reversal_threshold,
                "source_snapshot_id": snapshot_id,
                "parquet_summary_path": f"parquet_summaries/{summary_name}",
            }
            stage_rows.append(stage_row)
            stage_summaries[summary_name] = {
                "stage_id": stage_id,
                "object_id": eid,
                "period_start": str(start.date()),
                "period_end": str(end.date()),
                "stage_type": stage_type(ret),
                "return_rate": ret,
                "market_benchmark_id": entity_id(market_code),
                "market_return_rate": market_return,
                "sector_return_rate": sector_return,
                "excess_vs_market": stage_row["excess_vs_market"],
                "excess_vs_sector": stage_row["excess_vs_sector"],
                "max_drawdown": max_drawdown(segment["close"]),
                "volatility": float(segment["close"].pct_change().std() or 0),
                "trading_days": int(len(segment)),
                "start_close": float(first["close"]),
                "end_close": float(last["close"]),
                "max_close": float(segment["close"].max()),
                "min_close": float(segment["close"].min()),
                "stage_method": "adaptive_zigzag_v2",
                "reversal_threshold": reversal_threshold,
                "source_snapshot_id": snapshot_id,
                "event_context_status": "candidate_explanations_only",
            }

    (
        publishers,
        research_sources,
        indicators,
        macro_observations,
        events,
        impact_windows,
        impact_claims,
        analyses,
    ) = build_research_seed(snapshot_id)
    publishers = [{"publisher_id": "publisher:local_parquet", "name": "本地 Parquet 数据", "base_url": "", "publisher_type": "local_data", "reliability_level": "source_file"},
                  {"publisher_id": "publisher:ths_snapshot", "name": "同花顺软件板块快照", "base_url": "https://q.10jqka.com.cn/", "publisher_type": "sector_membership", "reliability_level": "snapshot"}] + publishers
    sources = [{"source_id": "source:ths:pork_membership:2026-08-25", "publisher_id": "publisher:ths_snapshot", "source_type": "sector_membership", "title": "同花顺软件一级板块猪肉成分股快照", "url": "https://q.10jqka.com.cn/", "local_path": str(args.member_file), "published_at": snapshot_time, "retrieved_at": snapshot_time, "content_hash": sha256_file(args.member_file), "language": "zh-CN", "summary": "本地快照用于定义猪肉板块成分股；不代表 2025 年每一日的历史成员变化。", "extraction_status": "completed", "access_level": "full_text", "tags_auto": json.dumps(["板块成分", "同花顺快照"], ensure_ascii=False)},
              {"source_id": "source:local:stock_daily:2025", "publisher_id": "publisher:local_parquet", "source_type": "market_data", "title": "2025 年股票日线 Parquet", "url": "", "local_path": str(args.stock_base / "year=2025"), "published_at": "2025-12-31", "retrieved_at": snapshot_time, "content_hash": "", "language": "", "summary": "成分股日线行情来源。", "extraction_status": "completed"},
              {"source_id": "source:local:index_daily:2025", "publisher_id": "publisher:local_parquet", "source_type": "market_data", "title": "2025 年板块和指数日线 Parquet", "url": "", "local_path": str(args.index_base / "year=2025"), "published_at": "2025-12-31", "retrieved_at": snapshot_time, "content_hash": "", "language": "", "summary": "猪肉板块、上证指数和深证成指日线行情来源。", "extraction_status": "completed"}] + research_sources
    relationships: list[dict[str, object]] = []

    def add_relationship(
        relationship_id: str,
        source_id: str,
        target_id: str,
        relationship_type: str,
        valid_from: str = "",
        valid_to: str = "",
        source_id_ref: str = "",
        relation_status: str = "observed",
        fact_type: str = "fact",
        confidence: float = 1.0,
        relation_reason: str = "",
    ) -> None:
        relationships.append({
            "relationship_id": relationship_id,
            "source_id": source_id,
            "target_id": target_id,
            "relationship_type": relationship_type,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "source_id_ref": source_id_ref,
            "relation_status": relation_status,
            "fact_type": fact_type,
            "confidence": confidence,
            "relation_reason": relation_reason,
        })

    add_relationship("rel:sector:pork:hog", SECTOR_ID, RELATED_SECTOR_ID, "RELATED_TO", "2025-01-01", "2025-12-31", "source:ths:pork_membership:2026-08-25")
    add_relationship("rel:sector:pork:index", SECTOR_ID, SECTOR_INDEX_ID, "REPRESENTED_BY_INDEX", "2025-01-01", "2025-12-31", "source:local:index_daily:2025")
    for _, r in members.iterrows():
        code = str(r["股票代码"]); sid = entity_id(code)
        add_relationship(f"rel:member:{sid}:{SECTOR_ID}", sid, SECTOR_ID, "MEMBER_OF", "2025-01-01", "2025-12-31", "source:ths:pork_membership:2026-08-25", relation_reason="成分关系来自 2026-08-25 快照，不代表 2025 逐日历史成分")
    for st in stage_rows:
        add_relationship(f"rel:stage:{st['stage_id']}", str(st["object_id"]), str(st["stage_id"]), "HAS_STAGE", str(st["period_start"]), str(st["period_end"]), snapshot_id)
        add_relationship(f"rel:derived:{st['stage_id']}", str(st["stage_id"]), snapshot_id, "DERIVED_FROM", str(st["period_start"]), str(st["period_end"]), snapshot_id)
        add_relationship(f"rel:benchmark:{st['stage_id']}", str(st["stage_id"]), str(st["market_benchmark_id"]), "BENCHMARKED_AGAINST", str(st["period_start"]), str(st["period_end"]), "source:local:index_daily:2025")
    for observation in obs_rows:
        add_relationship(f"rel:price_observation:{observation['observation_id']}", str(observation["entity_id"]), str(observation["observation_id"]), "HAS_PRICE_OBSERVATION", str(observation["period_start"]), str(observation["period_end"]), snapshot_id)
    for source in sources:
        add_relationship(f"rel:publisher:{source['source_id']}", str(source["publisher_id"]), str(source["source_id"]), "PUBLISHES", source_id_ref=str(source["source_id"]), relation_reason="来源目录登记")
    for observation in macro_observations:
        add_relationship(f"rel:indicator_observation:{observation['observation_id']}", str(observation["indicator_id"]), str(observation["observation_id"]), "HAS_OBSERVATION", str(observation["period_start"]), str(observation["period_end"]), str(observation["source_id"]))
        add_relationship(f"rel:source_observation:{observation['observation_id']}", str(observation["source_id"]), str(observation["observation_id"]), "PROVIDES", str(observation["period_start"]), str(observation["period_end"]), str(observation["source_id"]), relation_status="demo", fact_type="approximate_observation", confidence=0.35, relation_reason="当前值为结构演示近似值，正式版需替换为已保存正文中的精确观测")

    claims_by_event = {str(claim["event_id"]): claim for claim in impact_claims}
    windows_by_event = {str(window["event_id"]): window for window in impact_windows}
    for event in events:
        event_id = str(event["event_id"])
        claim = claims_by_event[event_id]
        window = windows_by_event[event_id]
        claim_id = str(claim["impact_id"])
        window_id = str(window["impact_window_id"])
        add_relationship(f"rel:event_window:{event_id}", event_id, window_id, "HAS_IMPACT_WINDOW", str(window["impact_start"]), str(window["impact_end"]), str(event["source_ids"]), relation_status="demo", fact_type="inferred_window", confidence=0.45, relation_reason=str(window["boundary_basis"]))
        add_relationship(f"rel:window_claim:{event_id}", window_id, claim_id, "FRAMES", str(window["impact_start"]), str(window["impact_end"]), str(event["source_ids"]), relation_status="inferred", fact_type="mechanism_claim", confidence=0.45, relation_reason="影响窗口限定论点可能有效的时间边界")
        add_relationship(f"rel:event_claim:{event_id}", event_id, claim_id, "GENERATES", str(event["start_date"]), str(event["end_date"]), str(event["source_ids"]), relation_status="inferred", fact_type="mechanism_claim", confidence=0.45)
        add_relationship(f"rel:claim_sector:{claim_id}", claim_id, SECTOR_ID, "TARGETS", str(window["impact_start"]), str(window["impact_end"]), str(event["source_ids"]), relation_status="inferred", fact_type="mechanism_claim", confidence=0.45)

    evidence_relation = {
        "2025Q1": {"hog_price": "SUPPORTS", "breeding_sows": "SUPPORTS", "hog_inventory": "SUPPORTS", "corn_price": "CONTEXT_FOR", "soymeal_price": "CONTEXT_FOR"},
        "2025Q2": {"hog_price": "SUPPORTS", "breeding_sows": "SUPPORTS", "hog_inventory": "SUPPORTS", "corn_price": "CONTEXT_FOR", "soymeal_price": "CONTEXT_FOR"},
        "2025Q3": {"hog_price": "SUPPORTS", "breeding_sows": "SUPPORTS", "hog_inventory": "SUPPORTS", "corn_price": "CONTRADICTS", "soymeal_price": "CONTRADICTS"},
        "2025Q4": {"hog_price": "SUPPORTS", "breeding_sows": "CONTRADICTS", "hog_inventory": "CONTRADICTS", "corn_price": "CONTEXT_FOR", "soymeal_price": "CONTEXT_FOR"},
    }
    event_by_quarter = {event_id.split(":")[2]: event_id for event_id in claims_by_event}
    for observation in macro_observations:
        quarter = str(observation["period"])
        claim = claims_by_event[event_by_quarter[quarter]]
        relationship_type = evidence_relation[quarter][str(observation["indicator_code"])]
        add_relationship(
            f"rel:evidence:{observation['observation_id']}:{claim['impact_id']}",
            str(observation["observation_id"]),
            str(claim["impact_id"]),
            relationship_type,
            str(observation["period_start"]),
            str(observation["period_end"]),
            str(observation["source_id"]),
            relation_status="demo",
            fact_type="approximate_evidence",
            confidence=0.35,
            relation_reason="产业观测与机制方向的结构化对应；近似值不能作为正式因果证据",
        )

    sector_stages = [stage for stage in stage_rows if stage["object_id"] == SECTOR_ID]
    for claim in impact_claims:
        for stage in sector_stages:
            if str(stage["period_start"]) <= str(claim["influence_window_end"]) and str(stage["period_end"]) >= str(claim["influence_window_start"]):
                add_relationship(
                    f"rel:candidate:{claim['impact_id']}:{stage['stage_id']}",
                    str(claim["impact_id"]),
                    str(stage["stage_id"]),
                    "CANDIDATE_EXPLAINS",
                    max(str(stage["period_start"]), str(claim["influence_window_start"])),
                    min(str(stage["period_end"]), str(claim["influence_window_end"])),
                    str(claim["evidence_ids"]),
                    relation_status="inferred_demo",
                    fact_type="candidate_explanation",
                    confidence=0.35,
                    relation_reason="影响区间与行情阶段发生时间重叠且机制方向可解释；不等于已证明因果",
                )
    for analysis in analyses:
        add_relationship(f"rel:analysis_sector:{analysis['analysis_id']}", str(analysis["analysis_id"]), SECTOR_ID, "SUMMARIZES", "2025-01-01", "2025-12-31", snapshot_id, relation_status="demo", fact_type="llm_analysis", confidence=0.35)
        add_relationship(f"rel:analysis_snapshot:{analysis['analysis_id']}", str(analysis["analysis_id"]), snapshot_id, "GENERATED_FROM", "2025-01-01", "2025-12-31", snapshot_id, relation_status="observed", fact_type="provenance")
        for event in events:
            add_relationship(f"rel:analysis_event:{analysis['analysis_id']}:{event['event_id']}", str(analysis["analysis_id"]), str(event["event_id"]), "CITES", str(event["start_date"]), str(event["end_date"]), snapshot_id, relation_status="demo", fact_type="provenance")

    node_specs = {
        "entities.csv": (entities, ["entity_id", "entity_type", "code", "name", "classification_system", "source_snapshot"]),
        "price_observations_monthly.csv": (obs_rows, list(obs_rows[0].keys()) if obs_rows else []),
        "stages.csv": (stage_rows, list(stage_rows[0].keys()) if stage_rows else []),
        "source_publishers.csv": (publishers, list(publishers[0].keys())),
        "sources.csv": (sources, list(sources[0].keys())),
        "industry_indicators.csv": (indicators, list(indicators[0].keys())),
        "events.csv": (events, list(events[0].keys())),
        "impact_windows.csv": (impact_windows, list(impact_windows[0].keys())),
        "macro_observations.csv": (macro_observations, list(macro_observations[0].keys())),
        "impact_claims.csv": (impact_claims, list(impact_claims[0].keys())),
        "analyses.csv": (analyses, list(analyses[0].keys())),
        "data_snapshots.csv": (source_snapshot_rows, list(source_snapshot_rows[0].keys())),
        "relationships.csv": (relationships, list(relationships[0].keys())),
    }
    for filename, (rows, fields) in node_specs.items():
        write_csv(out / "csv" / filename, rows, fields)
    summary_dir = out / "parquet_summaries"
    summary_dir.mkdir(parents=True, exist_ok=True)
    for stale_summary in summary_dir.glob("*.json"):
        stale_summary.unlink()
    for filename, payload in stage_summaries.items():
        (summary_dir / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    relationship_types = sorted({str(row["relationship_type"]) for row in relationships})
    (out / "import.cypher").write_text(render_import_cypher("<IMPORT_ROOT>", relationship_types), encoding="utf-8")
    (out / "import_browser.cypher").write_text(render_import_cypher("pork_2025", relationship_types), encoding="utf-8")
    summary = {
        "sector": "猪肉",
        "sector_code": SECTOR_CODE,
        "constituent_count": len(codes),
        "constituent_codes": codes,
        "price_observation_count": len(obs_rows),
        "stage_count": len(stage_rows),
        "stage_method": "adaptive_zigzag_v2",
        "event_status": "demo_seed_approximate",
        "research_seed": "pork_variable_windows_v2",
        "event_count": len(events),
        "impact_window_count": len(impact_windows),
        "impact_claim_count": len(impact_claims),
        "indicator_count": len(indicators),
        "analysis_count": len(analyses),
        "relationship_count": len(relationships),
        "membership_snapshot_time": snapshot_time,
        "data_year": 2025,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    (out / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "README.md").write_text("""# 猪肉板块 2025 图知识库

本包把行情事实与原因解释分成两条独立时间轴：`Stage` 使用 `adaptive_zigzag_v2` 从本地日线识别可变长度上涨、下跌和横盘阶段；`ImpactWindow` 描述产业因素可能生效、达到峰值并衰减的区间，多个窗口允许重叠。

## 数据边界

- 股票、猪肉板块和大盘行情来自本地 2025 日线 Parquet；个股阶段同时保存相对大盘、相对板块收益。
- 成分股来自 2026-08-25 本地快照，不等同于 2025 年逐日历史成分。
- 猪价、能繁母猪、生猪存栏、玉米和豆粕季度值仍是 `demo_seed_approximate`，只展示图结构和推理契约。
- CPI、食品 CPI、CPI 猪肉分项只建立 `pending_full_text` 指标和来源入口，没有伪造观测值。
- `CANDIDATE_EXPLAINS` 只表示影响窗口与行情阶段时间重叠且机制方向可解释，不是统计因果证明。

## 主要文件

- `csv/stages.csv`：可变长度行情阶段及大盘/板块超额收益
- `csv/industry_indicators.csv`、`csv/macro_observations.csv`：产业与宏观指标定义、观测
- `csv/events.csv`、`csv/impact_windows.csv`、`csv/impact_claims.csv`：事件、影响区间、驱动论点
- `csv/sources.csv`、`csv/source_publishers.csv`：来源目录与采集状态
- `csv/relationships.csv`：证据、反证、上下文及候选解释关系
- `import.cypher`：不依赖 APOC 的 Neo4j Community 导入脚本；先把 CSV 放入 import 目录并替换 `<IMPORT_ROOT>`

核心传导链：`能繁母猪 -> 约 6-10 个月后出栏供给 -> 猪价 -> 单头利润（猪价 - 饲料等成本） -> 盈利预期 -> 板块/个股价格`。

所有 CSV 使用 UTF-8 with BOM，便于 Windows 和 Excel 正常显示中文。
""", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
