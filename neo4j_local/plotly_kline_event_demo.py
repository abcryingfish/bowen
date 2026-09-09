#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成猪肉板块 K 线 + 主题事件标记 Demo。"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone
from collections import defaultdict
from pathlib import Path
from urllib.request import urlopen

import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "outputs" / "pork_feed_canonical_events.csv"
RAW_EVENT_FILES = [ROOT / "outputs" / "pork_events.csv", ROOT / "outputs" / "feed_events.csv"]
OUT = ROOT / "outputs" / "pork_kline_events_demo.html"
API = "http://127.0.0.1:8000/api/market/index/bars?code=885573.THS&interval=1day&limit=500"
COLORS = {"上涨": "#22c55e", "下跌": "#ef4444", "混合": "#f59e0b", "中性": "#38bdf8", "未知": "#94a3b8"}

def day(v: str) -> str:
    return (v or "")[:10]

def nearest_trading_day(value: str, trading_days: list[str]) -> str | None:
    try:
        target = date.fromisoformat(value)
    except ValueError:
        return None
    return min(trading_days, key=lambda item: abs(date.fromisoformat(item) - target), default=None)

def main() -> None:
    payload = json.loads(urlopen(API, timeout=20).read().decode("utf-8"))
    bars = [b for b in payload["bars"] if "2026-01-01" <= datetime.fromtimestamp(b["time"], tz=timezone.utc).strftime("%Y-%m-%d") <= "2026-12-31"]
    if not bars: raise SystemExit("API 未返回 2026 年猪肉板块行情")
    dates = [datetime.fromtimestamp(b["time"], tz=timezone.utc).strftime("%Y-%m-%d") for b in bars]
    with EVENTS.open("r", encoding="utf-8-sig", newline="") as f: events = list(csv.DictReader(f))
    events = [e for e in events if e.get("sector_scope") in ("猪肉+饲料", "饲料")]
    raw_events = []
    for raw_file in RAW_EVENT_FILES:
        if raw_file.exists():
            with raw_file.open("r", encoding="utf-8-sig", newline="") as f:
                raw_events.extend(csv.DictReader(f))
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22], vertical_spacing=0.03, subplot_titles=("猪肉板块 885573.THS：K 线与关键事件", "成交量"))
    fig.add_trace(go.Candlestick(x=dates, open=[b["open"] for b in bars], high=[b["high"] for b in bars], low=[b["low"] for b in bars], close=[b["close"] for b in bars], increasing_line_color="#26a69a", decreasing_line_color="#ef5350", name="猪肉板块"), row=1, col=1)
    fig.add_trace(go.Bar(x=dates, y=[b.get("volume", 0) for b in bars], marker_color="#475569", name="成交量", showlegend=False), row=2, col=1)
    price_by_day = {d: b["high"] for d, b in zip(dates, bars)}
    low_by_day = {d: b["low"] for d, b in zip(dates, bars)}
    close_by_day = {d: b["close"] for d, b in zip(dates, bars)}

    # 每月保留真实行情观测点，避免事件资料稀疏时月份在图上消失。
    month_days = defaultdict(list)
    for trading_day in dates:
        month_days[trading_day[:7]].append(trading_day)
    observation_x, observation_y, observation_text = [], [], []
    for month, month_trading_days in sorted(month_days.items()):
        first_day, last_day = month_trading_days[0], month_trading_days[-1]
        first_close, last_close = close_by_day[first_day], close_by_day[last_day]
        change = (last_close / first_close - 1) * 100 if first_close else 0
        observation_x.append(last_day); observation_y.append(close_by_day[last_day] * 1.005)
        observation_text.append(f"<b>{month} 月度行情观测（非新闻事件）</b><br>观测日期：{last_day}<br>月初收盘：{first_close:.2f}<br>月末收盘：{last_close:.2f}<br>月内变化：{change:+.2f}%<br>信号类型：observation<br>来源：本地板块 K 线数据")
    fig.add_trace(go.Scatter(x=observation_x, y=observation_y, mode="markers", marker={"symbol": "circle-open", "size": 9, "color": "#cbd5e1", "line": {"width": 2}}, name="行情观测（非新闻）", legendgroup="observation", showlegend=True, text=observation_text, hovertemplate="<extra></extra>"), row=1, col=1)
    for event in events:
        start, end = day(event.get("start_date")), day(event.get("end_date"))
        marker_day = nearest_trading_day(start, dates)
        if not marker_day: continue
        color = COLORS.get(event.get("direction", "未知"), COLORS["未知"])
        direction = event.get("direction", "未知")
        if direction == "上涨":
            y = low_by_day[marker_day] * 0.975
        elif direction == "下跌":
            y = price_by_day[marker_day] * 1.025
        else:
            y = (price_by_day[marker_day] + low_by_day[marker_day]) / 2
        title = event.get("title", "")
        hover = f"<b>{title}</b><br>日期：{start} 至 {end}<br>方向：{event.get('direction','未知')}<br>来源数：{event.get('source_count','0')}<br>{event.get('summary','')}"
        hover = hover.replace(f"日期：{start}", f"事件日期：{start}<br>标记交易日：{marker_day}")
        # 当前 canonical_events 是对历史材料的事后提炼，使用菱形与事前观测区分。
        fig.add_trace(go.Scatter(x=[marker_day], y=[y], mode="markers", marker={"symbol": "diamond", "size": 13, "color": color, "line": {"color": "#0f172a", "width": 1}}, name=f"事后解释 · {direction}", legendgroup=f"retrospective-{direction}", showlegend=True, text=[hover + "<br>信号类型：事后解释"], hovertemplate="<extra></extra>"), row=1, col=1)
        if end != start and end in price_by_day:
            fig.add_vrect(x0=start, x1=end, fillcolor=color, opacity=0.08, line_width=1, line_color=color, row=1, col=1)

    # 原始正文事件按各自实际发布日期落点，避免主题归并掩盖真实发生节点。
    raw_x, raw_y, raw_text, raw_custom = [], [], [], []
    for raw in raw_events:
        published = day(raw.get("event_date"))
        marker_day = nearest_trading_day(published, dates)
        if not marker_day:
            continue
        title = raw.get("title") or raw.get("event_title") or "未命名事件"
        source_url = raw.get("source_url") or raw.get("source") or ""
        summary = (raw.get("summary") or "").replace("\n", " ")[:500]
        raw_x.append(marker_day)
        raw_y.append(price_by_day[marker_day] * (1.045 + 0.012 * (len(raw_x) % 3)))
        raw_text.append(f"<b>{title}</b><br>事件实际日期：{published}<br>标记交易日：{marker_day}<br>信号类型：contemporaneous_event<br>来源：{source_url}<br>{summary}")
        raw_custom.append(raw.get("event_id", ""))
    if raw_x:
        fig.add_trace(go.Scatter(x=raw_x, y=raw_y, mode="markers", marker={"symbol": "triangle-down", "size": 8, "color": "#f8fafc", "line": {"color": "#64748b", "width": 1}}, name="实际事件节点", legendgroup="contemporaneous_event", showlegend=True, text=raw_text, customdata=raw_custom, hovertemplate="<extra></extra>"), row=1, col=1)
    fig.update_layout(template="plotly_dark", height=900, width=1600, title="TradingView 风格 Demo：猪肉板块 K 线 + 事前观测/事后解释", hovermode="x unified", xaxis_rangeslider_visible=True, legend_title_text="信号类型与方向", margin={"l": 60, "r": 30, "t": 80, "b": 50}, paper_bgcolor="#0f1419", plot_bgcolor="#0f1419")
    fig.update_yaxes(title_text="指数点位", row=1, col=1); fig.update_yaxes(title_text="成交量", row=2, col=1)
    html = fig.to_html(include_plotlyjs=False, full_html=False, config={"displaylogo": False, "responsive": True}, div_id="chart")
    detail = """
<section id="event-detail" style="box-sizing:border-box;width:390px;height:520px;align-self:end;margin-bottom:42px;overflow:auto;padding:16px;color:#e2e8f0;background:#111820;border:1px solid #334155;font:13px/1.6 Microsoft YaHei, sans-serif">
  <div style="color:#94a3b8;font-size:12px;margin-bottom:5px">事件详情</div>
  <div id="event-detail-content" style="white-space:pre-wrap;color:#cbd5e1">将鼠标移动到 K 线上的事件点或菱形标记，查看对应内容。</div>
</section>
<script>
(() => {
  const panel = document.getElementById('event-detail-content');
  const chart = document.getElementById('chart');
  chart.on('plotly_hover', (event) => {
    const point = event?.points?.[0];
    if (!point) return;
    const text = String(point.text || '').replace(/<br\s*\/?>(?=)/gi, '\\n').replace(/<[^>]+>/g, '');
    panel.textContent = text;
  });
})();
</script>
"""
    OUT.write_text(f"<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>猪肉板块 K线事件 Demo</title><script>{get_plotlyjs()}</script><style>@media(max-width:900px){{#demo-layout{{display:block!important}}#event-detail{{width:100%;height:auto;min-height:180px;margin-bottom:0;border-left:0;border-top:1px solid #334155}}}}</style></head><body style='margin:0;background:#0f1419'><div id='demo-layout' style='display:grid;grid-template-columns:minmax(0,1fr) 390px;align-items:stretch'>{html}{detail}</div></body></html>", encoding="utf-8")
    print(f"已生成：{OUT}；K线 {len(bars)} 根；主题解释 {len(events)} 条；实际事件节点 {len(raw_x)} 条")

if __name__ == "__main__": main()
