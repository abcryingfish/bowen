#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读本地财务库，按给定申万二级分类筛选；不接入生产因子或交易。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import duckdb
import numpy as np
import openpyxl
import pandas as pd


DEFAULTS = {
    "fallback_metric": "PB", "valuation_mode": "ratio",
    "valuation_ratio": 1.0, "absolute_thresholds": {"PE_TTM": 30, "PB": 3, "PS_TTM": 3},
    "debt_limit": 0.8, "debt_overrides": {"银行": None},
    "growth_denominator": "positive", "zero_industry_profit": "fallback",
    "industry_overrides": {},
}


def normalize_code(value):
    s = str(value).strip().upper()
    if s.endswith((".SH", ".SZ", ".BJ")):
        return s
    if s.endswith(".0"):
        s = s[:-2]
    s = s.zfill(6)
    if len(s) != 6 or not s.isdigit():
        raise ValueError(f"非法股票代码：{value}")
    return s + (".SH" if s[0] == "6" else ".BJ" if s[0] in "489" else ".SZ")


def load_members(path):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book:
            rows = iter(sheet.values)
            columns = next(rows)
            if {"二级行业", "股票代码", "股票名称"}.issubset(columns):
                df = pd.DataFrame(rows, columns=columns).dropna(subset=["股票代码"])
                df = df.rename(columns={"二级行业": "行业", "股票代码": "代码", "股票名称": "名称"})
                df["代码"] = df["代码"].map(normalize_code)
                if df["代码"].duplicated().any():
                    raise ValueError("行业分类存在重复股票，须先确认归属")
                if df.empty or df[["一级行业", "行业", "名称"]].isna().any().any():
                    raise ValueError("行业成分为空或行业/名称缺失")
                return df[["一级行业", "行业", "代码", "名称"]].reset_index(drop=True)
        raise ValueError("未找到行业成分股表头")
    finally:
        book.close()


def validate_config(cfg):
    allowed_overrides = {"fallback_metric", "valuation_mode", "valuation_ratio", "absolute_thresholds",
                         "debt_limit", "debt_overrides", "zero_industry_profit"}
    for industry, override in cfg["industry_overrides"].items():
        if set(override) - allowed_overrides:
            raise ValueError(f"{industry} 含不支持的行业覆盖参数：{set(override) - allowed_overrides}")
    if cfg["fallback_metric"] not in ("PB", "PS_TTM"):
        raise ValueError("fallback_metric 必须为 PB 或 PS_TTM")
    if cfg["valuation_mode"] not in ("ratio", "absolute"):
        raise ValueError("valuation_mode 必须为 ratio 或 absolute")
    if not 0 < cfg["valuation_ratio"] <= 1:
        raise ValueError("valuation_ratio 必须在 (0,1] 内")
    if cfg["debt_limit"] is None:
        raise ValueError("全局 debt_limit 必须为数值，豁免请使用 debt_overrides")
    if cfg["growth_denominator"] not in ("positive", "absolute"):
        raise ValueError("growth_denominator 必须为 positive 或 absolute")
    if cfg["zero_industry_profit"] not in ("fallback", "exclude"):
        raise ValueError("zero_industry_profit 必须为 fallback 或 exclude")
    for value in [cfg["debt_limit"], *cfg["debt_overrides"].values()]:
        if value is not None and (not np.isfinite(value) or not 0 < value <= 1):
            raise ValueError("负债阈值须在 (0,1] 内，null 表示豁免")
    for key in ("PE_TTM", "PB", "PS_TTM"):
        if not np.isfinite(cfg["absolute_thresholds"][key]) or cfg["absolute_thresholds"][key] <= 0:
            raise ValueError("估值绝对上限必须为有限正数")


def growth(current, previous, policy):
    if not np.isfinite(current) or not np.isfinite(previous):
        return np.nan
    if previous == 0 or (policy == "positive" and previous < 0):
        return np.nan
    return (current - previous) / (abs(previous) if policy == "absolute" else previous)


def ttm(values, report):
    """累计报表 TTM=本期累计+上年全年-上年同期，缺任一项保持未知。"""
    value = values.get(report, np.nan)
    if report.month == 12:
        return value
    return value + values.get(pd.Timestamp(report.year - 1, 12, 31), np.nan) - values.get(
        report - pd.DateOffset(years=1), np.nan)


def read_table(con, root, table, columns, asof, start, files):
    paths = sorted((root / f"table={table}").rglob("merged.parquet"))
    paths = [p for p in paths if start.year <= int(p.parent.parent.name.split("=")[1]) <= asof.year]
    if not paths:
        raise ValueError(f"缺少数据表 {table}")
    files.extend(str(p) for p in paths)
    fields = ",".join(["htsc_code", "report_date", "announce_date", *columns])
    frame = con.execute(f"SELECT {fields} FROM read_parquet(?, union_by_name=true, hive_partitioning=false)",
                        [[str(p) for p in paths]]).fetchdf()
    for c in ["report_date", "announce_date"]:
        frame[c] = pd.to_datetime(frame[c], errors="coerce")
    frame = frame[(frame.report_date >= start) & (frame.report_date <= asof) &
                  frame.announce_date.notna() & (frame.announce_date <= asof)]
    if frame.duplicated(["htsc_code", "report_date", "announce_date"]).any():
        raise ValueError(f"{table} 同股票/报告期/公告日重复，无法确定来源")
    return frame.sort_values(["htsc_code", "report_date", "announce_date"]).drop_duplicates(
        ["htsc_code", "report_date"], keep="last")


def build_snapshot(members, root, asof, cfg):
    con = duckdb.connect()
    files = []
    try:
        paths = sorted((root / "table=factor_fundamental_valuation").rglob("merged.parquet"))
        if not paths:
            raise ValueError("缺少估值表")
        # 先找最近分区，避免每次扫描十余年的日频估值。
        valuation = None
        for path in reversed(paths):
            if path.parent.parent.name > f"year={asof.year}":
                continue
            date = con.execute("SELECT max(time) FROM read_parquet(?) WHERE time <= ?",
                               [str(path), asof]).fetchone()[0]
            if date is not None:
                valuation = con.execute("SELECT htsc_code, pe_ttm, pb, total_market_val, "
                                        "net_profit_parent_ttm, revenue_ttm FROM read_parquet(?) WHERE time = ?",
                                        [str(path), date]).fetchdf()
                files.append(str(path))
                break
        if valuation is None:
            raise ValueError("截止日之前没有估值")
        date = pd.Timestamp(date)
        if valuation.htsc_code.duplicated().any():
            raise ValueError("估值存在重复主键")
        start = pd.Timestamp(date.year - 4, 1, 1)
        cash = read_table(con, root, "CashFlow", ["net_cash_flows_oper_act"], date, start, files)
        income = read_table(con, root, "Income", ["net_profit_incl_min_int_inc_after"], date, start, files)
        balance = read_table(con, root, "Balance", ["tot_assets", "tot_liab"], date, start, files)
    finally:
        con.close()
    df = members.merge(valuation.rename(columns={"htsc_code": "代码", "pe_ttm": "PE_TTM", "pb": "PB"}),
                       on="代码", how="left", validate="one_to_one")
    df["PS_TTM"] = df.total_market_val / df.revenue_ttm.where(df.revenue_ttm > 0)
    cash_groups = {k: g for k, g in cash.groupby("htsc_code")}
    income_groups = {k: g for k, g in income.groupby("htsc_code")}
    balance_groups = {k: g for k, g in balance.groupby("htsc_code")}
    details = []
    for code in df["代码"]:
        values = {}
        g = cash_groups.get(code)
        if g is not None:
            values = dict(zip(g.report_date, g.net_cash_flows_oper_act))
        years = [date.year - i for i in (3, 2, 1)]
        cfo = [values.get(pd.Timestamp(y, 12, 31), np.nan) for y in years]
        older, recent = [growth(cfo[i + 1], cfo[i], cfg["growth_denominator"]) for i in (0, 1)]
        g = income_groups.get(code)
        report, current, prior, profit_growth = pd.NaT, np.nan, np.nan, np.nan
        if g is not None and not g.empty:
            values = dict(zip(g.report_date, g.net_profit_incl_min_int_inc_after))
            report = g.report_date.max()
            current, prior = ttm(values, report), ttm(values, report - pd.DateOffset(years=1))
            profit_growth = growth(current, prior, cfg["growth_denominator"])
        g = balance_groups.get(code)
        debt, balance_report = np.nan, pd.NaT
        if g is not None and not g.empty:
            row = g.iloc[-1]
            balance_report = row.report_date
            if np.isfinite(row.tot_assets) and row.tot_assets > 0 and np.isfinite(row.tot_liab) and row.tot_liab >= 0:
                debt = row.tot_liab / row.tot_assets
        details.append([*cfo, older, recent, recent - older, balance_report, debt,
                        report, current, prior, profit_growth])
    names = [f"经营现金流{y}" for y in years] + ["现金流前期同比", "现金流最近同比",
             "经营现金流加速度", "资产负债报告期", "资产负债率", "扣非报告期", "扣非净利润TTM",
             "扣非净利润上年同期TTM", "扣非净利润同比增速（TTM）"]
    df[names] = pd.DataFrame(details, index=df.index)
    return df, date, files, years


def screen(snapshot, config):
    out, summaries = [], []
    for industry, group in snapshot.groupby("行业", sort=True):
        cfg = {**config, **config["industry_overrides"].get(industry, {})}
        validate_config(cfg)
        g = group.copy()
        good = np.isfinite(g.total_market_val) & (g.total_market_val > 0) & np.isfinite(g.net_profit_parent_ttm)
        complete = bool(good.all())
        total_profit = g.loc[good, "net_profit_parent_ttm"].sum()
        industry_pe = g.loc[good, "total_market_val"].sum() / total_profit if complete and total_profit != 0 else np.nan
        metric = "PE_TTM" if complete and total_profit > 0 else cfg["fallback_metric"]
        g["行业PE_TTM"] = industry_pe
        g["使用的估值指标"] = metric
        g["估值指标值"] = g[metric]
        g["剔除原因"] = ""
        def reject(mask, reason):
            g.loc[mask, "剔除原因"] += reason + "；"
        reject(pd.Series(not complete, index=g.index), "行业整体法PE输入不完整")
        if complete and total_profit == 0 and cfg["zero_industry_profit"] == "exclude":
            reject(pd.Series(True, index=g.index), "行业总利润为零")
        reject(~np.isfinite(g[metric]) | (g[metric] <= 0), "估值缺失或非正")
        reject(~np.isfinite(g["经营现金流加速度"]), "现金流三年数据缺失或同比基数无效")
        reject(np.isfinite(g["经营现金流加速度"]) & (g["经营现金流加速度"] <= 0), "现金流未加速")
        level1 = g["一级行业"].iloc[0]
        limit = cfg["debt_overrides"].get(industry, cfg["debt_overrides"].get(level1, cfg["debt_limit"]))
        g["资产负债率上限"] = np.nan if limit is None else float(limit)
        if limit is not None:
            reject(~np.isfinite(g["资产负债率"]), "资产负债数据缺失或无效")
            reject(g["资产负债率"] >= limit, "资产负债率未低于上限")
        reject(~np.isfinite(g["扣非净利润同比增速（TTM）"]), "扣非TTM缺失或同比基数无效")
        reject(g["扣非净利润同比增速（TTM）"] <= 0, "扣非TTM同比未增长")
        eligible = g[g["剔除原因"] == ""].sort_values(["估值指标值", "代码"], kind="stable")
        financial_count = len(eligible)
        if cfg["valuation_mode"] == "absolute":
            reject((g["剔除原因"] == "") & (g[metric] > cfg["absolute_thresholds"][metric]), "超过估值绝对上限")
            eligible = g.loc[eligible.index]
            eligible = eligible[eligible["剔除原因"] == ""]
        else:
            n = math.ceil(len(eligible) * cfg["valuation_ratio"])
            reject(g.index.isin(eligible.index[n:]), "超过估值排名比例")
            eligible = eligible.iloc[:n]
        g["估值候选排名"] = np.nan
        g.loc[eligible.index, "估值候选排名"] = np.arange(1, len(eligible) + 1)
        keep = len(eligible) - len(eligible) // 3
        reject(g.index.isin(eligible.index[keep:]), "行业估值末三分之一")
        g["入选"] = g["剔除原因"] == ""
        summaries.append([industry, len(g), int(good.sum()), industry_pe, metric, financial_count,
                          len(eligible), int(g["入选"].sum()), "完整" if complete else "行业PE输入不完整"])
        out.append(g)
    audit = pd.concat(out, ignore_index=True).sort_values(["行业", "估值指标值", "代码"])
    summary = pd.DataFrame(summaries, columns=["行业", "行业股票数", "行业PE有效数", "行业PE_TTM", "使用的估值指标",
                                                "财务及估值有效数", "估值阈值后数量", "入选数", "行业PE状态"])
    return audit[audit["入选"]].copy(), audit, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--members", required=True, type=Path)
    parser.add_argument("--data-root", type=Path, default=Path("D:/database/qmt_company_data"))
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads(json.dumps(DEFAULTS))
    if args.config:
        cfg.update(json.loads(args.config.read_text(encoding="utf-8-sig")))
    validate_config(cfg)
    members = load_members(args.members)
    data, date, files, years = build_snapshot(members, args.data_root, pd.Timestamp(args.as_of), cfg)
    selected, audit, summary = screen(data, cfg)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    primary = ["行业", "代码", "名称", "使用的估值指标", "估值指标值", "经营现金流加速度", "资产负债率", "扣非净利润同比增速（TTM）"]
    for name, frame in [("各行业入选股票", selected[primary + [c for c in selected if c not in primary]]),
                        ("逐股筛选明细", audit), ("行业汇总", summary)]:
        frame.to_csv(args.output_dir / f"{name}.csv", index=False, encoding="utf-8-sig")
    meta = {"requested_asof": args.as_of, "valuation_date": str(date.date()), "cashflow_years": years,
            "members": len(members), "industries": len(summary), "selected": len(selected), "config": cfg,
            "classification_sha256": hashlib.sha256(args.members.read_bytes()).hexdigest(),
            "sources": [{"path": f, "size": Path(f).stat().st_size, "mtime_ns": Path(f).stat().st_mtime_ns} for f in files],
            "classification_is_current_snapshot_not_historical_membership": True,
            "industry_pe_incomplete": summary.loc[summary["行业PE状态"] != "完整", "行业"].tolist()}
    (args.output_dir / "运行口径.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in meta.items() if k not in ("sources", "config")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
