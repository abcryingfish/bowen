"""将各行业的 PE/PB 参考区间应用到个股，发布股票池页面的真实快照。"""
import argparse
import json
import math
import re
from functools import lru_cache
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd
import numpy as np
from filelock import FileLock
from openpyxl import load_workbook


PAGE = Path(__file__).resolve().parents[1] / "可视化" / "股票池"
FINANCE = Path("D:/database/qmt_company_data")


def intervals(expression, metric):
    """只接受表中使用的严格小于比较和“或”。"""
    result = []
    number = r"-?\d+(?:\.\d+)?"
    for term in re.sub(r"\s+", "", expression).upper().split("或"):
        match = re.fullmatch(rf"(?:({number})<)?{metric}(?:<({number}))?", term)
        if not match or not any(match.groups()):
            raise ValueError(f"无法识别的 {metric} 区间：{expression}")
        low, high = match.groups()
        bounds = (float(low) if low else -math.inf, float(high) if high else math.inf)
        if bounds[0] >= bounds[1]:
            raise ValueError(f"区间上下界错误：{expression}")
        result.append(bounds)
    return result


def read_rules(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = book.active.values
        header = next(rows)
        if header[2] != "PE参考区间" or header[4] != "PB参考区间":
            raise ValueError("缺少 PE参考区间 或 PB参考区间")
        rules = {}
        for name, _, pe, _, pb in rows:
            if name is None and pe is None and pb is None:
                continue
            name = name.strip()
            if name in rules:
                raise ValueError(f"重复行业：{name}")
            rules[name] = (intervals(pe, "PE"), intervals(pb, "PB"))
        return rules
    finally:
        book.close()


@lru_cache(maxsize=2)
def valuation_month(path):
    return pd.read_parquet(path, columns=[
        "htsc_code", "time", "close", "total_capital", "capital_report_date",
        "capital_announce_date", "net_profit_parent_ttm", "income_ttm_asof_date",
    ])


def latest_valuations(target_date=None):
    directory = FINANCE / "table=factor_fundamental_valuation"
    if target_date is None:
        parts = sorted(directory.glob("year=*/month=*/merged.parquet"))
    else:
        parts = [directory / f"year={target_date:%Y}/month={target_date:%m}/merged.parquet"]
    for path in reversed(parts):
        frame = valuation_month(path)
        day = frame.time.max() if target_date is None else pd.Timestamp(target_date)
        latest = frame.loc[frame.time.eq(day)].set_index("htsc_code", verify_integrity=True)
        if not latest.empty:
            capital_known = latest.capital_report_date.le(day) & latest.capital_announce_date.le(day)
            latest["market_cap"] = latest.close.where(latest.close.gt(0)) * latest.total_capital.where(
                capital_known & latest.total_capital.gt(0)
            )
            earnings = latest.net_profit_parent_ttm.where(latest.income_ttm_asof_date.le(day))
            latest["pe"] = latest.market_cap / earnings.where(earnings.ne(0))
            return day, latest
    raise ValueError(f"未找到请求交易日的估值记录：{target_date or '最新'}")


@lru_cache(maxsize=96)
def balance_month(path):
    return pd.read_parquet(path, columns=["htsc_code", "announce_date", "report_date",
                                          "tot_shrhldr_eqy_excl_min_int"])


def latest_equity(day, codes):
    """按报告期从新到旧取数，期内只选收盘日已公告的最后一版。"""
    equity = "tot_shrhldr_eqy_excl_min_int"
    remaining = set(codes)
    results = []
    directory = FINANCE / "table=Balance"
    newest = directory / f"year={day:%Y}/month={day:%m}/merged.parquet"
    for path in reversed(sorted(directory.glob("year=*/month=*/merged.parquet"))):
        if path > newest:
            continue
        frame = balance_month(path)
        frame = frame[frame.htsc_code.isin(remaining) & frame.report_date.le(day) & frame.announce_date.le(day)]
        if frame.empty:
            continue
        last_period = frame.groupby("htsc_code").report_date.transform("max")
        frame = frame[frame.report_date.eq(last_period)]
        last_version = frame.groupby("htsc_code").announce_date.transform("max")
        values = frame.loc[frame.announce_date.eq(last_version), ["htsc_code", equity]].drop_duplicates()
        values = values.set_index("htsc_code", verify_integrity=True)[equity]
        results.append(values)
        remaining.difference_update(values.index)
        if not remaining:
            break
    return pd.concat(results) if results else pd.Series(dtype=float)


def membership_table(members, rules):
    groups = members["industries"]
    if len(groups) != len(rules) or {g["name"] for g in groups} != rules.keys():
        raise ValueError("行业名单与规则表未完整对应")
    rows = [(code, name, g["name"]) for g in groups for code, name in g["stocks"]]
    if any(not g["stocks"] for g in groups):
        raise ValueError("行业成分为空")
    return pd.DataFrame(rows, columns=["htsc_code", "name", "industry"]).set_index(
        "htsc_code", verify_integrity=True)


def refresh_industries(previous, rules):
    from xtquant import xtdata
    xtdata.download_sector_data()
    sectors = set(xtdata.get_sector_list())
    master = Path("D:/database/security_master")
    manifest = json.loads((master / "latest.json").read_text(encoding="utf-8"))
    names = pd.read_parquet(master / manifest["parquet"], columns=["htsc_code", "name"])
    names = names.dropna().set_index("htsc_code", verify_integrity=True)["name"].to_dict()
    groups = []
    for group in previous["industries"]:
        name = group["name"]
        sector = "THY2" + name
        if sector not in sectors:
            raise ValueError(f"MiniQMT 缺少行业 {sector}")
        codes = xtdata.get_stock_list_in_sector(sector)
        old_names = dict(group["stocks"])
        stocks = []
        for code in sorted(codes):
            stock_name = names.get(code) or old_names.get(code)
            if not stock_name:
                detail = xtdata.get_instrument_detail(code) or {}
                stock_name = detail.get("InstrumentName") or ""
            stocks.append([code, stock_name])
        groups.append({"index": group["index"], "name": name, "stocks": stocks})
    result = {"asOf": date.today().isoformat(), "industries": groups}
    membership_table(result, rules)
    return result


def screen_day(rules, table, membership_date, target_date):
    day, valuations = latest_valuations(target_date)
    frame = table.join(valuations[["market_cap", "pe"]])
    equity = latest_equity(day, table.index.intersection(valuations.index)).reindex(frame.index)
    frame["pb"] = frame.market_cap / equity.where(equity.ne(0))
    reasons = np.select([
        ~frame.index.isin(valuations.index), ~np.isfinite(frame.market_cap) | frame.market_cap.le(0),
        ~np.isfinite(frame.pe), ~np.isfinite(equity) | equity.eq(0), ~np.isfinite(frame.pb),
    ], ["无当日估值", "缺少有效总市值", "缺少有效 PE(TTM)", "缺少最新已披露报告的有效归母净资产", "PB 无有效值"], default="")
    missing = pd.Series(reasons, index=frame.index)
    selected = []
    for industry, group in frame.loc[missing.eq("")].groupby("industry"):
        pe_ranges, pb_ranges = rules[industry]
        valid_pe = np.logical_or.reduce([(group.pe > lo) & (group.pe < hi) for lo, hi in pe_ranges])
        valid_pb = np.logical_or.reduce([(group.pb > lo) & (group.pb < hi) for lo, hi in pb_ranges])
        selected.extend(group.loc[valid_pe & valid_pb, ["name", "pe", "pb", "industry"]].itertuples(name=None))
    return day.date().isoformat(), {"membershipDate": membership_date, "universe": len(frame),
                                    "missing": missing[missing.ne("")].to_dict(), "stocks": sorted(selected)}


def screen(rules_path, target_date=None):
    rules = read_rules(rules_path)
    members = json.loads((PAGE / "ths_industries.json").read_text(encoding="utf-8"))
    return screen_day(rules, membership_table(members, rules), members["asOf"], target_date)


def trading_days(end, count):
    root = Path("D:/database/stock_basic_data_daily")
    days = set()
    for path in reversed(sorted(root.glob("year=*/month=*/merged.parquet"))):
        if path.parent.parent.name + "/" + path.parent.name > end.strftime("year=%Y/month=%m"):
            continue
        times = pd.read_parquet(path, columns=["time"])["time"].drop_duplicates()
        days.update(t.date() for t in times if t.date() <= end)
        if len(days) >= count:
            break
    if len(days) < count or end not in days:
        raise ValueError(f"{end} 无收盘行情或不足 {count} 个交易日")
    return sorted(days)[-count:]


def write_json(path, value):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temp:
        stage = Path(temp.name)
        try:
            json.dump(value, temp, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except BaseException:
            temp.close()
            stage.unlink(missing_ok=True)
            raise
    try:
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rules", type=Path, help="行业筛选(PE-PB).xlsx")
    parser.add_argument("--date", type=date.fromisoformat, dest="target_date", metavar="YYYY-MM-DD")
    parser.add_argument("--trading-days", type=int, default=1, help="截至目标日的交易日数，日更默认 1")
    parser.add_argument("--refresh-industries", action="store_true", help="先更新 MiniQMT 同花顺二级行业成分")
    args = parser.parse_args()
    if args.trading_days < 1:
        parser.error("--trading-days 必须为正整数")
    rules = read_rules(args.rules)
    end = args.target_date or latest_valuations()[0].date()
    dates = trading_days(end, args.trading_days)
    industry_path = PAGE / "ths_industries.json"
    output = PAGE / "selected_stocks.json"
    lock_path = Path(__file__).resolve().parents[1] / "temp" / "ths_stock_pool_update.lock"
    lock_path.parent.mkdir(exist_ok=True)
    with FileLock(str(lock_path), timeout=120):
        members = json.loads(industry_path.read_text(encoding="utf-8"))
        if args.refresh_industries:
            members = refresh_industries(members, rules)
        table = membership_table(members, rules)
        snapshots = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
        added = 0
        for day in dates:
            key = day.isoformat()
            if key in snapshots:
                print(f"{key}  沿用已发布名单，行业日期 {snapshots[key]['membershipDate']}")
                continue
            key, result = screen_day(rules, table, members["asOf"], day)
            snapshots[key] = result
            added += 1
            print(f"{key}  成分 {result['universe']}  缺数据 {len(result['missing'])}  入选 {len(result['stocks'])}", flush=True)
        if args.refresh_industries:
            write_json(industry_path, members)
        if added:
            write_json(output, snapshots)
        print(f"发布验收范围 {dates[0]} 至 {dates[-1]}，新增 {added} 个交易日，累计 {len(snapshots)} 个交易日")


if __name__ == "__main__":
    main()
