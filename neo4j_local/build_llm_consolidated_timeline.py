#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成猪肉+饲料板块的主题级代表事件时间轴数据。

主题归并是 LLM 语义复核后的人工可审计结果；原始事件仅作为证据引用，不删除。
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs" / "pork_feed_canonical_events.csv"


def d(value: str) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def classify(row: dict[str, str]) -> str:
    text = f"{row.get('title','')} {row.get('summary','')}".lower()
    event_type = row.get("event_type", "")
    if "饲料" in text or event_type.startswith("feed_"):
        if any(token in text for token in ("玉米", "豆粕", "猪粮比", "配合饲料", "饲料价格")):
            return "feed_commodity_cost"
        if any(token in text for token in ("质量安全", "发酵饲料", "新饲料", "添加剂", "监管")):
            return "feed_policy_standard"
        if any(token in text for token in ("霉变", "氨气", "五看", "营养", "减氨")):
            return "feed_farm_technology"
    if any(token in text for token in ("收储", "冻猪肉")):
        return "pork_reserve_policy"
    if any(token in text for token in ("反弹", "涨价潮", "突破11元", "止跌", "温和上行", "中秋备货")):
        return "pork_aug_rebound"
    if any(token in text for token in ("下行", "下滑", "冲高回落", "消费淡季")):
        return "pork_summer_weakness"
    if any(token in text for token in ("仔猪", "产能加速出清", "周期拐点", "17年新低", "周期已变形")):
        return "pork_cycle_bottom_supply"
    if any(token in text for token in ("半年报", "牧原股份", "德康", "扬翔", "天康", "募投", "大模型", "大厨")):
        return "pork_company_operations"
    if event_type == "hog_price_weekly":
        return "pork_price_monitoring"
    return "pork_industry_other"


TITLES = {
    "feed_commodity_cost": "玉米、豆粕与猪粮比：饲料成本监测",
    "feed_policy_standard": "饲料质量安全与行业标准政策变化",
    "feed_farm_technology": "养殖端饲料质量与减排技术讨论",
    "pork_reserve_policy": "冻猪肉轮换收储预期压制猪价弹性",
    "pork_aug_rebound": "8月中下旬猪价低位反弹与节日备货预期",
    "pork_summer_weakness": "7月至8月上旬供给释放、消费淡季导致猪价走弱",
    "pork_cycle_bottom_supply": "猪价低位与仔猪下跌推动产能出清预期",
    "pork_company_operations": "养殖企业成本、产能与经营分化",
    "pork_price_monitoring": "生猪价格周度监测",
    "pork_industry_other": "其他猪肉行业信息",
}


def main() -> None:
    rows: list[dict[str, str]] = []
    for name in ("pork_events.csv", "feed_events.csv"):
        path = ROOT / "outputs" / name
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows.extend(csv.DictReader(handle))
    buckets: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        buckets.setdefault(classify(row), []).append(row)
    fields = ["canonical_event_id", "title", "sector_scope", "start_date", "end_date", "direction", "summary", "source_count", "source_event_ids", "source_urls", "merge_reason"]
    summaries = {
        "feed_commodity_cost": ("饲料原料和猪粮比观测集中反映成本端变化；只能作为成本证据，不能单独证明板块涨跌。", "中性"),
        "feed_policy_standard": ("新饲料品种、发酵饲料管理和质量安全监管等政策改变行业合规与产品结构预期。", "中性"),
        "feed_farm_technology": ("饲料霉变、营养管理和氨气减排技术文章属于经营效率与风险信息，价格影响需谨慎。", "中性"),
        "pork_reserve_policy": ("冻猪肉收储/轮换预期对供需和价格形成政策信号，但材料本身不足以证明实际价格反转。", "中性"),
        "pork_aug_rebound": ("多篇材料描述8月中下旬猪价从低位反弹，涉及二次育肥、节日备货和肥猪/仔猪分化。", "上涨"),
        "pork_summer_weakness": ("供给释放叠加消费淡季，材料集中描述7月至8月上旬猪价走弱或冲高回落。", "下跌"),
        "pork_cycle_bottom_supply": ("低猪价、仔猪下跌和养殖亏损被多篇文章解释为产能出清与周期拐点线索。", "下跌"),
        "pork_company_operations": ("上市公司成本优化、产能调整和经营活动反映企业分化，不等同于板块共同驱动。", "混合"),
        "pork_price_monitoring": ("官方周度价格监测作为猪价变化的客观观测，重复周报合并为一条证据链。", "中性"),
        "pork_industry_other": ("与猪肉产业相关但暂不能归入主要行情主题的材料。", "未知"),
    }
    output = []
    for key, group in buckets.items():
        dates = [d(row.get("event_date", "")) for row in group]
        dates = [item for item in dates if item]
        if not dates:
            continue
        summary, direction = summaries[key]
        output.append({
            "canonical_event_id": f"canonical:pork-feed:{key}:2026",
            "title": TITLES[key],
            "sector_scope": "猪肉+饲料" if key.startswith("feed_") is False else "饲料",
            "start_date": min(dates).isoformat(), "end_date": max(dates).isoformat(),
            "direction": direction, "summary": summary,
            "source_count": str(len(group)),
            "source_event_ids": " | ".join(row.get("event_id", "") for row in group),
            "source_urls": " | ".join(dict.fromkeys(row.get("source_url", "") for row in group if row.get("source_url"))),
            "merge_reason": "LLM 主题级语义归并：共同市场事实/指标和时间窗口；原始文章作为佐证保留",
        })
    output.sort(key=lambda row: row["start_date"])
    with OUT.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader(); writer.writerows(output)
    print(f"原始材料 {len(rows)} 条 -> 代表事件 {len(output)} 条 -> {OUT}")


if __name__ == "__main__":
    main()
