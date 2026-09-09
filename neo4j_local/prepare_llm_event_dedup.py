#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""准备事件语义归并任务，不执行模型调用、不删除原始数据。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "outputs" / "pork_events.csv"
OUTPUT = ROOT / "outputs" / "pork_event_llm_dedup_input.json"

SYSTEM_PROMPT = """你是股票行业事件知识库的事件归并编辑器。请根据提供的原始材料做语义去重和提炼，而不是按关键词匹配。
目标：把描述同一市场事实/同一行情阶段的材料归并为一个 canonical_event；不同指标、不同公司公告、不同政策或新增实质驱动不得强行合并。
不要删除任何原始材料。滞后总结应标记 temporal_role=retrospective，不作为新的发生事件。
只允许根据材料中的事实判断，不得补写材料没有支持的日期、原因或价格。
输出严格 JSON，字段如下：
{
  "canonical_events": [{
    "canonical_event_id": "稳定字符串",
    "title": "代表事件标题",
    "event_type": "事件类型",
    "start_date": "YYYY-MM-DD或null",
    "end_date": "YYYY-MM-DD或null",
    "direction": "上涨|下跌|横盘|混合|中性|未知",
    "summary": "基于材料的简洁提炼",
    "drivers": ["材料明确支持的驱动"],
    "uncertainties": ["无法确认的内容"],
    "source_event_ids": ["原始event_id"],
    "source_count": 0,
    "temporal_role": "contemporaneous|retrospective|mixed",
    "confidence": 0.0,
    "merge_reason": "为何视为同一事件"
  }],
  "rejected_merges": [{"event_ids": ["..."], "reason": "不应合并的原因"}],
  "quality_notes": ["数据质量或覆盖缺口"]
}
confidence 是编辑判断置信度，不是统计概率。"""


def main() -> None:
    with INPUT.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    materials = []
    for row in rows:
        materials.append({
            "event_id": row.get("event_id", ""),
            "published_date": row.get("event_date", ""),
            "event_type": row.get("event_type", ""),
            "title": row.get("title") or row.get("event_title") or "",
            "summary": row.get("summary", ""),
            "source_url": row.get("source_url", ""),
            "source": row.get("source", ""),
        })
    payload = {
        "task": "pork_event_semantic_consolidation",
        "input_file": str(INPUT),
        "preserve_raw": True,
        "system_prompt": SYSTEM_PROMPT,
        "materials": materials,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已准备 {len(materials)} 条原始事件 -> {OUTPUT}")
    print("下一步：将 system_prompt 与 materials 交给指定 LLM，输出 canonical_events JSON；不要覆盖 pork_events.csv。")


if __name__ == "__main__":
    main()
