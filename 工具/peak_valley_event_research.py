"""波峰波谷事件关联研究脚本。

从 v2_signal_peak_valley 读取信号 → 联网搜索事件 → LLM 凝练 → 落盘 Parquet。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import duckdb
import httpx
import pandas as pd

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
SIGNAL_FACTOR = "v2_signal_peak_valley"
SIGNAL_BASE = r"D:\database\signal_daily"
OUTPUT_BASE = r"D:\database\peak_valley_events"
EASTMONEY_ANNOUNCE_API = "https://np-anotice-stock.eastmoney.com/api/security/ann"
SINA_NEWS_URL = "https://vip.stock.finance.sina.com.cn/corp/go.php/vCB_AllNewsStock/symbol/{code}.phtml"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn/",
}

# ---------------------------------------------------------------------------
# 1. 读取信号
# ---------------------------------------------------------------------------
def load_signals(htsc_code: str) -> pd.DataFrame:
    """从 v2_signal_peak_valley 读取股票的所有信号。"""
    con = duckdb.connect()
    glob_pattern = str(Path(SIGNAL_BASE) / f"factor={SIGNAL_FACTOR}" / "year=*" / "month=*" / "merged.parquet")
    glob_pattern = glob_pattern.replace("\\", "/")
    sql = f"""
    SELECT time::DATE AS signal_date, value
    FROM read_parquet('{glob_pattern}', hive_partitioning=true, union_by_name=true)
    WHERE htsc_code = '{htsc_code}' AND value != 0
    ORDER BY signal_date
    """
    df = con.execute(sql).df()
    con.close()
    df["signal_type"] = df["value"].map({1.0: "peak", -1.0: "valley"})
    df["htsc_code"] = htsc_code
    return df[["htsc_code", "signal_date", "signal_type"]]


# ---------------------------------------------------------------------------
# 2. 联网获取公告和新闻
# ---------------------------------------------------------------------------
def fetch_eastmoney_announcements(htsc_code: str, pages: int = 5) -> list[dict]:
    """从东方财富获取公司公告。"""
    all_items = []
    for page in range(1, pages + 1):
        try:
            params = {
                "sr": -1,
                "page_size": 50,
                "page_index": page,
                "ann_type": "A",
                "stock_list": htsc_code.split(".")[0],
            }
            r = httpx.get(EASTMONEY_ANNOUNCE_API, params=params, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                break
            data = r.json()
            items = data.get("data", {}).get("list", [])
            if not items:
                break
            for item in items:
                art_code = item.get("art_code", "")
                all_items.append({
                    "date": item.get("notice_date", "")[:10],
                    "title": item.get("title_ch", ""),
                    "url": f"https://data.eastmoney.com/notices/detail/{htsc_code.split('.')[0]}/{art_code}.html",
                    "source": "东方财富公告",
                })
            time.sleep(0.5)
        except Exception:
            break
    return all_items


def fetch_sina_news(htsc_code: str) -> list[dict]:
    """从新浪财经获取个股新闻。"""
    items = []
    try:
        # 构建新浪代码: sz002242 或 sh600xxx
        code = htsc_code.split(".")[0]
        prefix = "sz" if htsc_code.endswith(".SZ") else "sh"
        sina_code = f"{prefix}{code}"
        url = SINA_NEWS_URL.format(code=sina_code)
        r = httpx.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return items

        # 解析新闻列表
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.DOTALL)
        for row in rows:
            links = re.findall(r"<a[^>]*href=[\"']([^\"']*)[\"'][^>]*>([^<]*)</a>", row, re.DOTALL)
            dates = re.findall(r"(\d{4}-\d{2}-\d{2})", row)
            for href, title in links:
                clean_title = title.strip()
                if len(clean_title) < 8:
                    continue
                if "javascript" in href.lower() or "href" in clean_title:
                    continue
                items.append({
                    "date": dates[0] if dates else "",
                    "title": clean_title,
                    "url": href if href.startswith("http") else f"https:{href}" if href.startswith("//") else href,
                    "source": "新浪财经",
                })
    except Exception:
        pass
    return items


def fetch_news_for_stock(htsc_code: str) -> pd.DataFrame:
    """获取股票的所有公告和新闻。"""
    print(f"  正在获取 {htsc_code} 的公告和新闻...")
    announcements = fetch_eastmoney_announcements(htsc_code)
    sina_news = fetch_sina_news(htsc_code)
    all_news = announcements + sina_news
    print(f"  获取到 {len(announcements)} 条公告, {len(sina_news)} 条新闻, 共 {len(all_news)} 条")
    if not all_news:
        return pd.DataFrame()
    df = pd.DataFrame(all_news)
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    return df.dropna(subset=["date"])


# ---------------------------------------------------------------------------
# 3. 匹配信号与新闻
# ---------------------------------------------------------------------------
def match_news_to_signals(
    signals: pd.DataFrame,
    news: pd.DataFrame,
    window_days: int = 30,
) -> pd.DataFrame:
    """将新闻匹配到最近的信号。"""
    if news.empty:
        return signals.assign(
            related_news="",
            related_news_urls="",
        )

    matched = []
    for _, signal in signals.iterrows():
        signal_dt = signal["signal_date"]
        signal_dt = pd.Timestamp(signal_dt).date()
        window_start = signal_dt - timedelta(days=window_days)
        window_end = signal_dt + timedelta(days=window_days // 2)

        # 找窗口内的新闻
        mask = (news["date"] >= window_start) & (news["date"] <= window_end)
        nearby = news[mask].copy()
        if nearby.empty:
            matched.append({"news_summary": "", "news_urls": ""})
            continue

        # 按日期距离排序
        nearby["distance"] = nearby["date"].apply(lambda d: abs((d - signal_dt).days))
        nearby = nearby.sort_values("distance")

        # 取前 5 条
        top = nearby.head(5)
        summary = " | ".join(top["title"].tolist())
        urls = " | ".join(top["url"].tolist())
        matched.append({"news_summary": summary, "news_urls": urls})

    signals["news_summary"] = [m["news_summary"] for m in matched]
    signals["news_urls"] = [m["news_urls"] for m in matched]
    return signals


# ---------------------------------------------------------------------------
# 4. LLM 凝练（需要人工或 Agent 参与）
# ---------------------------------------------------------------------------
def prepare_research_batch(
    signals_with_news: pd.DataFrame,
    batch_size: int = 10,
) -> list[dict]:
    """准备研究批次，返回需要 LLM 处理的信号列表。"""
    batch = []
    for _, row in signals_with_news.iterrows():
        batch.append({
            "htsc_code": row["htsc_code"],
            "signal_date": str(row["signal_date"]),
            "signal_type": row["signal_type"],
            "news_summary": row.get("news_summary", ""),
            "news_urls": row.get("news_urls", ""),
        })
    return batch


# ---------------------------------------------------------------------------
# 5. 落盘
# ---------------------------------------------------------------------------
def save_events(df: pd.DataFrame, output_path: str = OUTPUT_BASE):
    """将事件描述保存到 Parquet。"""
    if df.empty:
        return
    df["signal_date"] = pd.to_datetime(df["signal_date"])
    df["year"] = df["signal_date"].dt.year
    df["month"] = df["signal_date"].dt.month

    for (year, month), group in df.groupby(["year", "month"], sort=True):
        month_dir = Path(output_path) / f"year={int(year)}" / f"month={int(month):02d}"
        month_dir.mkdir(parents=True, exist_ok=True)
        out_file = month_dir / "merged.parquet"
        # 如果有已有文件，合并
        if out_file.exists():
            existing = pd.read_parquet(out_file)
            group = pd.concat([existing, group], ignore_index=True)
            group = group.drop_duplicates(subset=["htsc_code", "signal_date"], keep="last")
        group.to_parquet(out_file, index=False, compression="zstd")
        print(f"  已保存 {len(group)} 行到 {out_file}")


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    code = "002242.SZ"
    print(f"=== 研究 {code} 波峰波谷事件 ===")

    # 1. 读取信号
    signals = load_signals(code)
    print(f"信号数: {len(signals)} (peak={len(signals[signals['signal_type']=='peak'])}, valley={len(signals[signals['signal_type']=='valley'])})")

    # 2. 获取新闻
    news = fetch_news_for_stock(code)

    # 3. 匹配
    matched = match_news_to_signals(signals, news)

    # 4. 输出研究数据
    output_json = Path(__file__).parent.parent / "temp" / f"research_{code.replace('.', '_')}.json"
    research_data = prepare_research_batch(matched)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    with open(output_json, "w", encoding="utf-8") as f:
        json.dump(research_data, f, ensure_ascii=False, indent=2)
    print(f"研究数据已保存到 {output_json}")
    print(f"共 {len(research_data)} 个信号待 LLM 凝练")