#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""绘制语义归并后的猪肉+饲料代表事件时间轴。"""
from __future__ import annotations
import csv
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import plotly.graph_objects as go
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "outputs" / "pork_feed_canonical_events.csv"
OUTPUT = ROOT / "outputs" / "pork_feed_canonical_timeline.html"
COLORS = {"上涨":"#15803d", "下跌":"#dc2626", "混合":"#d97706", "中性":"#2563eb", "未知":"#64748b"}

def parse(v: str) -> date | None:
    try: return date.fromisoformat((v or "")[:10])
    except ValueError: return None

def main() -> None:
    with INPUT.open("r", encoding="utf-8-sig", newline="") as f: rows = list(csv.DictReader(f))
    rows = [r for r in rows if parse(r.get("start_date", ""))]
    rows.sort(key=lambda r: parse(r["start_date"]))
    lo, hi = min(parse(r["start_date"]) for r in rows), max(parse(r["end_date"]) for r in rows)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22], vertical_spacing=0.08, subplot_titles=("猪肉 + 饲料：LLM 主题级代表事件", "代表事件密度"))
    labels = [r["title"] for r in rows]
    for i, r in enumerate(rows):
        start, end = parse(r["start_date"]), parse(r["end_date"])
        color = COLORS.get(r.get("direction", "未知"), COLORS["未知"])
        custom = [r.get("summary", ""), r.get("source_count", "0"), r.get("sector_scope", ""), r.get("source_urls", "")]
        if start == end:
            fig.add_trace(go.Scatter(x=[start], y=[r["title"]], mode="markers", marker={"size": 13, "color": color}, name=r.get("direction", "未知"), legendgroup=r.get("direction", "未知"), showlegend=True, customdata=[custom], hovertemplate="<b>%{y}</b><br>日期：%{x|%Y-%m-%d}<br>板块：%{customdata[2]}<br>来源数：%{customdata[1]}<br>%{customdata[0]}<extra></extra>"), row=1, col=1)
        else:
            fig.add_trace(go.Scatter(x=[start, end], y=[r["title"], r["title"]], mode="lines+markers", line={"color": color, "width": 10}, marker={"size": 8}, name=r.get("direction", "未知"), legendgroup=r.get("direction", "未知"), showlegend=True, customdata=[custom, custom], hovertemplate="<b>%{y}</b><br>%{x|%Y-%m-%d}<br>板块：%{customdata[2]}<br>来源数：%{customdata[1]}<br>%{customdata[0]}<extra></extra>"), row=1, col=1)
    density = Counter(parse(r["start_date"]).strftime("%Y-%m") for r in rows)
    months = sorted(density)
    fig.add_trace(go.Bar(x=months, y=[density[m] for m in months], text=[density[m] for m in months], textposition="outside", marker_color="#334155", name="代表事件数", showlegend=False, hovertemplate="%{x}<br>代表事件数：%{y}<extra></extra>"), row=2, col=1)
    xlo, xhi = lo - timedelta(days=10), hi + timedelta(days=20)
    for row in (1, 2): fig.update_xaxes(type="date", range=[xlo, xhi], tickmode="linear", dtick=7*24*60*60*1000, tickformat="%Y-%m-%d", tickangle=-45, showticklabels=True, row=row, col=1)
    fig.update_yaxes(categoryorder="array", categoryarray=labels, title_text="代表事件", row=1, col=1)
    fig.update_yaxes(rangemode="tozero", title_text="数量", row=2, col=1)
    fig.update_layout(template="plotly_white", height=max(850, 470 + len(rows)*45), width=1600, title=f"猪肉 + 饲料代表事件时间轴（{lo} 至 {hi}，{len(rows)} 个主题）", hovermode="closest", legend_title_text="行情方向", margin={"l": 90, "r": 35, "t": 95, "b": 80})
    fig.write_html(OUTPUT, include_plotlyjs=True, config={"displaylogo": False, "responsive": True})
    print(f"已生成：{OUTPUT}；代表事件 {len(rows)} 条；密度 {dict(density)}")

if __name__ == "__main__": main()
