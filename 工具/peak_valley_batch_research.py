# -*- coding: utf-8 -*-
"""波峰波谷事件关联研究 — 批量处理 Pipeline。

流程：
1. 读取目标标的的 v2_signal_peak_valley 信号
2. 跳过已处理的标的
3. 搜索关键事件（proxy_search）
4. 为每个信号撰写描述
5. 落盘 Parquet
6. 对照九阳股份标准输出质量报告

用法：
    .venv\Scripts\python.exe 工具\peak_valley_batch_research.py --code 600519.SH       # 单只
    .venv\Scripts\python.exe 工具\peak_valley_batch_research.py --batch hs300           # 批量
    .venv\Scripts\python.exe 工具\peak_valley_batch_research.py --batch 881             # 板块
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pandas as pd

# 添加 proxy_search 到路径
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "common_utils" / "proxy_search"))
from proxy_search import Session

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
SIGNAL_BASE = r"D:\database\signal_daily"
SIGNAL_FACTOR = "v2_signal_peak_valley"
OUTPUT_BASE = r"D:\database\peak_valley_events"
UNIVERSE_CSV = PROJECT_ROOT / "全市场股票代码" / "stock_universe.csv"  # 如有

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

# 九阳股份标准（用于对比）
JIUYANG_STANDARD = {
    "total_signals": 122,
    "confirmed_ratio": 0.12,  # 15/122
    "category_dist": {"宏观环境": 0.40, "公司基本面": 0.35, "技术面": 0.20, "舆情炒作": 0.05},
}

# ---------------------------------------------------------------------------
# 1. 信号读取
# ---------------------------------------------------------------------------
def load_signals(code: str, signal_base: str = SIGNAL_BASE) -> pd.DataFrame:
    """读取股票的所有 v2_signal_peak_valley 信号。"""
    pattern = str(Path(signal_base) / f"factor={SIGNAL_FACTOR}" / "year=*" / "month=*" / "merged.parquet")
    pattern = pattern.replace("\\", "/")
    con = duckdb.connect()
    try:
        sql = f"""
        SELECT time::DATE AS signal_date, value
        FROM read_parquet('{pattern}', hive_partitioning=true, union_by_name=true)
        WHERE htsc_code = '{code}' AND value != 0
        ORDER BY signal_date
        """
        df = con.execute(sql).df()
    finally:
        con.close()
    if df.empty:
        return df
    df["signal_type"] = df["value"].map({1.0: "peak", -1.0: "valley"})
    df["htsc_code"] = code
    return df[["htsc_code", "signal_date", "signal_type"]]


def check_existing(code: str) -> bool:
    """检查是否已有该标的的事件数据。"""
    if not os.path.exists(OUTPUT_BASE):
        return False
    con = duckdb.connect()
    try:
        pattern = str(Path(OUTPUT_BASE) / "year=*" / "month=*" / "merged.parquet").replace("\\", "/")
        sql = f"""
        SELECT COUNT(*) FROM read_parquet('{pattern}', hive_partitioning=true, union_by_name=true)
        WHERE htsc_code = '{code}'
        """
        count = con.execute(sql).fetchone()[0]
        return count > 0
    except Exception:
        return False
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2. 联网搜索
# ---------------------------------------------------------------------------
def search_events(search_session: Session, code: str, name: str,
                  signals: pd.DataFrame) -> dict[str, list[dict]]:
    """搜索信号相关的事件。返回 search_results dict。"""
    results: dict[str, list[dict]] = {}
    # 只搜索关键信号（最近的 5 个峰值 + 5 个谷值）
    recent = signals.sort_values("signal_date", ascending=False).head(20)
    for _, row in recent.iterrows():
        key = f"{row['signal_date']}_{row['signal_type']}"
        if row["signal_type"] == "peak":
            queries = [
                f"{name} {code} {str(row['signal_date'])[:7]} 上涨 原因",
                f"{name} {code} {str(row['signal_date'])[:4]} 大涨",
            ]
        else:
            queries = [
                f"{name} {code} {str(row['signal_date'])[:7]} 下跌 原因",
                f"{name} {code} {str(row['signal_date'])[:4]} 暴跌",
            ]
        key_results = []
        for q in queries[:1]:  # 只搜一个查询，节约时间
            r = search_session.ddg(q, n=4)
            key_results.extend(r)
            time.sleep(5)  # DDG 冷却
        results[key] = key_results
    return results


# ---------------------------------------------------------------------------
# 3. 落盘
# ---------------------------------------------------------------------------
def save_events(df: pd.DataFrame) -> None:
    """将事件描述保存到 Parquet。"""
    if df.empty:
        return
    df["signal_date"] = pd.to_datetime(df["signal_date"])
    df["year"] = df["signal_date"].dt.year
    df["month"] = df["signal_date"].dt.month

    for (year, month), group in df.groupby(["year", "month"], sort=True):
        out_dir = Path(OUTPUT_BASE) / f"year={int(year)}" / f"month={int(month):02d}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / "merged.parquet"
        save_cols = [c for c in group.columns if c not in ("year", "month")]
        if out_file.exists():
            existing = pd.read_parquet(out_file)
            group = pd.concat([existing, group[save_cols]], ignore_index=True)
            group = group.drop_duplicates(subset=["htsc_code", "signal_date"], keep="last")
        group[save_cols].to_parquet(out_file, index=False, compression="zstd")


# ---------------------------------------------------------------------------
# 4. 质量对比
# ---------------------------------------------------------------------------
def compare_with_standard(code: str, df: pd.DataFrame) -> dict:
    """与九阳股份标准对比，返回质量报告。"""
    report = {
        "code": code,
        "total_signals": len(df),
        "jiuyang_total": JIUYANG_STANDARD["total_signals"],
        "confirmed_count": len(df[df["evidence_level"] == "confirmed"]) if "evidence_level" in df.columns else 0,
        "confirmed_ratio": 0,
        "category_dist": {},
        "issues": [],
    }
    if report["total_signals"] > 0 and "evidence_level" in df.columns:
        report["confirmed_ratio"] = report["confirmed_count"] / report["total_signals"]
    if report["confirmed_ratio"] < JIUYANG_STANDARD["confirmed_ratio"] * 0.5:
        report["issues"].append(f"confirmed 比例过低: {report['confirmed_ratio']:.1%} vs 九阳 {JIUYANG_STANDARD['confirmed_ratio']:.1%}")
    if "event_category" in df.columns:
        dist = df["event_category"].value_counts(normalize=True).to_dict()
        report["category_dist"] = {k: round(v, 3) for k, v in dist.items()}
    return report


# ---------------------------------------------------------------------------
# 5. 主入口
# ---------------------------------------------------------------------------
def process_stock(code: str, name: str = "", search_session: Session = None) -> dict:
    """处理单只股票。"""
    print(f"=== 处理 {code} {name} ===")

    # 检查是否已处理
    if check_existing(code):
        print(f"  {code} 已有数据，跳过")
        return {"code": code, "status": "skipped", "reason": "already_exists"}

    # 读取信号
    signals = load_signals(code)
    if signals.empty:
        print(f"  {code} 无信号")
        return {"code": code, "status": "skipped", "reason": "no_signals"}

    print(f"  信号数: {len(signals)} (peak={len(signals[signals['signal_type']=='peak'])}, valley={len(signals[signals['signal_type']=='valley'])})")

    # 搜索事件
    session = search_session or Session()
    search_results = search_events(session, code, name, signals)
    print(f"  搜索到 {len(search_results)} 个日期的事件")

    # 返回原始数据供 LLM 处理
    # 实际的事件描述由 LLM agent 在后续步骤中完成
    return {
        "code": code,
        "name": name,
        "status": "pending_research",
        "signal_count": len(signals),
        "search_results": search_results,
    }


def main():
    parser = argparse.ArgumentParser(description="波峰波谷事件批量研究")
    parser.add_argument("--code", type=str, help="处理单只股票")
    parser.add_argument("--batch", type=str, choices=["hs300", "881", "885", "all"],
                        help="批量处理")
    parser.add_argument("--limit", type=int, default=10, help="批量数量限制")
    parser.add_argument("--dry-run", action="store_true", help="仅打印，不实际处理")
    args = parser.parse_args()

    if args.code:
        result = process_stock(args.code)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.batch == "hs300":
        # 沪深300 成分股
        import csv
        hs300_path = PROJECT_ROOT / "华泰数据获取" / "沪深300成分股.csv"
        if not hs300_path.exists():
            print(f"沪深300 成分股文件不存在: {hs300_path}")
            return
        with open(hs300_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            stocks = [(row["code"], row.get("name", "")) for row in reader]
        print(f"沪深300 共 {len(stocks)} 只")
    elif args.batch in ("881", "885"):
        # 行业/概念板块
        from market_data_service import list_sector_catalog
        sectors = list_sector_catalog()
        stocks = [(s["code"], s.get("name", "")) for s in sectors if s["code"].startswith(args.batch)]
        print(f"板块 {args.batch} 共 {len(stocks)} 个")
    else:
        print("请指定 --code 或 --batch")
        return

    if args.dry_run:
        for code, name in stocks[:args.limit]:
            print(f"  {code} {name}")
        return

    session = Session()
    results = []
    for code, name in stocks[:args.limit]:
        result = process_stock(code, name, search_session=session)
        results.append(result)
        time.sleep(2)  # 股票间间隔

    # 汇总
    print(f"\n=== 批次完成: {len(results)} 只 ===")
    for r in results:
        print(f"  {r['code']}: {r['status']}")


if __name__ == "__main__":
    main()