#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立研究：10点涨幅[+5%, +7%]等权买入，收盘/次日10点退出。

只读生产行情；研究缓存和结果写入 --output-dir。不是网页注册策略。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DATA = Path("D:/database")
DEFAULT_OUTPUT = ROOT / "outputs/tenam_rise_research_20260929"
CACHE_VERSION = 3
CODE_FILTER = "regexp_full_match(htsc_code, '(000|001|002|003|300|301|600|601|603|605|688)[0-9]{3}\\.(SZ|SH)')"


def write_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False), encoding="utf-8")


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def sql_path(path: Path) -> str:
    return path.as_posix().replace("'", "''")


def source_files(base: Path, start: str, end: str, daily: bool = False):
    pattern = "year=*/month=*/day=*/merged.parquet" if daily else "year=*/month=*/merged.parquet"
    result = []
    for p in sorted(base.glob(pattern)):
        parts = {s.split("=", 1)[0]: s.split("=", 1)[1] for s in p.parts if "=" in s}
        date = f"{parts['year']}-{parts['month']}" + (f"-{parts['day']}" if daily else "")
        if start[:len(date)] <= date <= end[:len(date)]:
            result.append(p)
    return result


def file_signature(paths):
    h = hashlib.sha256()
    for p in paths:
        s = p.stat()
        h.update(f"{p.as_posix()}|{s.st_size}|{s.st_mtime_ns}\n".encode("utf-8"))
    return h.hexdigest()


def load_adjustment_events(con, event_files):
    # 对齐生产 raw_events_to_adj_segments：event_date 是原始事件日，
    # 生效除权日为其后一个自然日；不能提前一天把送转、分红记进价格。
    con.execute("CREATE TABLE raw_events AS SELECT htsc_code, cast(event_date AS DATE)+1 date, dr FROM read_parquet(?, union_by_name=true) WHERE dr>0", [[str(p) for p in event_files]])
    duplicates=con.execute("SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM raw_events GROUP BY ALL HAVING n>1)").fetchone()[0]
    if duplicates:
        raise ValueError(f"原始除权事件存在重复键：{duplicates}")
    con.execute("CREATE TABLE events AS SELECT htsc_code,date,exp(sum(ln(dr)) OVER (PARTITION BY htsc_code ORDER BY date)) adj FROM raw_events")


def build_cache(output: Path, start: str, end: str):
    cache = output / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    minute_files = source_files(DATA / "stock_basic_data_mins", start, end, daily=True)
    if not minute_files:
        raise RuntimeError("指定区间没有分钟数据")
    daily_files = source_files(DATA / "stock_basic_data_daily", "2018-01-01", end)
    event_files = source_files(DATA / "stock_adj_daily_raw", "2010-01-01", end)
    inputs = minute_files + daily_files + event_files
    signature = file_signature(inputs)
    manifest_path = cache / "manifest.json"
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (old.get("version"), old.get("signature"), old.get("start"), old.get("end")) == (CACHE_VERSION, signature, start, end):
            if all((cache / p).exists() for p in old["panels"]):
                log("源文件未变，复用已核验的研究缓存")
                return old

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='6GB'")
    load_adjustment_events(con,event_files)
    con.execute(f"""CREATE TABLE daily_raw AS SELECT htsc_code,cast(time AS DATE) date,
        close d_close, open d_open, high d_high,low d_low,volume d_volume
        FROM read_parquet(?, union_by_name=true) WHERE {CODE_FILTER} AND close>0""", [[str(p) for p in daily_files]])
    daily_duplicates = con.execute("SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM daily_raw GROUP BY ALL HAVING n>1)").fetchone()[0]
    if daily_duplicates:
        raise ValueError(f"日线存在重复键：{daily_duplicates}")
    con.execute("""CREATE TABLE daily_adjusted AS SELECT d.*,coalesce(e.adj,1.0) adj
        FROM daily_raw d ASOF LEFT JOIN events e ON d.htsc_code=e.htsc_code AND d.date>=e.date""")
    con.execute("""CREATE TABLE daily AS SELECT *,
        lag(d_close*adj) OVER w / adj prev_ref,
        lag(date) OVER w prev_date,
        lag(adj) OVER w prev_adj
        FROM daily_adjusted WINDOW w AS (PARTITION BY htsc_code ORDER BY date)""")
    available_end = str(con.execute("SELECT max(date) FROM daily").fetchone()[0])
    calendar = con.execute("SELECT DISTINCT date FROM daily WHERE date BETWEEN ?::DATE AND ?::DATE ORDER BY date", [start, end]).df()
    calendar.to_parquet(cache / "calendar.parquet", index=False)
    con.execute(f"COPY (SELECT * FROM events ORDER BY date,htsc_code) TO '{sql_path(cache / 'events.parquet')}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    audits = []
    panel_names = []
    for year in sorted({int(p.parts[-4].split('=')[1]) for p in minute_files}):
        paths = [p for p in minute_files if f"year={year}" in p.parts]
        log(f"提取 {year} 年：{len(paths)} 个交易日，读取10:00/10:01/15:00快照")
        con.execute(f"""CREATE OR REPLACE TABLE minute_selected AS SELECT htsc_code,
            cast(time AS DATE) date,cast(time AS TIME) clock,open,close,high,low,volume
            FROM read_parquet(?, union_by_name=true)
            WHERE cast(time AS TIME) IN (TIME '10:00', TIME '10:01', TIME '15:00') AND {CODE_FILTER}""", [[str(p) for p in paths]])
        dup = con.execute("SELECT count(*) FROM (SELECT htsc_code,date,clock,count(*) n FROM minute_selected GROUP BY ALL HAVING n>1)").fetchone()[0]
        if dup:
            raise ValueError(f"{year} 分钟键重复：{dup}")
        pieces = []
        for clock, prefix, fields in [("10:00", "s", ["close", "high", "low", "volume"]), ("10:01", "b", ["open", "high", "low", "volume"]), ("15:00", "e", ["close", "high", "low", "volume"])]:
            pieces.extend(f"max({field}) FILTER (WHERE clock=TIME '{clock}') {prefix}_{field}" for field in fields)
        con.execute("CREATE OR REPLACE TABLE minute_wide AS SELECT htsc_code,date," + ",".join(pieces) + " FROM minute_selected GROUP BY htsc_code,date")
        name = f"panel_{year}.parquet"
        # 全部日线记录均保留：分钟缺失不能把持仓和交易日一起删掉。
        con.execute(f"""COPY (SELECT d.*,m.* EXCLUDE(htsc_code,date),
            m.s_close/d.prev_ref-1.0 signal_return
            FROM daily d LEFT JOIN minute_wide m USING(htsc_code,date)
            WHERE year(d.date)={year} AND d.date BETWEEN ?::DATE AND ?::DATE
            ORDER BY d.date,d.htsc_code) TO '{sql_path(cache / name)}' (FORMAT PARQUET,COMPRESSION ZSTD)""", [start,end])
        audit = con.execute(f"""SELECT count(*) daily_rows,count(DISTINCT htsc_code) codes,
            count(*) FILTER (WHERE s_close>0) minute_1000_rows,
            count(*) FILTER (WHERE b_open>0) minute_1001_rows,
            count(*) FILTER (WHERE e_close>0) minute_close_rows,
            count(*) FILTER (WHERE signal_return BETWEEN 0.05-1e-10 AND 0.07+1e-10 AND s_volume>0) signal_rows,
            count(*) FILTER (WHERE abs(adj/prev_adj-1)>1e-8) ex_right_rows,
            count(*) FILTER (WHERE e_close>0 AND abs(e_close-d_close)>0.011) close_mismatch
            FROM read_parquet('{sql_path(cache / name)}')""").df().iloc[0].to_dict()
        audit = {k:int(v) for k,v in audit.items()}
        audit.update(year=year, minute_days=len(paths), minute_duplicates=dup)
        audits.append(audit); panel_names.append(name)
        log(f"{year}：候选 {audit['signal_rows']:,} 条；10点覆盖 {audit['minute_1000_rows']/audit['daily_rows']:.2%}")
    con.close()
    manifest = dict(version=CACHE_VERSION, signature=signature, start=start,end=end,
        daily_data_end=available_end, minute_data_end=str(pd.Timestamp(minute_files[-1].parts[-4].split('=')[1]+'-'+minute_files[-1].parts[-3].split('=')[1]+'-'+minute_files[-1].parts[-2].split('=')[1]).date()),
        minute_files=len(minute_files),panels=panel_names,audits=audits)
    write_json(manifest_path,manifest)
    pd.DataFrame(audits).to_csv(output / "data_audit.csv",index=False,encoding="utf-8-sig")
    return manifest


def fees_for_date(date, enabled=True):
    if not enabled:
        return 0.0, 0.0, 0.0
    day = pd.Timestamp(date)
    commission = 0.0003
    transfer = 0.00002 if day < pd.Timestamp("2022-04-29") else 0.00001
    stamp = 0.001 if day < pd.Timestamp("2023-08-28") else 0.0005
    return commission, transfer, stamp


def is_finite_positive(value):
    return value is not None and math.isfinite(value) and value > 0


def signal_mask(frame):
    return ((frame.signal_return >= 0.05-1e-10)
            & (frame.signal_return <= 0.07+1e-10) & (frame.s_volume > 0))


def load_panel(path):
    frame = pd.read_parquet(path)
    # DuckDB DATE落盘后是date32，pandas读回可能是Python date对象。
    # 统一为无时区Timestamp，和市场日历及账户日期保持完全一致。
    frame["date"] = pd.to_datetime(frame["date"])
    return frame


def suspected_down_lock(row, prefix, date):
    """没有历史ST及盘口队列，按板块规则和一分钟单价保守识别疑似封板。"""
    price = row.get(f"{prefix}_close")
    high = row.get(f"{prefix}_high")
    ref = row.get("prev_ref")
    if not all(is_finite_positive(v) for v in [price, high, ref]):
        return False
    code = row["htsc_code"]
    if code.startswith("688") or (code.startswith(("300", "301")) and pd.Timestamp(date) >= pd.Timestamp("2020-08-24")):
        bands = [0.20]
    else:
        bands = [0.05, 0.10]
    for band in bands:
        limit = math.floor(ref * (1 - band) * 100 + 0.5 + 1e-9) / 100
        if abs(price-limit) < 0.00501 and high <= limit + 0.00501:
            return True
    return False


def suspected_five_pct_up_lock(row):
    """仅用于预先指定的机制诊断，不把代理标签当作真实历史ST名单。"""
    if row["htsc_code"].startswith(("300", "301", "688")):
        return False
    ref=row.get("prev_ref")
    if not is_finite_positive(ref):
        return False
    limit=math.floor(ref*1.05*100+.5+1e-9)/100
    return (abs(row["s_close"]-limit)<.00501 and row["s_low"]>=limit-.00501)


def suspected_up_lock(row, date):
    """买入分钟疑似封死涨停：按分钟OHLC保守拒单，不假设能排到队。"""
    price,low,high,ref=(row.get(k) for k in ("b_open","b_low","b_high","prev_ref"))
    if not all(is_finite_positive(v) for v in (price,low,high,ref)):
        return False
    code=row["htsc_code"]
    if code.startswith("688") or (code.startswith(("300","301")) and pd.Timestamp(date)>=pd.Timestamp("2020-08-24")):
        bands=[.20]
    else:
        bands=[.05,.10]
    for band in bands:
        limit=math.floor(ref*(1+band)*100+.5+1e-9)/100
        if abs(price-limit)<.00501 and low>=limit-.00501 and high<=limit+.00501:
            return True
    return False


@dataclass
class Account:
    name: str
    label: str
    exit_mode: str
    costs: bool = True
    slippage: float = 0.0005
    weight_cap: float = 1.0
    enforce_exit_liquidity: bool = True
    enforce_entry_liquidity: bool = True
    skip_five_pct_up_locks: bool = False
    cash: float = 1.0
    positions: dict = field(default_factory=dict)
    trades: list = field(default_factory=list)
    daily: list = field(default_factory=list)
    points: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    rejected_buys: list = field(default_factory=list)
    total_fee: float = 0.0
    total_slippage: float = 0.0

    def value(self):
        return self.cash + sum(p["units"] * p["mark"] for p in self.positions.values())

    def mark(self, rows, date, morning):
        for code, pos in self.positions.items():
            row = rows.get(code)
            if row is None:
                continue
            price = row.get("s_close" if morning else "d_close")
            adj = row.get("adj")
            if is_finite_positive(price) and is_finite_positive(adj):
                pos["mark"] = price * adj
                pos["mark_date"] = date

    def sell(self, rows, date, day_index, prefix):
        commission, transfer, stamp = fees_for_date(date, self.costs)
        for code, pos in list(self.positions.items()):
            # 次日10点：严格禁止买入当日卖出。
            if self.exit_mode == "next_10" and day_index <= pos["entry_index"]:
                continue
            row = rows.get(code)
            reason = None
            if row is None or not is_finite_positive(row.get(f"{prefix}_close")):
                reason = "missing_quote"
            elif self.enforce_exit_liquidity and not is_finite_positive(row.get(f"{prefix}_volume")):
                reason = "zero_volume"
            elif self.enforce_exit_liquidity and suspected_down_lock(row, prefix, date):
                reason = "suspected_limit_down"
            if reason:
                self.blocked.append(dict(date=date,code=code,entry_date=pos["entry_date"],reason=reason))
                continue
            raw_price = row[f"{prefix}_close"]
            price = raw_price * (1-self.slippage)
            gross = pos["units"] * price * row["adj"]
            fees = gross * (commission+transfer+stamp)
            received = gross-fees
            self.cash += received
            self.total_fee += fees
            self.total_slippage += pos["units"] * raw_price * row["adj"] * self.slippage
            self.trades.append(dict(code=code,entry_date=pos["entry_date"],exit_date=date,
                entry_index=pos["entry_index"],exit_index=day_index,
                holding_sessions=day_index-pos["entry_index"],
                signal_return=pos["signal_return"],entry_raw=pos["entry_raw"],exit_raw=raw_price,
                entry_adj=pos["entry_adj"],exit_adj=row["adj"],
                gross_return=raw_price*row["adj"]/(pos["entry_raw"]*pos["entry_adj"])-1,
                net_return=received/pos["cost"]-1,
                entry_cost=pos["cost"],exit_received=received,fees=fees+pos["entry_fee"],
                delayed=day_index-pos["entry_index"] > (1 if self.exit_mode=="next_10" else 0)))
            del self.positions[code]

    def buy(self, signals, rows, date, day_index):
        candidates = [row for row in signals if row["htsc_code"] not in self.positions
                      and not (self.skip_five_pct_up_locks and suspected_five_pct_up_lock(row))]
        if not candidates or self.cash < 1e-14:
            return 0
        # 预算在看到下一分钟的成交结果之前确定。失败订单的份额留在现金。
        pre_buy_nav=self.value()
        allocation = min(self.cash/len(candidates), pre_buy_nav*self.weight_cap)
        commission, transfer, _ = fees_for_date(date, self.costs)
        bought = 0
        for row in candidates:
            code = row["htsc_code"]
            price = row.get("b_open")
            if not is_finite_positive(price) or not is_finite_positive(row.get("b_volume")):
                self.rejected_buys.append(dict(date=date,code=code,reason="missing_or_zero_volume_1001"))
                continue
            if self.enforce_entry_liquidity and suspected_up_lock(row,date):
                self.rejected_buys.append(dict(date=date,code=code,reason="suspected_limit_up_1001"))
                continue
            notional = allocation/(1+commission+transfer)
            entry_fee = allocation-notional
            adj = row["adj"]
            units = notional/(price*(1+self.slippage)*adj)
            self.cash -= allocation
            self.total_fee += entry_fee
            self.total_slippage += units*price*adj*self.slippage
            self.positions[code] = dict(units=units,mark=price*adj,mark_date=date,
                entry_date=date,entry_index=day_index,entry_raw=price,entry_adj=adj,
                signal_return=row["signal_return"],cost=allocation,entry_fee=entry_fee)
            bought += 1
        # 正收益高净值下，现金相减误差随资金规模增长；容差按交易前资产缩放。
        if self.cash < -max(1e-12,pre_buy_nav*1e-12) or not math.isfinite(self.value()):
            raise AssertionError(f"{self.name} 账户未闭合：{date}, cash={self.cash}")
        self.cash = max(0.,self.cash)
        return bought

    def record_point(self, date, clock):
        self.points.append(dict(time=pd.Timestamp(date)+pd.Timedelta(clock),nav=self.value()))

    def process(self, rows, signals, date, day_index, allow_buy):
        self.mark(rows,date,morning=True)
        self.record_point(date,"10h")
        if self.exit_mode == "next_10":
            self.sell(rows,date,day_index,"s")
        bought = self.buy(signals,rows,date,day_index) if allow_buy else 0
        self.record_point(date,"10h1min")
        self.mark(rows,date,morning=False)
        if self.exit_mode == "same_close":
            self.sell(rows,date,day_index,"e")
        self.record_point(date,"15h")
        nav = self.value()
        self.daily.append(dict(date=date,nav=nav,cash=self.cash,exposure=1-self.cash/nav,
            positions=len(self.positions),signal_count=len(signals),bought=bought,
            stale_positions=sum(p["mark_date"] < date for p in self.positions.values())))


def max_drawdown(values):
    a=np.asarray([1.,*list(values)],dtype=float)
    peaks=np.maximum.accumulate(a)
    return float((a/peaks-1).min())


def account_statistics(account):
    daily=pd.DataFrame(account.daily)
    trades=pd.DataFrame(account.trades)
    returns=daily.nav.pct_change(); returns.iloc[0]=daily.nav.iloc[0]-1
    years=((pd.Timestamp(daily.date.iloc[-1])-pd.Timestamp(daily.date.iloc[0])).days+1)/365.25
    nav=float(daily.nav.iloc[-1])
    open_value=sum(p["units"]*p["mark"] for p in account.positions.values())
    stats=dict(scenario=account.name,label=account.label,final_nav=nav,total_return=nav-1,
        annual_return=nav**(1/years)-1,max_drawdown=max_drawdown(p["nav"] for p in account.points),
        close_max_drawdown=max_drawdown(daily.nav),
        sharpe=float(returns.mean()/returns.std(ddof=1)*np.sqrt(252)) if returns.std(ddof=1)>0 else 0.,
        completed_trades=len(trades),winning_trade_rate=float((trades.net_return>0).mean()) if len(trades) else None,
        mean_trade_return=float(trades.net_return.mean()) if len(trades) else None,
        median_trade_return=float(trades.net_return.median()) if len(trades) else None,
        profit_factor=float(trades.net_return.clip(lower=0).sum()/-trades.net_return.clip(upper=0).sum()) if len(trades) and (trades.net_return<0).any() else None,
        active_buy_days=int((daily.bought>0).sum()),
        mean_new_positions=float(daily.loc[daily.bought>0,"bought"].mean()) if (daily.bought>0).any() else 0.,
        blocked_sell_attempts=len(account.blocked),delayed_trades=int(trades.delayed.sum()) if len(trades) else 0,
        rejected_buys=len(account.rejected_buys),open_positions=len(account.positions),
        limit_up_rejected_buys=sum(r["reason"]=="suspected_limit_up_1001" for r in account.rejected_buys),
        open_value_fraction=open_value/nav,stale_open_positions=sum(p["mark_date"]<daily.date.iloc[-1] for p in account.positions.values()),
        mean_eod_exposure=float(daily.exposure.mean()),fees_in_initial_nav=account.total_fee,
        slippage_in_initial_nav=account.total_slippage)
    yearly=[]; prior=1.
    for year,g in daily.groupby(pd.to_datetime(daily.date).dt.year):
        t=trades[pd.to_datetime(trades.exit_date).dt.year==year] if len(trades) else trades
        final=float(g.nav.iloc[-1])
        yearly.append(dict(scenario=account.name,year=int(year),return_net=final/prior-1,
            max_drawdown=max_drawdown(g.nav/prior),trades=len(t),
            win_rate=float((t.net_return>0).mean()) if len(t) else None,
            mean_trade=float(t.net_return.mean()) if len(t) else None))
        prior=final
    return stats,yearly


def run_research(output,manifest):
    cache=output/"cache"
    calendar=load_panel(cache/"calendar.parquet").date.tolist()
    calendar=[d for d in calendar if d<=pd.Timestamp(manifest["minute_data_end"])]
    if len(calendar)<2:
        raise ValueError("至少需要两个完整交易日")
    last_day=calendar[-1]
    index_by_day={d:i for i,d in enumerate(calendar)}
    accounts=[
        Account("same_close_quote_gross","当日收盘·理想成交无费用", "same_close",False,0.,enforce_exit_liquidity=False,enforce_entry_liquidity=False),
        Account("same_close_quote_net","当日收盘·理想成交含费用", "same_close",enforce_exit_liquidity=False,enforce_entry_liquidity=False),
        Account("same_close_gross","当日收盘·成交约束无费用", "same_close",False,0.),
        Account("same_close_net","当日收盘·成交约束含费用", "same_close"),
        Account("next_10_gross","次日10点·无费用", "next_10",False,0.),
        Account("next_10_net","次日10点·含费用", "next_10"),
        Account("next_10_slip10","次日10点·单边10bp滑点", "next_10",True,0.001),
        Account("next_10_cap5","次日10点·单股最多5%", "next_10",True,0.0005,0.05),
        Account("next_10_skip5up","次日10点·排除疑似5%涨停", "next_10",skip_five_pct_up_locks=True),
    ]
    signal_frames=[]
    missing_days=[]
    for name in manifest["panels"]:
        frame=load_panel(cache/name)
        frame=frame[frame.date<=last_day]
        log(f"模拟 {name}：{len(frame):,} 个股票日，{len(accounts)}种固定情景")
        for date,group in frame.groupby("date",sort=True):
            date=pd.Timestamp(date)
            if date not in index_by_day:
                continue
            if group.s_close.notna().sum()==0:
                missing_days.append(str(date.date()))
            mask=signal_mask(group)
            selected=group.loc[mask]
            if date<last_day:
                signal_frames.append(selected[["date","htsc_code","signal_return","s_close","b_open","b_volume","prev_ref","adj"]])
            rows={r["htsc_code"]:r for r in group.to_dict("records")}
            signals=selected.to_dict("records")
            for account in accounts:
                account.process(rows,signals,date,index_by_day[date],date<last_day)
    summaries=[]; years=[]
    for account in accounts:
        directory=output/account.name; directory.mkdir(exist_ok=True)
        statistics,yearly=account_statistics(account)
        summaries.append(statistics); years.extend(yearly)
        pd.DataFrame(account.daily).to_parquet(directory/"daily_nav.parquet",index=False)
        pd.DataFrame(account.points).to_parquet(directory/"intraday_nav.parquet",index=False)
        pd.DataFrame(account.trades).to_parquet(directory/"trades.parquet",index=False)
        pd.DataFrame(account.trades).to_csv(directory/"trades.csv",index=False,encoding="utf-8-sig")
        pd.DataFrame(account.blocked).to_parquet(directory/"blocked_sells.parquet",index=False)
        pd.DataFrame(account.rejected_buys).to_parquet(directory/"rejected_buys.parquet",index=False)
        # Python JSON保留浮点精度，不能使用pandas默认10位精度吞掉小净值账户的持仓和费用。
        write_json(directory/"open_positions.json",[dict(code=c,**p) for c,p in account.positions.items()])
        log(f"{account.label}：净值 {statistics['final_nav']:.4f}；年化 {statistics['annual_return']:.2%}；最大回撤 {statistics['max_drawdown']:.2%}")
    signals=pd.concat(signal_frames,ignore_index=True)
    signals.to_parquet(output/"signals.parquet",index=False)
    summary=pd.DataFrame(summaries)
    summary.to_csv(output/"summary.csv",index=False,encoding="utf-8-sig")
    yearly=pd.DataFrame(years)
    yearly.to_csv(output/"yearly.csv",index=False,encoding="utf-8-sig")
    signal_counts=signals.groupby("date").size().reindex(calendar[:-1],fill_value=0)
    details=dict(requested_start=manifest["start"],requested_end=manifest["end"],
        first_signal_date=str(pd.Timestamp(calendar[0]).date()),last_signal_date=str(pd.Timestamp(calendar[-2]).date()),
        last_valuation_date=str(pd.Timestamp(last_day).date()),sessions=len(calendar),signals=len(signals),
        unique_signal_stocks=int(signals.htsc_code.nunique()),no_signal_days=int((signal_counts==0).sum()),
        one_signal_days=int((signal_counts==1).sum()),fewer_than_five_signal_days=int(((signal_counts>0)&(signal_counts<5)).sum()),
        median_signals_per_active_day=float(signal_counts[signal_counts>0].median()),maximum_signals_per_day=int(signal_counts.max()),
        missing_minute_days=missing_days,results=summaries)
    # 量化幸存者偏差证据：不因为分钟/日线彼此一致就宣称历史全市场完备。
    con=duckdb.connect()
    paths=[str(cache/p) for p in manifest["panels"]]
    coverage=con.execute("""WITH life AS (SELECT htsc_code,min(date) first_date,max(date) last_date
        FROM read_parquet(?) GROUP BY htsc_code)
        SELECT count(*) total_codes,
        count(*) FILTER (WHERE last_date>=date_trunc('month',?::DATE)) codes_in_last_month,
        count(*) FILTER (WHERE last_date<date_trunc('year',?::DATE)) ceased_before_latest_year
        FROM life""",[paths,str(pd.Timestamp(last_day).date()),str(pd.Timestamp(last_day).date())]).df().iloc[0].to_dict()
    con.close()
    details["universe_coverage"]={k:int(v) for k,v in coverage.items()}
    write_json(output/"run_config.json",dict(
        start=manifest["start"],requested_end=manifest["end"],signal_lower=.05,signal_upper=.07,
        signal_time="10:00 minute close",entry_time="10:01 minute open",
        commission=.0003,slippage_default=.0005,initial_nav=1.,
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        source_signature=manifest["signature"],scenarios=[dict(name=a.name,exit_mode=a.exit_mode,
        costs=a.costs,slippage=a.slippage,weight_cap=a.weight_cap,
        enforce_exit_liquidity=a.enforce_exit_liquidity,enforce_entry_liquidity=a.enforce_entry_liquidity,
        skip_five_pct_up_locks=a.skip_five_pct_up_locks) for a in accounts]))
    write_json(output/"results.json",details)
    render_report(output,summary,yearly,details,manifest)
    log(f"研究完成：{output}")


def render_report(output,summary,yearly,details,manifest):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"]=["Microsoft YaHei","SimHei","DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"]=False
    colors={"same_close_quote_net":"#e09225","same_close_net":"#c36138","next_10_net":"#2969ba","next_10_skip5up":"#27a27c"}
    fig,axes=plt.subplots(2,1,figsize=(13,8),sharex=True,gridspec_kw={"height_ratios":[2,1]})
    for name in colors:
        frame=pd.read_parquet(output/name/"daily_nav.parquet")
        label=summary.set_index("scenario").loc[name,"label"]
        axes[0].plot(frame.date,frame.nav,label=label,color=colors[name],linewidth=1.4)
        peak=np.maximum.accumulate(np.r_[1.,frame.nav.to_numpy()])[1:]
        axes[1].plot(frame.date,(frame.nav/peak-1)*100,color=colors[name],linewidth=1)
    axes[0].set_yscale("log"); axes[0].set_ylabel("净值（对数坐标，起点1）")
    axes[0].legend(loc="best"); axes[1].set_ylabel("收盘回撤（%）")
    axes[0].set_title(f"10点涨幅+5%至+7%买入 | {details['first_signal_date']}—{details['last_valuation_date']}")
    for ax in axes:
        ax.grid(alpha=0.2)
    fig.tight_layout(); fig.savefig(output/"equity_drawdown.png",dpi=155); plt.close(fig)
    # 用户所说“年化收益曲线”同时呈现净值和从起点累计计算的CAGR，避免混淆。
    fig,axes=plt.subplots(2,1,figsize=(12,7.8),sharex=True,gridspec_kw={"height_ratios":[1.3,1]})
    cagr_frames=[]
    primary={"same_close_net":("收盘卖出（T+0理论）","#d78225"),"next_10_net":("次日10点卖出","#276bb0")}
    for name,(short_label,color) in primary.items():
        frame=pd.read_parquet(output/name/"daily_nav.parquet")
        years=(pd.to_datetime(frame.date)-pd.Timestamp(frame.date.iloc[0])).dt.days.add(1)/365.25
        annualized=np.expm1(np.log(frame.nav)/years)
        annualized=annualized.where(years>=1.)
        final_cagr=float(summary.set_index("scenario").loc[name,"annual_return"])
        axes[0].plot(frame.date,frame.nav,color=color,label=f"{short_label}  |  全期年化 {final_cagr:.2%}")
        axes[1].plot(frame.date,annualized*100,color=color,label=short_label)
        cagr_frames.append(pd.DataFrame(dict(date=frame.date,scenario=name,nav=frame.nav,expanding_cagr=annualized)))
    axes[0].set_yscale("log");axes[0].set_ylabel("净值（起点1，对数坐标）")
    axes[0].set_title(f"10点买入涨幅+5%～+7%的股票：含费收益 | 截至{details['last_valuation_date']}")
    axes[0].legend(loc="best")
    axes[1].set_ylabel("从2019年起累计年化（%）")
    axes[1].axhline(0,color="#888888",linewidth=.8)
    axes[1].set_title("累计年化曲线：满一年后展示，末值等于全期CAGR",fontsize=10)
    for ax in axes: ax.grid(alpha=.2)
    fig.tight_layout();fig.savefig(output/"annualized_return_curve.png",dpi=160);plt.close(fig)
    pd.concat(cagr_frames,ignore_index=True).to_parquet(output/"annualized_curve.parquet",index=False)
    table=summary[["label","total_return","annual_return","max_drawdown","winning_trade_rate","mean_trade_return","completed_trades","open_positions"]].copy()
    for col in ["total_return","annual_return","max_drawdown","winning_trade_rate","mean_trade_return"]:
        table[col]=table[col].map(lambda x:f"{x:.2%}")
    table.columns=["情景","累计收益","年化收益","最大回撤","单笔胜率","单笔平均收益","完成交易","未平仓"]
    yt=yearly.pivot(index="year",columns="scenario",values="return_net")[["same_close_quote_net","same_close_net","next_10_net","next_10_skip5up"]]
    yt.columns=["收盘/理想成交","收盘/成交约束","次日10点","次日10点/排除疑似5%涨停"]
    yt=yt.map(lambda x:f"{x:.2%}")
    notes=[
        f"沪深A股本地历史样本；没有使用今天的股票名单再次筛历史。北交所、B股、ETF不参与。历史总计{details['universe_coverage']['total_codes']}只，其中{details['universe_coverage']['codes_in_last_month']}只在最后一个月仍有数据，且没有2026年以前就终止数据的股票：存在明显历史退市样本缺失及幸存者偏差。",
        "10:00分钟收盘价相对除权调整后的上一交易收盘价，涨幅包含+5%和+7%两端；要求10:00该分钟有成交。10:01分钟开盘价买入，避免用筛选价格假设无延迟成交。",
        "当日收盘方案属于违反普通A股T+1的理论对照，不代表当天新买股票可以实盘卖出。次日指下一市场交易日，10:00分钟收盘价卖出后再筛选和买入。",
        "每次将可用现金等分给全部候选，无候选则持有现金；尚未卖出的股票不重复买。买单无行情或无成交时该份额留现金，不事后重新分配。",
        "上涨策略额外检查10:01买入分钟疑似封死涨停，按5%/10%/20%价格边界与单价分钟保守拒单；该份额留现金。理想成交对照不做涨停拒单；精确历史ST和盘口队列仍然缺失，因此拒单仅为保守代理。",
        "卖出遇到缺失行情、零成交或疑似封死跌停，留仓至下一交易日相同退出时点。历史ST标签与逐笔盘口未齐全：主板按5%/10%、创业板改革后及科创板按20%的单价分钟保守识别，可能误判。",
        "另列收盘理想成交：不做涨停买入拒单，只要有收盘报价就假设能够卖出，忽略卖出零成交和封死跌停，是纯价格对照。排除疑似5%涨停情景只用10点已知价格筛除并重新分配候选预算，不能等同正式剔除历史ST。",
        "含费方案：双边佣金万三；卖出印花税2023-08-28前千一、之后万五；双边过户费2022-04-29前十万分之二、之后十万分之一；默认双边滑点各万五。10bp情景各千一。费率作为研究假设，佣金不另加最低5元。",
        "归一化资金、允许小数份额；未建模100股整手、订单队列、市场冲击和成交量容量。不能把归一化净值无上限等比例放大为实际可赚金额。",
        "原始除权事件按生效日累计dr构造总回报价格：遵循生产数据约定，生效日=原始event_date+1自然日，仅当前及过去生效事件参与。持有跨除权用价格×累计因子估值，等同理想化红利再投资；未细分到账日、红利税和配股认购现金。",
        "最后一个交易日停止新增买入，留给次日10点方案退出；未能退出的持仓按最后可得收盘估值，未当作已经卖出，未平仓清单单独保存。",
        "总收益、年化及年度收益使用含现金账户净值，空仓日包含在内；单笔平均收益/胜率仅完成交易。最大回撤取每日10:00、买入后和收盘三个采样点，不代表逐分钟最大回撤；图中是收盘回撤。",
        "累计年化曲线为 NAV^(365.25/已过自然日数)-1，仅从满一年起显示；逐年收益为各年实际收益，2026部分年度不再年化。两者不混称。",
        "2019年至今为同一固定规则的历史复盘，没有调参择优，结果不是未来收益保证。",
    ]
    image64=base64.b64encode((output/"equity_drawdown.png").read_bytes()).decode("ascii")
    annual64=base64.b64encode((output/"annualized_return_curve.png").read_bytes()).decode("ascii")
    title="10点买入涨幅5%—7%股票：历史研究"
    html=f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{title}</title>
    <style>body{{font-family:'Microsoft YaHei',sans-serif;max-width:1200px;margin:35px auto;padding:0 24px;color:#172235;line-height:1.75}}table{{border-collapse:collapse;width:100%;font-size:14px;margin:20px 0}}th,td{{padding:9px;border-bottom:1px solid #dfe4ec;text-align:right}}th{{background:#f1f4f8}}li{{margin:10px 0}}img{{width:100%}}h1,h2{{line-height:1.4}}.note{{padding:15px;background:#fff5dc}}</style>
    <h1>{title}</h1><p>信号：{details['first_signal_date']} 至 {details['last_signal_date']}；估值/退出截止：{details['last_valuation_date']}。共 {details['sessions']:,} 个交易日、{details['signals']:,} 条候选、{details['unique_signal_stocks']:,} 只股票。</p>
    <p class="note">当日收盘卖出仅为理论对照。这里是本地历史样本和分钟撮合假设下的研究，不能当作完整可执行实盘收益。</p>
    <h2>净值与累计年化收益曲线</h2><img src="data:image/png;base64,{annual64}" alt="净值及累计年化收益曲线">
    <h2>整体表现</h2>{table.to_html(index=False,border=0)}<img src="data:image/png;base64,{image64}" alt="累计净值与回撤">
    <h2>逐年表现</h2>{yt.to_html(border=0)}<p>2026年为截至9月24日的部分年度；不把当年收益当作全年收益。</p>
    <h2>样本与集中度</h2><p>无候选日 {details['no_signal_days']} 天；仅1只候选 {details['one_signal_days']} 天；1—4只候选 {details['fewer_than_five_signal_days']} 天；有信号日候选中位数 {details['median_signals_per_active_day']:.0f} 只，最多 {details['maximum_signals_per_day']:,} 只。</p>
    <h2>研究口径与限制</h2><ol>{''.join('<li>'+n+'</li>' for n in notes)}</ol>
    <h2>数据核验</h2>{pd.DataFrame(manifest['audits']).to_html(index=False,border=0)}
    <p>同目录提供 results.json、yearly.csv、各情景逐日净值、交易明细、受阻卖单和未平仓持仓，以及源文件指纹。</p></html>"""
    (output/"report.html").write_text(html,encoding="utf-8")
    markdown=f"# {title}\n\n信号 {details['first_signal_date']} 至 {details['last_signal_date']}；估值至 {details['last_valuation_date']}。\n\n"
    markdown+=table.to_markdown(index=False)+"\n\n## 逐年表现\n\n"+yt.to_markdown()+"\n\n## 口径\n\n"+"\n".join('- '+n for n in notes)
    (output/"report.md").write_text(markdown,encoding="utf-8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",default="2019-01-01")
    parser.add_argument("--end",default="2026-09-29")
    parser.add_argument("--output-dir",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--extract-only",action="store_true")
    args=parser.parse_args()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    manifest=build_cache(args.output_dir,args.start,args.end)
    log(f"缓存完成，分钟截止 {manifest['minute_data_end']}")
    if not args.extract_only:
        run_research(args.output_dir,manifest)


if __name__ == "__main__":
    main()
