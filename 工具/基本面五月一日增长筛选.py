#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读本地 QMT 财报，按每年 5 月 1 日计算六项增长条件。

输出 JSONL 供 CSV 导出，并保存口径及逐年核验统计；不修改源数据。
本机若 .pth 的系统编码影响 UTF-8 启动，可用 -S，并显式追加虚拟环境
site-packages 后通过 runpy.run_path 运行，避免修改虚拟环境。
"""

from __future__ import annotations

import argparse
import calendar
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb


METRICS = (
    ("营业收入", "Income", "revenue_inc"),
    ("经营现金流", "CashFlow", "net_cash_flows_oper_act"),
    ("归母净利润", "Income", "net_profit_excl_min_int_inc"),
)
FLAGS = [f"{label}_近2年连续增长" for label, _, _ in METRICS] + [
    f"{label}_近4季度连续同比增长" for label, _, _ in METRICS
]
CODE_PATTERN = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")


def quarter_end(year: int, quarter: int) -> date:
    month = quarter * 3
    return date(year, month, calendar.monthrange(year, month)[1])


def period_name(day: date) -> str:
    return f"{day.year}Q{day.month // 3}"


def finite(value):
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def growth(current, prior):
    """条件用金额严格比较；负基数用绝对值分母，零基数不伪造增幅。"""
    current, prior = finite(current), finite(prior)
    if current is None or prior is None:
        return 0, None, "数据缺失"
    flag = int(current > prior)
    if prior == 0:
        return flag, None, "同期为零_增幅无定义"
    rate = (current - prior) / abs(prior) * 100
    if prior < 0:
        status = "由负转正" if current > 0 else "由负转零" if current == 0 else "负基数"
    else:
        status = "由正转负" if current < 0 else "由正转零" if current == 0 else "正基数"
    return flag, rate, status


@dataclass(frozen=True)
class Amount:
    value: float | None
    published: date | None
    issues: tuple[str, ...] = ()


def create_source_views(con, finance_root: Path, daily_root: Path):
    for table in ("Income", "CashFlow"):
        paths = sorted(str(p) for p in (finance_root / f"table={table}").glob("year=*/month=*/merged.parquet"))
        if not paths:
            raise FileNotFoundError(f"未找到 {table} merged.parquet")
        con.read_parquet(paths, union_by_name=True, hive_partitioning=True).create_view(f"raw_{table}")
    daily = sorted(str(p) for p in daily_root.glob("year=*/month=*/merged.parquet"))
    if not daily:
        raise FileNotFoundError("未找到本地股票日线")
    con.read_parquet(daily, union_by_name=True, hive_partitioning=True).create_view("raw_daily")


def source_audit(con):
    audit = {}
    for table in ("Income", "CashFlow"):
        row = con.execute(f"""
            SELECT count(*), count(DISTINCT htsc_code),
                   min(report_date)::DATE, max(report_date)::DATE,
                   count(*) FILTER (WHERE announce_date IS NULL OR announce_date <= report_date),
                   count(*) FILTER (WHERE try_strptime(m_anntime, '%Y%m%d') IS NULL
                       OR CAST(announce_date AS DATE) <> CAST(try_strptime(m_anntime, '%Y%m%d') AS DATE))
            FROM raw_{table}
        """).fetchone()
        duplicates = con.execute(f"""
            SELECT count(*) FROM (
                SELECT htsc_code, report_date, announce_date FROM raw_{table}
                GROUP BY ALL HAVING count(*) > 1)
        """).fetchone()[0]
        if duplicates:
            raise ValueError(f"{table} 同一股票/报告期/公告日期存在重复，不能任意选择版本")
        if row[5]:
            raise ValueError(f"{table} 公告日期与 QMT 原始公告日期不一致，需先核实")
        audit[table] = dict(zip(
            ["rows", "stocks", "first_report", "last_report", "invalid_announce_dates", "announce_mismatches"], row
        ))
        audit[table]["same_announcement_duplicates"] = duplicates
    return audit


def load_snapshot(con, table: str, cutoff: date, first_report: date, last_report: date):
    fields = [field for _, src, field in METRICS if src == table]
    selection = ", ".join(fields)
    rows = con.execute(f"""
        SELECT htsc_code, report_date::DATE, announce_date, {selection}
        FROM raw_{table}
        WHERE report_date BETWEEN ? AND ?
          AND announce_date::DATE <= ? AND announce_date > report_date
    """, [first_report, last_report, cutoff]).fetchall()
    snapshot, latest = {}, {}
    for code, report, announcement, *values in rows:
        key = (code, report)
        if key not in latest or announcement > latest[key]:
            latest[key] = announcement
            day = announcement.date() if isinstance(announcement, datetime) else announcement
            snapshot[key] = {"published": day, **dict(zip(fields, values))}
    earliest = {
        (code, report): announcement
        for code, report, announcement in con.execute(f"""
            SELECT htsc_code, report_date::DATE, min(announce_date)::DATE
            FROM raw_{table} WHERE report_date BETWEEN ? AND ?
                AND announce_date > report_date
            GROUP BY htsc_code, report_date
        """, [first_report, last_report]).fetchall()
    }
    return snapshot, earliest


def cumulative(snapshot, earliest, code: str, report: date, field: str, cutoff: date) -> Amount:
    row = snapshot.get((code, report))
    if row is None:
        first_date = earliest.get((code, report))
        if first_date and first_date > cutoff:
            reason = f"{period_name(report)}截至选股日未发布_本地最早公告{first_date}"
        else:
            reason = f"{period_name(report)}无有效公告记录"
        return Amount(None, None, (reason,))
    value = finite(row[field])
    issues = () if value is not None else (f"{period_name(report)}指标缺失",)
    return Amount(value, row["published"], issues)


def single_quarter(snapshot, earliest, code: str, report: date, field: str, cutoff: date) -> Amount:
    current = cumulative(snapshot, earliest, code, report, field, cutoff)
    quarter = report.month // 3
    if quarter == 1:
        return current
    previous = cumulative(snapshot, earliest, code, quarter_end(report.year, quarter - 1), field, cutoff)
    issues = tuple(dict.fromkeys(current.issues + previous.issues))
    if current.value is None or previous.value is None:
        return Amount(None, None, issues)
    # 累计表相减用十进制，避免 0.3-0.2 与 0.2-0.1 的二进制误差
    # 把相等的两季金额误判为增长；不人为截断供应商的小数精度。
    value = float(Decimal(str(current.value)) - Decimal(str(previous.value)))
    return Amount(value, max(current.published, previous.published), issues)


def format_day(day):
    return day.isoformat() if day else ""


def build_stock_row(year, code, name, first_day, sources):
    cutoff = date(year, 5, 1)
    row = {
        "筛选年份": year,
        "选股日期": cutoff.isoformat(),
        "股票代码": code,
        "股票名称_本地当前简称": name,
        "本地首个行情日期": first_day.isoformat(),
        **{flag: 0 for flag in FLAGS},
        "满足条件数": 0,
        "满足条件": "",
        "六条件数据均完整": 0,
        "数据问题说明": "",
        **{f"{flag}_数据完整": 0 for flag in FLAGS},
        "年报基期": year - 3,
        "年报第1年": year - 2,
        "年报第2年": year - 1,
    }
    reports = [quarter_end(year - 1, q) for q in (2, 3, 4)] + [quarter_end(year, 1)]
    for i, report in enumerate(reports, 1):
        row[f"季度{i}_报告期"] = period_name(report)
        row[f"季度{i}_同期报告期"] = period_name(quarter_end(report.year - 1, report.month // 3))
    all_issues = []
    for label, table, field in METRICS:
        snapshot, earliest = sources[table]
        annual = [cumulative(snapshot, earliest, code, quarter_end(y, 4), field, cutoff)
                  for y in range(year - 3, year)]
        for slot, amount in zip(("年报基期", "年报第1年", "年报第2年"), annual):
            row[f"{label}_{slot}_元"] = amount.value
            row[f"{label}_{slot}_公告日期"] = format_day(amount.published)
        annual_results = []
        for i in (1, 2):
            flag, rate, status = growth(annual[i].value, annual[i - 1].value)
            annual_results.append(flag)
            row[f"{label}_年报第{i}年_同比增长率_pct"] = rate
            row[f"{label}_年报第{i}年_同比增长"] = flag
            row[f"{label}_年报第{i}年_基数说明"] = status
        annual_flag = f"{label}_近2年连续增长"
        row[annual_flag] = int(all(annual_results))
        row[f"{annual_flag}_数据完整"] = int(all(a.value is not None for a in annual))
        for amount in annual:
            all_issues.extend(f"{label}:{issue}" for issue in amount.issues)
        quarter_results, quarter_complete = [], []
        for i, report in enumerate(reports, 1):
            prior_report = quarter_end(report.year - 1, report.month // 3)
            current = single_quarter(snapshot, earliest, code, report, field, cutoff)
            prior = single_quarter(snapshot, earliest, code, prior_report, field, cutoff)
            flag, rate, status = growth(current.value, prior.value)
            prefix = f"{label}_季度{i}"
            row[f"{prefix}_单季金额_元"] = current.value
            row[f"{prefix}_上年同季金额_元"] = prior.value
            row[f"{prefix}_同比增长率_pct"] = rate
            row[f"{prefix}_同比增长"] = flag
            row[f"{prefix}_基数说明"] = status
            # 拆单季需两张累计表，故此日期为所有必要记录的最晚公告日期。
            row[f"{prefix}_本期所用最晚公告日期"] = format_day(current.published)
            row[f"{prefix}_同期所用最晚公告日期"] = format_day(prior.published)
            quarter_results.append(flag)
            quarter_complete.append(current.value is not None and prior.value is not None)
            all_issues.extend(f"{label}:{issue}" for issue in current.issues + prior.issues)
        quarterly_flag = f"{label}_近4季度连续同比增长"
        row[quarterly_flag] = int(all(quarter_results))
        row[f"{quarterly_flag}_数据完整"] = int(all(quarter_complete))
    row["满足条件数"] = sum(row[f] for f in FLAGS)
    row["满足条件"] = "；".join(f for f in FLAGS if row[f])
    row["六条件数据均完整"] = int(all(row[f"{f}_数据完整"] for f in FLAGS))
    row["数据问题说明"] = "；".join(dict.fromkeys(all_issues))
    return row


def write_methodology(path, stats):
    lines = [
        "# 2017—2025 年每年 5 月 1 日基本面增长筛选",
        "",
        "- 一行是一只股票在一个年份的结果，按筛选年份、股票代码排序；六个条件任一为 1 即入选。",
        "- 0/1 条件：营业收入、经营现金流、归母净利润分别连续两年增长，或连续四个单季度同比增长。",
        "- 以 Y 年 5 月 1 日为截止日期（本地公告字段只有日期）：仅使用公告日期不晚于该日的记录。每个报告期取截止时点已发布的最新公告版本；无有效公告记录不推算理论日期，不用之后发布的数据补齐。",
        "- 年报：比较 Y-2 对 Y-3、Y-1 对 Y-2，两次均严格增长才满足。季度：Y-1 年 Q2/Q3/Q4 和 Y 年 Q1，各自与上年同季度比较，四次均严格增长才满足。缺报不向更早季度滚动替代。",
        "- 财报原值为年初至报告期累计金额。Q1 直接取值，Q2=半年报-Q1，Q3=三季报-半年报，Q4=年报-三季报；本期和同期分别拆分，缺少任一必要累计数据则单季金额缺失。",
        "- 营业收入：Income.revenue_inc；经营现金流：CashFlow.net_cash_flows_oper_act（经营活动现金流量净额）；归母净利润：Income.net_profit_excl_min_int_inc。未用营业总收入或现金总净增加额替代。",
        "- 条件只比较本期金额>同期金额，等于不算增长，亏损收窄、负转零、负转正均可满足。增长率_pct=(本期-同期)/abs(同期)*100，50 表示 50%。例如 -100→-50 为 50%，-100→100 为 200%；这不是本期/同期的倍数。",
        "- 同期为 0 时增幅留空并注明无定义，条件仍比较金额（0→正数为 1）；数据缺失时金额/增幅留空、增长标记为 0，另有数据完整标记及原因。",
        "- 单季度的所用最晚公告日期是拆分所需累计表的最晚公告日期；完整金额的本期和同期公告日期都不晚于选股日。年报公告日期是选中的版本日期，可能是截至当时已公开的修订版本日期。",
        "- 股票池限本地 QMT 财报和股票日线，并要求本地首个行情日期不晚于选股日，避免把后来才上市的公司财报历史误作当时可选股票。首次行情日期是本地可交易历史的证据，不冒充正式上市日期。",
        "- 股票名称使用本地当前简称，可能含当前 ST/XD/XR 标记，不代表历史选股日的简称或 ST 状态；不按这些标记排除股票。当前本地日线未覆盖在 2025 年 5 月 1 日前已结束行情的股票，结果不代表完整的历史退市股票全集。",
        "- 结果依赖本地供应商保存的历史公告版本；按这些版本做时点截取，并非逐份原始公告复核。",
        "- 数据源：基本面页面的 /api/company/qmt/table 接口对应 QMT 原生公司表。本次只读本地数据，不改动页面、下载脚本或源 Parquet。",
        "- CSV 使用 UTF-8 BOM、英文逗号及标准双引号转义。代码带交易所后缀，保留前导零。前六项条件按所需列同时筛选为 1 即实现 AND。",
        "",
        "| 年份 | 当时有本地行情的股票 | OR 入选股票 | 六项全满足 |",
        "|---|---:|---:|---:|",
    ]
    for s in stats:
        lines.append(f"| {s['year']} | {s['eligible_stocks']} | {s['selected_stocks']} | {s['all_six']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--finance-root", type=Path, default=Path(r"D:\database\qmt_company_data"))
    parser.add_argument("--daily-root", type=Path, default=Path(r"D:\database\stock_basic_data_daily"))
    parser.add_argument("--start-year", type=int, default=2017)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.start_year > args.end_year:
        parser.error("起始年份不能晚于结束年份")
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    create_source_views(con, args.finance_root, args.daily_root)
    audit = source_audit(con)
    first_days = dict(con.execute("SELECT htsc_code,min(time)::DATE FROM raw_daily GROUP BY htsc_code").fetchall())
    names = dict(con.execute("SELECT htsc_code,arg_max(name,report_date) FROM raw_Income GROUP BY htsc_code").fetchall())
    codes = sorted(code for code in names.keys() & first_days.keys() if CODE_PATTERN.fullmatch(code))
    stats, columns, total = [], None, 0
    with (out / "selected_rows.jsonl").open("w", encoding="utf-8", newline="\n") as selected_file:
        for year in range(args.start_year, args.end_year + 1):
            cutoff = date(year, 5, 1)
            sources = {table: load_snapshot(con, table, cutoff, date(year - 3, 1, 1), quarter_end(year, 1))
                       for table in ("Income", "CashFlow")}
            eligible = [code for code in codes if first_days[code] <= cutoff]
            s = {"year": year, "eligible_stocks": len(eligible), "selected_stocks": 0, "all_six": 0,
                 "condition_counts": Counter(), "incomplete_counts": Counter(), "selected_incomplete": 0}
            for code in eligible:
                row = build_stock_row(year, code, names[code], first_days[code], sources)
                for f in FLAGS:
                    s["condition_counts"][f] += row[f]
                    s["incomplete_counts"][f] += 1 - row[f"{f}_数据完整"]
                if not row["满足条件数"]:
                    continue
                if columns is None:
                    columns = list(row)
                assert list(row) == columns
                selected_file.write(json.dumps(list(row.values()), ensure_ascii=False, allow_nan=False) + "\n")
                s["selected_stocks"] += 1
                s["all_six"] += int(row["满足条件数"] == 6)
                s["selected_incomplete"] += 1 - row["六条件数据均完整"]
                total += 1
            stats.append(s)
            print(json.dumps(s, ensure_ascii=False), flush=True)
    if not columns:
        raise ValueError("没有入选记录，请检查数据与口径")
    (out / "columns.json").write_text(json.dumps(columns, ensure_ascii=False, indent=2), encoding="utf-8")
    audit.update({"generated_at": datetime.now().isoformat(timespec="seconds"), "source_root": str(args.finance_root),
                  "daily_root": str(args.daily_root), "total_rows": total, "columns": len(columns), "years": stats})
    (out / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    write_methodology(out / "筛选口径与年度统计.md", stats)
    print(f"完成计算：{total} 行，{len(columns)} 列，输出目录 {out}", flush=True)
    con.close()


if __name__ == "__main__":
    main()
