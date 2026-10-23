#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立研究：10点涨跌幅[-3%,0%]与[0%,+3%]分别等权买入，收盘/次日10点退出。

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
DEFAULT_OUTPUT = ROOT / "outputs/tenam_near_zero_research_20260929"
CACHE_VERSION = 4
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
            count(*) FILTER (WHERE signal_return BETWEEN -.03-1e-10 AND 1e-10 AND s_volume>0) signals_down3_0,
            count(*) FILTER (WHERE signal_return BETWEEN -1e-10 AND .03+1e-10 AND s_volume>0) signals_up0_3,
            count(*) FILTER (WHERE abs(signal_return)<=1e-10 AND s_volume>0) zero_overlap,
            count(*) FILTER (WHERE abs(adj/prev_adj-1)>1e-8) ex_right_rows,
            count(*) FILTER (WHERE e_close>0 AND abs(e_close-d_close)>0.011) close_mismatch
            FROM read_parquet('{sql_path(cache / name)}')""").df().iloc[0].to_dict()
        audit = {k:int(v) for k,v in audit.items()}
        audit.update(year=year, minute_days=len(paths), minute_duplicates=dup)
        audits.append(audit); panel_names.append(name)
        log(f"{year}：候选 {audit['signals_down3_0']+audit['signals_up0_3']:,} 条；10点覆盖 {audit['minute_1000_rows']/audit['daily_rows']:.2%}")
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


def signal_mask(frame, lower=-.03, upper=0.):
    return ((frame.signal_return >= lower-1e-10)
            & (frame.signal_return <= upper+1e-10) & (frame.s_volume > 0))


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


BANDS={"down3_0":(-.03,0.,"−3%～0%"),"up0_3":(0.,.03,"0%～+3%")}


def flush_month(output,accounts,signal_parts,year,month):
    """只清除已落盘的历史明细，持仓、现金及净值状态完整保留。"""
    total=0
    for account in accounts.values():
        for attr,folder in [("trades","trades"),("blocked","blocked_sells"),("rejected_buys","rejected_buys")]:
            rows=getattr(account,attr)
            if not rows:
                continue
            path=output/account.name/folder/f"year={year}"/f"month={month:02d}"
            path.mkdir(parents=True,exist_ok=True)
            pd.DataFrame(rows).to_parquet(path/"merged.parquet",index=False,compression="zstd")
            if attr=="trades": total+=len(rows)
            rows.clear()
    for band,frames in signal_parts.items():
        if frames:
            path=output/"signals"/f"band={band}"/f"year={year}"/f"month={month:02d}"
            path.mkdir(parents=True,exist_ok=True)
            pd.concat(frames,ignore_index=True).to_parquet(path/"merged.parquet",index=False,compression="zstd")
            frames.clear()
    if month in (3,6,9,12):
        log(f"{year}-{month:02d} 已保存当月 {total:,} 笔完成交易，持仓状态继续保留")


def summarize_account(output,account,band):
    daily=pd.DataFrame(account.daily)
    d=output/account.name;d.mkdir(exist_ok=True)
    daily.to_parquet(d/"daily_nav.parquet",index=False)
    pd.DataFrame(account.points).to_parquet(d/"intraday_nav.parquet",index=False)
    write_json(d/"open_positions.json",[dict(code=c,**p) for c,p in account.positions.items()])
    con=duckdb.connect();con.execute("SET threads=2");con.execute("SET memory_limit='4GB'")
    trade_path=sql_path(d/"trades/year=*/month=*/merged.parquet")
    trades=con.execute(f"""SELECT count(*) completed_trades,
        avg(CASE WHEN net_return>0 THEN 1. ELSE 0. END) winning_trade_rate,
        avg(net_return) mean_trade_return,median(net_return) median_trade_return,
        sum(greatest(net_return,0)) / nullif(-sum(least(net_return,0)),0) profit_factor,
        sum(CASE WHEN delayed THEN 1 ELSE 0 END) delayed_trades,
        avg(holding_sessions) mean_holding_sessions,sum(fees) total_fees
        FROM read_parquet('{trade_path}')""").df().iloc[0].to_dict()
    by_year=con.execute(f"""SELECT year(exit_date) y,count(*) n,
        avg(CASE WHEN net_return>0 THEN 1. ELSE 0. END) win_rate,
        avg(net_return) mean_trade FROM read_parquet('{trade_path}') GROUP BY 1""").df().set_index("y")
    counts={}
    for folder in ["blocked_sells","rejected_buys"]:
        files=list((d/folder).glob("year=*/month=*/merged.parquet"))
        counts[folder]=int(con.execute("SELECT count(*) FROM read_parquet(?)",[[str(p) for p in files]]).fetchone()[0]) if files else 0
    con.close()
    returns=daily.nav.pct_change();returns.iloc[0]=daily.nav.iloc[0]-1
    years=((pd.Timestamp(daily.date.iloc[-1])-pd.Timestamp(daily.date.iloc[0])).days+1)/365.25
    nav=float(daily.nav.iloc[-1])
    open_value=sum(p["units"]*p["mark"] for p in account.positions.values())
    result=dict(scenario=account.name,band=band,label=account.label,
        final_nav=nav,total_return=nav-1,annual_return=nav**(1/years)-1,
        max_drawdown=max_drawdown(p["nav"] for p in account.points),
        close_max_drawdown=max_drawdown(daily.nav),
        sharpe=float(returns.mean()/returns.std()*np.sqrt(252)),
        **{k:float(v) for k,v in trades.items()},
        blocked_sell_attempts=counts["blocked_sells"],rejected_buys=counts["rejected_buys"],
        open_positions=len(account.positions),open_value_fraction=open_value/nav,
        stale_open_positions=sum(p["mark_date"]<daily.date.iloc[-1] for p in account.positions.values()),
        active_buy_days=int((daily.bought>0).sum()),
        mean_positions_bought=float(daily.loc[daily.bought>0,"bought"].mean()),
        mean_eod_exposure=float(daily.exposure.mean()),fees_in_initial_nav=account.total_fee,
        slippage_in_initial_nav=account.total_slippage)
    for key in ["completed_trades","delayed_trades"]: result[key]=int(result[key])
    assert result["total_fees"]==0. and account.total_fee==0. and account.total_slippage==0.
    yearly=[];prior=1.
    for year,g in daily.groupby(pd.to_datetime(daily.date).dt.year):
        final=float(g.nav.iloc[-1])
        t=by_year.loc[year] if year in by_year.index else dict(n=0,win_rate=np.nan,mean_trade=np.nan)
        yearly.append(dict(scenario=account.name,year=int(year),return_net=final/prior-1,
            max_drawdown=max_drawdown(g.nav/prior),trades=int(t["n"]),win_rate=float(t["win_rate"]),mean_trade=float(t["mean_trade"])))
        prior=final
    return result,yearly


def run_research(output,manifest):
    cache=output/"cache"
    calendar=load_panel(cache/"calendar.parquet").date.tolist()
    calendar=[pd.Timestamp(d) for d in calendar if d<=pd.Timestamp(manifest["minute_data_end"])]
    if len(calendar)<2: raise ValueError("至少需要两个交易日")
    index_by_day={d:i for i,d in enumerate(calendar)}
    accounts={};settings=[]
    for band,(lower,upper,label) in BANDS.items():
        for mode,title in [("same_close","收盘卖出（T+0理论）"),("next_10","次日10点卖出")]:
            name=f"{band}_{mode}"
            accounts[name]=Account(name,f"{label} · {title}",mode,False,0.)
            settings.append(dict(name=name,band=band,lower=lower,upper=upper,exit_mode=mode,
                costs=False,slippage=0.,enforce_entry_liquidity=True,enforce_exit_liquidity=True))
    write_json(output/"run_config.json",dict(start=manifest["start"],requested_end=manifest["end"],
        last_signal_date=str(calendar[-2].date()),last_valuation_date=str(calendar[-1].date()),
        source_signature=manifest["signature"],snapshot_version=4,
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        initial_nav=1.,signal_time="10:00 close",entry_time="10:01 open",zero_in_both=True,scenarios=settings))
    signal_parts={b:[] for b in BANDS};signal_counts={b:[] for b in BANDS};current_month=None
    for name in manifest["panels"]:
        frame=load_panel(cache/name);frame=frame[frame.date<=calendar[-1]]
        log(f"模拟 {name}：{len(frame):,} 个股票日，4种零成本情景；明细按月落盘")
        for date,group in frame.groupby("date",sort=True):
            date=pd.Timestamp(date)
            if date not in index_by_day: continue
            month=(date.year,date.month)
            if current_month is not None and month!=current_month:
                flush_month(output,accounts,signal_parts,*current_month)
            current_month=month
            rows={r["htsc_code"]:r for r in group.to_dict("records")}
            for band,(lower,upper,_) in BANDS.items():
                selected=group.loc[signal_mask(group,lower,upper)]
                signals=[rows[code] for code in selected.htsc_code]
                if date<calendar[-1]:
                    signal_parts[band].append(selected[["date","htsc_code","signal_return","s_close","b_open","b_volume","prev_ref","adj"]])
                    signal_counts[band].append(dict(date=date,count=len(selected)))
                for mode in ["same_close","next_10"]:
                    accounts[f"{band}_{mode}"].process(rows,signals,date,index_by_day[date],date<calendar[-1])
    if current_month: flush_month(output,accounts,signal_parts,*current_month)
    summaries=[];years=[]
    for band in BANDS:
        pd.DataFrame(signal_counts[band]).to_parquet(output/f"signal_counts_{band}.parquet",index=False)
    for name,account in accounts.items():
        band=name.rsplit("_same_close",1)[0] if name.endswith("_same_close") else name.rsplit("_next_10",1)[0]
        statistics,yearly=summarize_account(output,account,band)
        summaries.append(statistics);years.extend(yearly)
        log(f"{account.label}：净值 {statistics['final_nav']:.6f}；年化 {statistics['annual_return']:.2%}；最大回撤 {statistics['max_drawdown']:.2%}")
    summary=pd.DataFrame(summaries);yearly=pd.DataFrame(years)
    summary.to_csv(output/"summary.csv",index=False,encoding="utf-8-sig")
    yearly.to_csv(output/"yearly.csv",index=False,encoding="utf-8-sig")
    details=dict(first_signal_date=str(calendar[0].date()),last_signal_date=str(calendar[-2].date()),
        last_valuation_date=str(calendar[-1].date()),sessions=len(calendar),zero_in_both=True,
        bands={b:dict(lower=BANDS[b][0],upper=BANDS[b][1],signals=sum(x["count"] for x in v),
            mean_candidates=float(np.mean([x["count"] for x in v])),median_candidates=float(np.median([x["count"] for x in v]))) for b,v in signal_counts.items()},
        results=summaries)
    write_json(output/"results.json",details)
    render_report(output,summary,yearly,details,manifest)
    log(f"完成：{output}")


def render_report(output,summary,yearly,details,manifest):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    plt.rcParams["font.sans-serif"]=["Microsoft YaHei","SimHei","DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"]=False
    colors={"down3_0_same_close":"#d78225","down3_0_next_10":"#276bb0",
            "up0_3_same_close":"#24936e","up0_3_next_10":"#9556a8"}
    fig,axes=plt.subplots(2,1,figsize=(13,8.5),sharex=True,gridspec_kw={"height_ratios":[1.3,1]})
    curves=[]
    for name,color in colors.items():
        d=pd.read_parquet(output/name/"daily_nav.parquet")
        row=summary.set_index("scenario").loc[name]
        years=(pd.to_datetime(d.date)-pd.Timestamp(d.date.iloc[0])).dt.days.add(1)/365.25
        annualized=np.expm1(np.log(d.nav)/years).where(years>=1.)
        assert np.isclose(annualized.iloc[-1],row.annual_return,rtol=1e-12,atol=1e-12)
        axes[0].plot(d.date,d.nav,color=color,label=f"{row.label}  |  年化 {row.annual_return:.2%}",linewidth=1.35)
        axes[1].plot(d.date,annualized,color=color,linewidth=1.35)
        curves.append(pd.DataFrame(dict(date=d.date,scenario=name,nav=d.nav,expanding_cagr=annualized)))
    axes[0].set_yscale("log");axes[0].set_ylabel("净值（起点1，对数坐标）")
    axes[0].set_title("每天10点按涨跌幅买入：−3%～0% 与 0%～+3%\n零佣金 · 零税费 · 零滑点",fontsize=13)
    axes[0].legend(fontsize=9,loc="best")
    axes[1].set_ylabel("自2019年起累计年化收益率")
    axes[1].yaxis.set_major_formatter(PercentFormatter(xmax=1.))
    axes[1].set_title("累计年化：满一年后显示，末值等于全期CAGR",fontsize=10)
    axes[1].axhline(0,color="#888888",linewidth=.8)
    axes[1].set_xlabel(f"{details['first_signal_date']}—{details['last_valuation_date']}；10:01买入；保留买卖受阻处理")
    for ax in axes: ax.grid(alpha=.2)
    fig.tight_layout();fig.savefig(output/"zero_cost_return_curve.png",dpi=165);plt.close(fig)
    pd.concat(curves,ignore_index=True).to_parquet(output/"annualized_curve.parquet",index=False)
    table=summary[["label","annual_return","total_return","max_drawdown","winning_trade_rate","completed_trades"]].copy()
    for col in ["annual_return","total_return","max_drawdown","winning_trade_rate"]: table[col]=table[col].map(lambda v:f"{v:.2%}")
    table.columns=["情景","年化收益","累计收益","最大回撤","单笔胜率","完成交易"]
    table["完成交易"]=table["完成交易"].map(lambda v:f"{v:,}")
    yt=yearly.pivot(index="year",columns="scenario",values="return_net")[list(colors)]
    yt.columns=[summary.set_index("scenario").loc[k,"label"] for k in colors]
    yt=yt.map(lambda v:f"{v:.2%}")
    notes=[
        "两个区间含端点；恰好0%的股票分别进入两组独立账户，不是两组同时共用一笔资金。",
        "10点分钟收盘相对除权调整后的昨收筛选，10:01分钟开盘等权买入。原始除权事件日+1自然日生效，沿用上一轮已核验约定。",
        "每组每天将可用现金等权分给候选，未成交份额留现金，未卖出持仓不重复买。佣金、印花税、过户费、滑点均为0。",
        "买入分钟缺行情、无成交或疑似封死涨停则拒单；卖出缺行情、零成交或疑似封死跌停则延期到下一市场交易日同一时点。历史ST与盘口不完整，封板判断仅为保守分钟代理。",
        "当天收盘退出是T+0理论对照；次日10点退出严格按下一市场交易日进行。最后交易日不新开仓，期末未平仓按最后可得价格估值而非假装成交。",
        "归一化资金允许小数份额，未模拟整手、最低佣金、容量、冲击及分红到账税费。每天可能涉及数千只股票，不能直接将曲线视为真实账户可复制的收益。",
        "原始历史样本5231只，5218只在2026年9月仍有记录，未发现2026年前终止行情的股票，存在明显幸存者偏差。",
        "年化按实际自然日跨度计算；图中累计年化仅满一年后展示。逐年表是年度实际收益，2026为截至9月24日的部分年度。",
        "最大回撤取每日10:00、买入后和收盘三个估值点。单笔平均收益不等同于每日等权账户收益，不能将全体交易均值直接按交易日复利。",
        "交易和信号逐月保存到Parquet，计算期间仅释放已落盘明细，现金及持仓跨月连续，不改变既有业务逻辑。",
    ]
    image64=base64.b64encode((output/"zero_cost_return_curve.png").read_bytes()).decode("ascii")
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>10点买入−3%～0%及0%～+3%：零成本回测</title>
    <style>body{{max-width:1200px;margin:30px auto;padding:0 24px;font:15px/1.75 "Microsoft YaHei",sans-serif;color:#203047}}img{{width:100%}}table{{width:100%;border-collapse:collapse}}td,th{{padding:9px;border-bottom:1px solid #ddd;text-align:right}}li{{margin:8px 0}}</style></head><body>
    <h1>10点买入−3%～0%及0%～+3%：零成本回测</h1>
    <p>{details['first_signal_date']}至{details['last_valuation_date']}，{details['sessions']}个交易日；最后买入日{details['last_signal_date']}。两组均含0%。</p>
    {table.to_html(index=False,border=0)}<img src="data:image/png;base64,{image64}" alt="两组涨跌幅的零成本净值及累计年化">
    <h2>逐年收益</h2>{yt.to_html(border=0)}<h2>样本</h2>{pd.DataFrame(details['bands']).T.to_html(border=0)}
    <h2>口径与边界</h2><ol>{''.join('<li>'+n+'</li>' for n in notes)}</ol>
    <p>同目录提供逐日净值、汇总CSV、交易/受阻明细Parquet、未平仓JSON和独立核验文件。</p></body></html>'''
    (output/"report.html").write_text(html,encoding="utf-8")
    (output/"report.md").write_text("# 10点买入−3%～0%及0%～+3%：零成本回测\n\n"+table.to_markdown(index=False)+"\n\n"+yt.to_markdown()+"\n\n"+"\n".join('- '+n for n in notes),encoding="utf-8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",default="2019-01-01")
    parser.add_argument("--end",default="2026-09-29")
    parser.add_argument("--output-dir",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--extract-only",action="store_true")
    args=parser.parse_args();args.output_dir.mkdir(parents=True,exist_ok=True)
    manifest=build_cache(args.output_dir,args.start,args.end)
    if not args.extract_only: run_research(args.output_dir,manifest)


if __name__=="__main__": main()


