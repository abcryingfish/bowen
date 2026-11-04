#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本地估值表生成沪深 A 股样本 PE 曲线，不改写基础数据。"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd


def aggregate_pe(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """v: time/htsc_code/total_market_val/net_profit_parent_ttm。重复键拒绝计算。"""
    bad = con.execute("""
        SELECT count(*) - count(DISTINCT (htsc_code, CAST(time AS DATE))),
               count(*) FILTER (WHERE htsc_code IS NULL OR time IS NULL)
        FROM v
    """).fetchone()
    if any(bad):
        raise ValueError(f"估值源存在重复键或空主键：{bad}")
    return con.execute("""
        WITH clean AS (
            SELECT CAST(time AS DATE) AS time, total_market_val AS cap,
                   net_profit_parent_ttm AS profit,
                   isfinite(total_market_val) AND total_market_val > 0 AS cap_ok,
                   isfinite(net_profit_parent_ttm) AS profit_ok
            FROM v
        ), daily AS (
            SELECT time, count(*) AS source_count,
                count(*) FILTER (WHERE cap_ok AND profit_ok) AS valid_count,
                count(*) FILTER (WHERE cap_ok AND profit_ok AND profit > 0) AS positive_count,
                count(*) FILTER (WHERE cap_ok AND profit_ok AND profit < 0) AS loss_count,
                count(*) FILTER (WHERE cap_ok AND profit_ok AND profit = 0) AS zero_profit_count,
                sum(cap) FILTER (WHERE cap_ok) AS source_market_cap,
                sum(cap) FILTER (WHERE cap_ok AND profit_ok) AS valid_market_cap,
                sum(profit) FILTER (WHERE cap_ok AND profit_ok) AS total_profit_ttm,
                sum(cap) FILTER (WHERE cap_ok AND profit_ok AND profit > 0) AS positive_market_cap,
                sum(profit) FILTER (WHERE cap_ok AND profit_ok AND profit > 0) AS positive_profit_ttm,
                sum(cap * (cap / nullif(profit, 0)))
                    FILTER (WHERE cap_ok AND profit_ok AND profit > 0) AS weighted_numerator
            FROM clean GROUP BY time
        )
        SELECT * EXCLUDE (weighted_numerator),
            weighted_numerator / nullif(positive_market_cap, 0) AS pe_cap_weighted_positive,
            CASE WHEN total_profit_ttm > 0 THEN valid_market_cap / total_profit_ttm END
                AS pe_aggregate_including_losses,
            positive_market_cap / nullif(positive_profit_ttm, 0) AS pe_aggregate_positive,
            total_profit_ttm / nullif(valid_market_cap, 0) AS earnings_yield_including_losses,
            positive_profit_ttm / nullif(positive_market_cap, 0) AS earnings_yield_positive,
            coalesce(valid_market_cap, 0) / nullif(source_market_cap, 0) AS profit_cap_coverage
        FROM daily ORDER BY time
    """).fetchdf()


def render_charts(frame: pd.DataFrame, output: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    series = [
        ("pe_cap_weighted_positive", "市值加权平均 PE（仅盈利股）", "#2563eb"),
        ("pe_aggregate_including_losses", "整体法 PE（含亏损股）", "#d97706"),
        ("pe_aggregate_positive", "整体法 PE（仅盈利股）", "#059669"),
    ]
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.08,
                        row_heights=[0.38, 0.38, 0.24],
                        subplot_titles=["市值加权平均 PE：保留全部极值", "整体法 PE", "数据覆盖率"])
    static, axes = plt.subplots(3, 1, figsize=(14, 10), sharex=True,
                                gridspec_kw={"height_ratios": [1.3, 1.3, 0.8]})
    for i, (column, label, color) in enumerate(series):
        row = 1 if i == 0 else 2
        fig.add_trace(go.Scatter(x=frame.time, y=frame[column], name=label,
                                line={"color": color, "width": 1.5},
                                hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f} 倍<extra>%{fullData.name}</extra>"), row=row, col=1)
        axes[row - 1].plot(frame.time, frame[column], label=label, color=color, linewidth=1)
    for col, label, color in [
        ("profit_cap_coverage", "有效利润市值 / 估值表市值", "#7c3aed"),
        ("daily_stock_coverage", "估值股票数 / 本地日线股票数", "#64748b"),
    ]:
        fig.add_trace(go.Scatter(x=frame.time, y=frame[col] * 100, name=label,
                                line={"color": color}), row=3, col=1)
        axes[2].plot(frame.time, frame[col] * 100, label=label, color=color, linewidth=1)
    subtitle = "本地沪深 A 股样本；不含北交所；历史退市股覆盖未保证；未对极端 PE 截尾"
    fig.update_layout(title={"text": "沪深 A 股样本 PE 历史曲线<br><sup>" + subtitle + "</sup>"},
                      template="plotly_white", height=1000, hovermode="x unified",
                      legend={"orientation": "h", "y": -0.10}, margin={"b": 140})
    for row in [1, 2]:
        fig.update_yaxes(title_text="PE（倍）", row=row, col=1)
    fig.update_yaxes(title_text="覆盖率（%）", row=3, col=1)
    fig.write_html(output / "市场PE曲线.html", include_plotlyjs=True)
    static.suptitle("沪深 A 股样本 PE 历史曲线\n" + subtitle, fontsize=14)
    for i, ax in enumerate(axes):
        ax.set_ylabel("PE（倍）" if i < 2 else "覆盖率（%）")
        ax.legend(loc="upper left", fontsize=9)
        ax.grid(alpha=0.2)
    static.tight_layout(rect=(0, 0, 1, 0.94))
    static.savefig(output / "市场PE曲线.png", dpi=160)
    plt.close(static)

    yield_fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.10,
                              row_heights=[0.72, 0.28], subplot_titles=["市场 Earnings on Price", "数据覆盖率"])
    yield_static, yield_axes = plt.subplots(2, 1, figsize=(14, 8), sharex=True,
                                             gridspec_kw={"height_ratios": [2.2, 0.8]})
    yield_column = "earnings_yield_including_losses"
    yield_label = "全市场 E/P（含亏损股）"
    yield_color = "#d97706"
    yield_fig.add_trace(go.Scatter(
        x=frame.time, y=frame[yield_column] * 100, name=yield_label,
        line={"color": yield_color, "width": 1.5},
        hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f}%<extra>%{fullData.name}</extra>"), row=1, col=1)
    yield_axes[0].plot(frame.time, frame[yield_column] * 100, label=yield_label, color=yield_color, linewidth=1)
    for column, label, color in [
        ("profit_cap_coverage", "有效利润市值 / 估值表市值", "#7c3aed"),
        ("daily_stock_coverage", "估值股票数 / 本地日线股票数", "#64748b"),
    ]:
        yield_fig.add_trace(go.Scatter(x=frame.time, y=frame[column] * 100, name=label,
                                       line={"color": color}), row=2, col=1)
        yield_axes[1].plot(frame.time, frame[column] * 100, label=label, color=color, linewidth=1)
    yield_subtitle = "E/P = 滚动一年归母净利润 ÷ 总市值；正值越高代表估值越便宜"
    yield_fig.update_layout(title={"text": "沪深 A 股市场 Earnings on Price（E/P）<br><sup>" + yield_subtitle + "</sup>"},
                            template="plotly_white", height=760, hovermode="x unified",
                            legend={"orientation": "h", "y": -0.12}, margin={"b": 130})
    yield_fig.update_yaxes(title_text="E/P（%）", row=1, col=1)
    yield_fig.update_yaxes(title_text="覆盖率（%）", row=2, col=1)
    yield_fig.write_html(output / "市场Earnings_on_Price曲线.html", include_plotlyjs=True)
    yield_static.suptitle("沪深 A 股市场 Earnings on Price（E/P）\n" + yield_subtitle, fontsize=14)
    yield_axes[0].set_ylabel("E/P（%）")
    yield_axes[1].set_ylabel("覆盖率（%）")
    for ax in yield_axes:
        ax.legend(loc="upper left", fontsize=9)
        ax.grid(alpha=0.2)
    yield_static.tight_layout(rect=(0, 0, 1, 0.93))
    yield_static.savefig(output / "市场Earnings_on_Price曲线.png", dpi=160)
    plt.close(yield_static)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--valuation-dir", type=Path,
                        default=Path("D:/database/qmt_company_data/table=factor_fundamental_valuation"))
    parser.add_argument("--daily-dir", type=Path, default=Path("D:/database/stock_basic_data_daily"))
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--data-only", action="store_true", help="只导出 Parquet 与口径元数据，不渲染离线图表")
    args = parser.parse_args()
    con = duckdb.connect(config={"threads": 4})
    con.read_parquet(str(args.valuation_dir / "year=*/month=*/merged.parquet"),
                     union_by_name=True, hive_partitioning=True).create_view("source")
    con.execute("""CREATE VIEW v AS SELECT * FROM source
        WHERE regexp_full_match(htsc_code, '(60[0-9]{4}|68[0-9]{4})\\.SH|(00[0-9]{4}|30[0-9]{4})\\.SZ')""")
    future = con.execute("""SELECT count(*) FROM v WHERE income_announce_date > time
                            OR capital_announce_date > time""").fetchone()[0]
    if future:
        raise ValueError(f"发现 {future} 条公告晚于估值日期的记录")
    frame = aggregate_pe(con)
    con.read_parquet(str(args.daily_dir / "year=*/month=*/merged.parquet"),
                     union_by_name=True, hive_partitioning=True).create_view("daily_source")
    counts = con.execute("""SELECT CAST(time AS DATE) AS time, count(DISTINCT htsc_code) AS daily_count
        FROM daily_source
        WHERE regexp_full_match(htsc_code, '(60[0-9]{4}|68[0-9]{4})\\.SH|(00[0-9]{4}|30[0-9]{4})\\.SZ')
        GROUP BY 1""").fetchdf()
    frame = counts.merge(frame, on="time", how="outer", validate="one_to_one").sort_values("time").reset_index(drop=True)
    frame["daily_stock_coverage"] = frame.source_count.fillna(0) / frame.daily_count
    if np.isinf(frame.select_dtypes(include="number").to_numpy()).any():
        raise ValueError("结果包含无穷值")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(args.output_dir / "market_pe_daily.parquet", index=False)
    latest = json.loads(frame.tail(1).to_json(orient="records", date_format="iso"))[0]
    meta = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "valuation_source": str(args.valuation_dir.resolve()),
        "daily_source": str(args.daily_dir.resolve()),
        "first_pe_date": str(frame.loc[frame.pe_cap_weighted_positive.notna(), "time"].min().date()),
        "dates": len(frame), "future_announcement_rows": future, "latest": latest,
        "formulas": {
            "pe_cap_weighted_positive": "sum(M * (M / E)) / sum(M), M > 0 and E > 0",
            "pe_aggregate_including_losses": "sum(M) / sum(E), M > 0 and E finite; sum(E) > 0",
            "pe_aggregate_positive": "sum(M) / sum(E), M > 0 and E > 0",
            "earnings_yield_including_losses": "sum(E) / sum(M), M > 0 and E finite",
            "earnings_yield_positive": "sum(E) / sum(M), M > 0 and E > 0",
        },
        "notes": [
            "M 为总市值，E 为滚动一年归母净利润；市值与利润必须来自同一股票样本。",
            "亏损及零利润股不进入加权平均，进入含亏损整体法；缺失利润不以零代替。",
            "整体法净利润合计非正时 PE 留空；不对任何 PE 做截尾。",
            "历史当前库样本，不保证退市股票覆盖；不含北交所，不是官方全 A 指数。",
            "只使用当日日线对应估值，不补停牌股；coverage 仅衡量本地库内部覆盖。",
            "采用上游既有财报数据，不保证修订财报的严格历史时点可得性；不能据此声称无回测前视偏差。",
            "2010 年缺少 TTM 预热数据；2011 年为不完整预热期，建议主要研究 2012 年起区间。",
        ],
    }
    (args.output_dir / "口径与核验.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.data_only:
        render_charts(frame, args.output_dir)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    con.close()


if __name__ == "__main__":
    main()
