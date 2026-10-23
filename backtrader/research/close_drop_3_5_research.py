#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立研究：收盘跌幅−5%～−3%，收盘价买入，次日开盘/10点/收盘退出。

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
DEFAULT_OUTPUT = ROOT / "outputs/close_drop_3_5_research_20260929"
CACHE_VERSION = 5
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


def signal_mask(frame, lower=-.05, upper=-.03):
    values=frame.signal_return.round(10)
    return values.between(lower,upper) & (frame.d_volume>0)


def load_panel(path):
    frame = pd.read_parquet(path)
    # DuckDB DATE落盘后是date32，pandas读回可能是Python date对象。
    # 统一为无时区Timestamp，和市场日历及账户日期保持完全一致。
    frame["date"] = pd.to_datetime(frame["date"])
    return frame


def suspected_down_lock(row, prefix, date):
    """没有历史ST及盘口队列，按板块规则和一分钟单价保守识别疑似封板。"""
    price = row.get(f"{prefix}_close")
    high = price if prefix == "o" else row.get(f"{prefix}_high")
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


def suspected_up_lock(row, date):
    """买入分钟疑似封死涨停：按分钟OHLC保守拒单，不假设能排到队。"""
    price,low,high,ref=(row.get(k) for k in ("e_close","e_low","e_high","prev_ref"))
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
    cash: float = 1.0
    positions: dict = field(default_factory=dict)
    trades: list = field(default_factory=list)
    daily: list = field(default_factory=list)
    points: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    rejected_buys: list = field(default_factory=list)
    total_fee: float = 0.0
    total_slippage: float = 0.0
    sleeve: int = 0

    def value(self):
        return self.cash + sum(p["units"] * p["mark"] for p in self.positions.values())

    def mark(self, rows, date, price_key):
        for code, pos in self.positions.items():
            row = rows.get(code)
            if row is None:
                continue
            price = row.get(price_key)
            adj = row.get("adj")
            if is_finite_positive(price) and is_finite_positive(adj):
                pos["mark"] = price * adj
                pos["mark_date"] = date

    def sell(self, rows, date, day_index, prefix):
        commission, transfer, stamp = fees_for_date(date, self.costs)
        for code, pos in list(self.positions.items()):
            # 次日10点：严格禁止买入当日卖出。
            if day_index <= pos["entry_index"]:
                continue
            row = rows.get(code)
            reason = None
            if row is None or not is_finite_positive(row.get(f"{prefix}_close")):
                reason = "missing_quote"
            elif self.enforce_exit_liquidity and not is_finite_positive(row.get(f"{prefix}_volume")):
                reason = "zero_volume"
            elif prefix == "o" and (not is_finite_positive(row.get("o_open")) or abs(row["o_open"]-row["d_open"])>.011):
                reason = "opening_quote_mismatch"
            elif self.enforce_exit_liquidity and suspected_down_lock(row, prefix, date):
                reason = "suspected_limit_down"
            if reason:
                self.blocked.append(dict(date=date,code=code,entry_date=pos["entry_date"],reason=reason))
                continue
            # 日线为规范的分币报价，分钟收盘浮点值可能有float32精度误差。
            raw_price = row["d_close"] if prefix == "e" else row[f"{prefix}_close"]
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
                delayed=day_index-pos["entry_index"] > 1))
            del self.positions[code]

    def buy(self, signals, rows, date, day_index):
        candidates = [row for row in signals if row["htsc_code"] not in self.positions]
        pre_buy_nav=self.value()
        if not candidates or self.cash <= max(1e-300, pre_buy_nav*1e-14):
            return 0
        # 按收盘信号等权分配；同一收盘价成交属于明确标记的理想化假设。
        allocation = min(self.cash/len(candidates), pre_buy_nav*self.weight_cap)
        commission, transfer, _ = fees_for_date(date, self.costs)
        bought = 0
        for row in candidates:
            code = row["htsc_code"]
            price = row.get("d_close")
            if not is_finite_positive(price) or not is_finite_positive(row.get("e_close")) or not is_finite_positive(row.get("e_volume")):
                self.rejected_buys.append(dict(date=date,code=code,reason="missing_or_zero_volume_1500"))
                continue
            if abs(price-row["e_close"])>.011:
                self.rejected_buys.append(dict(date=date,code=code,reason="closing_quote_mismatch"))
                continue
            if self.enforce_entry_liquidity and suspected_up_lock(row,date):
                self.rejected_buys.append(dict(date=date,code=code,reason="suspected_limit_up_1500"))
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
        if self.cash < -max(1e-300,pre_buy_nav*1e-12) or not math.isfinite(self.value()):
            raise AssertionError(f"{self.name} 账户未闭合：{date}, cash={self.cash}")
        self.cash = max(0.,self.cash)
        return bought

    def record_point(self, date, clock):
        self.points.append(dict(time=pd.Timestamp(date)+pd.Timedelta(clock),nav=self.value()))

    def process(self, rows, signals, date, day_index, allow_buy):
        self.mark(rows,date,"d_open")
        self.record_point(date,"9h30min")
        if self.exit_mode=="next_open":
            self.sell(rows,date,day_index,"o")
        self.mark(rows,date,"s_close")
        self.record_point(date,"10h")
        if self.exit_mode=="next_10":
            self.sell(rows,date,day_index,"s")
        self.mark(rows,date,"d_close")
        self.record_point(date,"15h")
        # 同一收盘价先卖后买是理想化净额换仓，不能当成真实收盘集合竞价指令。
        if self.exit_mode=="next_close":
            self.sell(rows,date,day_index,"e")
        bought=self.buy(signals,rows,date,day_index) if allow_buy else 0
        self.record_point(date,"15h")
        nav=self.value()
        self.daily.append(dict(date=date,nav=nav,cash=self.cash,exposure=1-self.cash/nav,
            positions=len(self.positions),signal_count=len(signals),bought=bought,
            stale_positions=sum(p["mark_date"]<date for p in self.positions.values())))


def max_drawdown(values):
    a=np.asarray([1.,*list(values)],dtype=float)
    peaks=np.maximum.accumulate(a)
    return float((a/peaks-1).min())


BANDS={"down5_3":(-.05,-.03,"收盘−5%～−3%")}
MODES={"next_open":"次日开盘卖出","next_10":"次日10点卖出","next_close":"次日收盘卖出"}


def flush_month(output,accounts,signal_parts,year,month):
    """只清除已落盘的历史明细，持仓、现金及净值状态完整保留。"""
    total=0
    for account in accounts.values():
        for attr,folder in [("trades","trades"),("blocked","blocked_sells"),("rejected_buys","rejected_buys")]:
            rows=getattr(account,attr)
            if not rows:
                continue
            path=output/account.name/folder/f"sleeve={account.sleeve}"/f"year={year}"/f"month={month:02d}"
            path.mkdir(parents=True,exist_ok=True)
            pd.DataFrame(rows).assign(sleeve=account.sleeve).to_parquet(path/"merged.parquet",index=False,compression="zstd")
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
    write_json(d/"open_positions.json",[dict(p,code=c,sleeve=0) for c,p in account.positions.items()])
    con=duckdb.connect();con.execute("SET threads=2");con.execute("SET memory_limit='4GB'")
    trade_path=sql_path(d/"trades/sleeve=*/year=*/month=*/merged.parquet")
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
        files=list((d/folder).glob("sleeve=*/year=*/month=*/merged.parquet"))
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


def prepare_cache(output, start, end):
    import shutil
    source=ROOT/"outputs/tenam_percent_bins_research_20260929/cache"
    old=json.loads((source/"manifest.json").read_text(encoding="utf-8"))
    minute_files=source_files(DATA/"stock_basic_data_mins",start,end,daily=True)
    inputs=(minute_files+source_files(DATA/"stock_basic_data_daily","2018-01-01",end)
            +source_files(DATA/"stock_adj_daily_raw","2010-01-01",end))
    signature=file_signature(inputs)
    if (old["version"],old["signature"],old["start"],old["end"])!=(4,signature,start,end):
        raise RuntimeError("已验证价格快照与当前生产源不一致，需先重新生成价格快照，不能使用过期缓存。")
    cache=output/"cache"
    cache.mkdir(parents=True,exist_ok=True)
    if (cache/"manifest.json").exists():
        ready=json.loads((cache/"manifest.json").read_text(encoding="utf-8"))
        if ready.get("version")==CACHE_VERSION and ready.get("signature")==signature:
            for filename,digest in ready["snapshot_sha256"].items():
                assert hashlib.sha256((cache/filename).read_bytes()).hexdigest()==digest
            log("复用本研究已核验的收盘信号及开盘快照")
            return ready
    for name in ["calendar.parquet","events.parquet"]:
        shutil.copy2(source/name,cache/name)
    con=duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='5GB'")
    audits=[]
    source_hashes={}
    for filename in old["panels"]:
        year=int(filename.split('_')[1].split('.')[0])
        paths=[str(p) for p in minute_files if f"year={year}" in p.parts]
        source_hashes[filename]=hashlib.sha256((source/filename).read_bytes()).hexdigest()
        if filename in old.get("snapshot_sha256",{}):
            assert source_hashes[filename]==old["snapshot_sha256"][filename]
        log(f"提取 {year} 年9:30开盘分钟，并连接已验证的日线、10点和收盘价格")
        con.execute(f"""CREATE OR REPLACE TABLE opening AS SELECT htsc_code,cast(time AS DATE) date,
            open o_open,high o_bar_high,low o_low,volume o_volume
            FROM read_parquet(?,union_by_name=true)
            WHERE cast(time AS TIME)=TIME '09:30' AND {CODE_FILTER}""",[paths])
        duplicate=con.execute("SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM opening GROUP BY ALL HAVING n>1)").fetchone()[0]
        assert duplicate==0
        con.execute(f"""COPY (SELECT p.* EXCLUDE(signal_return),p.signal_return signal_return_1000,
            p.d_close/p.prev_ref-1 signal_return,p.d_open o_close,p.d_open o_high,
            o.o_open,o.o_bar_high,o.o_low,o.o_volume
            FROM read_parquet(?) p LEFT JOIN opening o USING(htsc_code,date)
            ORDER BY p.date,p.htsc_code) TO '{sql_path(cache/filename)}' (FORMAT PARQUET,COMPRESSION ZSTD)""",[str(source/filename)])
        audit=con.execute("""SELECT count(*) n,count(*) FILTER(WHERE o_volume>0) opening_liquid,
            count(*) FILTER(WHERE o_volume>0 AND abs(o_open-d_open)>.011) opening_price_mismatch,
            count(*) FILTER(WHERE e_close>0 AND abs(e_close-d_close)>.011) closing_price_mismatch,
            count(*) FILTER(WHERE round(signal_return,10) BETWEEN -.05 AND -.03 AND d_volume>0) signals
            FROM read_parquet(?)""",[str(cache/filename)]).df().iloc[0].to_dict()
        audit={k:int(v) for k,v in audit.items()}
        audit.update(year=year,opening_duplicates=duplicate)
        audits.append(audit)
        log(f"{year}：收盘候选 {audit['signals']:,} 条；开盘价格不一致 {audit['opening_price_mismatch']} 条")
    con.close()
    manifest=dict(version=CACHE_VERSION,signature=signature,start=start,end=end,
        daily_data_end=old["daily_data_end"],minute_data_end=old["minute_data_end"],
        minute_files=len(minute_files),panels=old["panels"],audits=audits,
        price_snapshot_source=str(source),source_snapshot_sha256=source_hashes,
        snapshot_sha256={n:hashlib.sha256((cache/n).read_bytes()).hexdigest()
                         for n in old["panels"]+["calendar.parquet","events.parquet"]})
    write_json(cache/"manifest.json",manifest)
    pd.DataFrame(audits).to_csv(output/"data_audit.csv",index=False,encoding="utf-8-sig")
    return manifest


def save_prior_hashes(output):
    hashes={}
    for base in (ROOT/"outputs").glob("tenam*research_20260929"):
        for name in ["summary.csv","yearly.csv","results.json","report.html","run_config.json"]:
            p=base/name
            if p.exists():
                hashes[p.relative_to(ROOT).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
    for p in (ROOT/"backtrader/research").glob("*tenam*research.py"):
        hashes[p.relative_to(ROOT).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
    write_json(output/"prior_result_hashes.json",hashes)


def calculate_forward_returns(output,manifest,calendar):
    """每条收盘信号严格连接下一市场交易日，仅作价格统计，不冒充可成交账户。"""
    con=duckdb.connect()
    con.execute("SET threads=2")
    dates=pd.DataFrame(dict(date=calendar[:-1],next_date=calendar[1:]))
    con.register("dates",dates)
    paths=[str(output/"cache"/p) for p in manifest["panels"]]
    con.read_parquet(paths).create_view("p")
    forward=con.execute("""SELECT a.htsc_code,a.date,d.next_date,a.signal_return,a.d_close entry_close,
        a.adj entry_adj,b.adj exit_adj,b.d_open next_open,b.s_close next_10,b.d_close next_close,
        b.d_open*b.adj/(a.d_close*a.adj)-1 return_next_open,
        b.s_close*b.adj/(a.d_close*a.adj)-1 return_next_10,
        b.d_close*b.adj/(a.d_close*a.adj)-1 return_next_close
        FROM p a JOIN dates d ON a.date=d.date LEFT JOIN p b ON b.htsc_code=a.htsc_code AND b.date=d.next_date
        WHERE round(a.signal_return,10) BETWEEN -.05 AND -.03 AND a.d_volume>0
        ORDER BY a.date,a.htsc_code""").df()
    forward.to_parquet(output/"forward_returns.parquet",index=False,compression="zstd")
    stats=[]
    for mode,label in MODES.items():
        r=forward[f"return_{mode}"].replace([np.inf,-np.inf],np.nan).dropna()
        daily=forward.groupby("date")[f"return_{mode}"].mean().dropna()
        stats.append(dict(exit_mode=mode,label=label,signals=len(forward),valid=len(r),missing=len(forward)-len(r),
                          mean_return=float(r.mean()),median_return=float(r.median()),win_rate=float((r>0).mean()),
                          daily_equal_weight_mean=float(daily.mean())))
    pd.DataFrame(stats).to_csv(output/"forward_summary.csv",index=False,encoding="utf-8-sig")
    con.close()
    return stats


def run_research(output,manifest):
    cache=output/"cache"
    calendar=[pd.Timestamp(d) for d in load_panel(cache/"calendar.parquet").date if d<=pd.Timestamp(manifest["minute_data_end"])]
    index_by_day={d:i for i,d in enumerate(calendar)}
    accounts={mode:Account(mode,label,mode,False,0.) for mode,label in MODES.items()}
    settings=[dict(name=mode,band="down5_3",lower=-.05,upper=-.03,upper_inclusive=True,exit_mode=mode,
                   costs=False,slippage=0.,sleeves=1,initial_capital_per_sleeve=1.,
                   entry_price="same_day_close",close_reinvestment_theoretical=mode=="next_close") for mode in MODES]
    write_json(output/"run_config.json",dict(start=manifest["start"],requested_end=manifest["end"],
        last_signal_date=str(calendar[-2].date()),last_valuation_date=str(calendar[-1].date()),
        source_signature=manifest["signature"],snapshot_version=CACHE_VERSION,
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        initial_nav=1.,signal_time="same-day final close",entry_time="same-day final close (idealized)",
        interval_rule="both_endpoints_inclusive",round_decimals=10,
        next_close_capital="same_close_sell_then_buy_netting_theoretical",scenarios=settings))
    signal_parts={"down5_3":[]}
    counts=[]
    current_month=None
    for filename in manifest["panels"]:
        frame=load_panel(cache/filename)
        frame=frame[frame.date<=calendar[-1]]
        log(f"模拟 {filename}：收盘−5%～−3%，三种次日退出")
        for date,group in frame.groupby("date",sort=True):
            date=pd.Timestamp(date)
            if date not in index_by_day:
                continue
            month=(date.year,date.month)
            if current_month is not None and month!=current_month:
                flush_month(output,accounts,signal_parts,*current_month)
            current_month=month
            rows={r["htsc_code"]:r for r in group.to_dict("records")}
            selected=group.loc[signal_mask(group)]
            signals=[rows[code] for code in selected.htsc_code]
            if date<calendar[-1]:
                signal_parts["down5_3"].append(selected[["date","htsc_code","signal_return","d_close","d_volume","e_close","e_volume","prev_ref","adj"]])
                counts.append(dict(date=date,count=len(selected)))
            for account in accounts.values():
                account.process(rows,signals,date,index_by_day[date],date<calendar[-1])
    flush_month(output,accounts,signal_parts,*current_month)
    pd.DataFrame(counts).to_parquet(output/"signal_counts.parquet",index=False)
    summaries,years=[],[]
    for mode,account in accounts.items():
        d=output/mode/"sleeve_0"
        d.mkdir(parents=True,exist_ok=True)
        pd.DataFrame(account.daily).to_parquet(d/"daily_nav.parquet",index=False)
        stats,yearly=summarize_account(output,account,"down5_3")
        stats.update(exit_mode=mode,lower=-.05,upper=-.03)
        summaries.append(stats)
        years.extend(yearly)
        log(f"{account.label}：年化 {stats['annual_return']:.2%}；最大回撤 {stats['max_drawdown']:.2%}；单笔平均 {stats['mean_trade_return']:.4%}")
    summary,yearly=pd.DataFrame(summaries),pd.DataFrame(years)
    summary.to_csv(output/"summary.csv",index=False,encoding="utf-8-sig")
    yearly.to_csv(output/"yearly.csv",index=False,encoding="utf-8-sig")
    forwards=calculate_forward_returns(output,manifest,calendar)
    details=dict(first_signal_date=str(calendar[0].date()),last_signal_date=str(calendar[-2].date()),
        last_valuation_date=str(calendar[-1].date()),sessions=len(calendar),scenario_count=3,
        bands={"down5_3":dict(lower=-.05,upper=-.03,signals=sum(x["count"] for x in counts),
                             mean_candidates=float(np.mean([x["count"] for x in counts])))},
        forward_statistics=forwards,results=summaries)
    write_json(output/"results.json",details)
    render_report(output,summary,yearly,details,manifest)
    log(f"完成：{output}")


def render_report(output,summary,yearly,details,manifest):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    plt.rcParams["font.sans-serif"]=["Microsoft YaHei","SimHei","DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"]=False
    colors={"next_open":"#24936e","next_10":"#276bb0","next_close":"#d78225"}
    lookup=summary.set_index("scenario")
    fig,axes=plt.subplots(3,1,figsize=(13,11),sharex=True,gridspec_kw={"height_ratios":[1.35,1,.8]})
    interactive=make_subplots(rows=3,cols=1,shared_xaxes=True,vertical_spacing=.08,
                             subplot_titles=("净值（起点1，对数坐标）","累计年化收益率","收盘净值回撤"))
    curves=[]
    for mode,color in colors.items():
        d=pd.read_parquet(output/mode/"daily_nav.parquet")
        elapsed=(pd.to_datetime(d.date)-pd.Timestamp(d.date.iloc[0])).dt.days.add(1)/365.25
        annual=np.expm1(np.log(d.nav)/elapsed).where(elapsed>=1.)
        dd=d.nav/np.maximum.accumulate(np.r_[1.,d.nav.to_numpy()])[1:]-1
        assert np.isclose(annual.iloc[-1],lookup.loc[mode,"annual_return"],rtol=1e-12,atol=1e-12)
        label=f"{MODES[mode]} | 年化 {lookup.loc[mode,'annual_return']:.2%}"
        for i,values in enumerate([d.nav,annual,dd]):
            axes[i].plot(d.date,values,color=color,linewidth=1.4,label=label if i==0 else None)
            interactive.add_trace(go.Scatter(x=d.date,y=values,name=label,legendgroup=mode,showlegend=i==0,
                                             line=dict(color=color),hovertemplate="%{x|%Y-%m-%d}<br>%{y:.4f}<extra>"+MODES[mode]+"</extra>"),row=i+1,col=1)
        curves.append(pd.DataFrame(dict(date=d.date,scenario=mode,nav=d.nav,total_return=d.nav-1,expanding_cagr=annual,drawdown=dd)))
    axes[0].set_yscale("log")
    axes[0].set_ylabel("净值（起点1，对数坐标）")
    axes[0].set_title("收盘跌幅−5%～−3%，按收盘价买入 → 三种次日卖出\n零手续费 · 零税费 · 零滑点 · 同收盘信号成交为理想化假设",fontsize=13)
    axes[0].legend(loc="best",fontsize=10)
    axes[1].set_ylabel("累计年化收益率")
    axes[2].set_ylabel("收盘净值回撤")
    for ax in axes[1:]:
        ax.yaxis.set_major_formatter(PercentFormatter(xmax=1.))
        ax.axhline(0,color="#888",linewidth=.8)
    for ax in axes:
        ax.grid(alpha=.2)
    axes[2].set_xlabel(f"{details['first_signal_date']}—{details['last_valuation_date']}；含端点；买卖受阻则保留现金或延期；累计年化满一年后显示")
    fig.tight_layout()
    fig.savefig(output/"return_curves.png",dpi=165)
    plt.close(fig)
    pd.concat(curves,ignore_index=True).to_parquet(output/"return_curves.parquet",index=False)
    interactive.update_yaxes(type="log",row=1,col=1)
    interactive.update_yaxes(tickformat=".0%",row=2,col=1)
    interactive.update_yaxes(tickformat=".0%",row=3,col=1)
    interactive.update_layout(height=1050,template="plotly_white",hovermode="x unified",legend=dict(orientation="h",y=1.08))
    plot=interactive.to_html(full_html=False,include_plotlyjs=True,div_id="chart_close_drop")
    table=summary[["label","annual_return","total_return","max_drawdown","mean_trade_return","winning_trade_rate","completed_trades"]].copy()
    for col in ["annual_return","total_return","max_drawdown","mean_trade_return","winning_trade_rate"]:
        table[col]=table[col].map(lambda v:f"{v:.2%}")
    table.columns=["卖出时点","组合年化","累计收益","最大回撤","已完成单笔平均收益","单笔胜率","完成交易数"]
    yt=yearly.pivot(index="year",columns="scenario",values="return_net").reindex(columns=list(MODES))
    yt.columns=[MODES[m] for m in yt.columns]
    yt=yt.map(lambda v:f"{v:.2%}")
    forward=pd.DataFrame(details["forward_statistics"])[["label","signals","valid","missing","mean_return","median_return","win_rate","daily_equal_weight_mean"]]
    for col in ["mean_return","median_return","win_rate","daily_equal_weight_mean"]:
        forward[col]=forward[col].map(lambda v:f"{v:.3%}")
    forward.columns=["指定退出时点","信号总数","次日有报价","缺失","每条信号平均收益","中位数","胜率","日内等权后跨日平均"]
    notes=[
        "每天收盘涨跌幅在−5%至−3%之间，两个端点都包含；涨跌幅以除权调整昨收为参考。三个独立账户，各自初始净值1。",
        "使用最终收盘价筛选，并假定以同一收盘价买入，属于带理想化成交假设的条件回测；不能当作可直接实盘复现的下单规则。更严格的执行研究应提前到14:57等时点筛选后再参与收盘成交。",
        "每个账户用当时可用现金等权分配候选，失败份额留现金，已有未卖出股票不重复买。不融资，允许小数份额。",
        "次日指下一市场交易日：开盘以日K开盘价计算并核对9:30分钟开盘和成交量；10点以10:00分钟收盘；收盘买卖统一以日K收盘价，核对15:00分钟报价和成交量。日K与分钟开收盘报价允许0.011元匹配容差，避免浮点精度误差。",
        "开盘正好位于推定跌停价即保守视为卖不掉，不借用9:30整根分钟最高价来认定开盘时已能成交；若9:30分钟无成交、报价缺失或与日K开盘不符，也顺延到下一交易日开盘。",
        "10点或收盘遇到疑似封死跌停、无成交、缺报价，同样顺延到下一交易日相同时点。历史ST与盘口不全，封板判断只是分钟代理。",
        "次日收盘账户按收盘价先卖旧仓、再买今日候选，并假设卖出款可用于同次收盘净额换仓。这是额外的理想化资金撮合约定，不是已验证的真实集合竞价成交过程。与上一轮上午买入、次日收盘卖出的半资金轮动口径不同。",
        "手续费、税费和滑点全为0；未模拟整手、容量、市场冲击或真实分红到账税费。复权事件在原始事件日的下一自然日生效。",
        "期末前一交易日停止新买，最后交易日用于退出；受阻未平仓保留，按最后可得价格估值，不强行假定成交。",
        "样本5231只，其中5218只在2026年9月仍有行情，存在历史退市股票缺失及幸存者偏差。结果只代表当前历史样本。",
        "年化按自然日跨度计算；最大回撤取开盘、10点、收盘换仓前后估值点，非逐分钟最大回撤。图中第三栏为收盘净值回撤。",
        "已完成交易的平均收益含受阻延期，不等于严格次日收益；另提供每条原始信号严格下一交易日的价格收益统计，缺报价不填0，不把缺失日跳到后续可用日，也不当作可成交组合年化。",
    ]
    encoded=base64.b64encode((output/"return_curves.png").read_bytes()).decode("ascii")
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>收盘−5%～−3%买入：三种次日退出</title>
    <style>body{{max-width:1300px;margin:30px auto;padding:0 22px;font:15px/1.75 "Microsoft YaHei",sans-serif;color:#203047}}img{{width:100%}}table{{border-collapse:collapse;width:100%}}td,th{{padding:8px;border-bottom:1px solid #ddd;text-align:right}}li{{margin:8px 0}}.scroll{{overflow:auto}}</style></head><body>
    <h1>收盘跌幅−5%～−3%，收盘买入：三种次日退出</h1><p>{details['first_signal_date']}至{details['last_valuation_date']}，{details['sessions']}个交易日；最后买入日{details['last_signal_date']}。零成本，收盘信号与成交为理想化测算。</p>
    {table.to_html(index=False,border=0)}<img src="data:image/png;base64,{encoded}" alt="三种次日退出的净值、年化及回撤">
    <h2>交互曲线</h2>{plot}<h2>逐年组合收益</h2>{yt.to_html(border=0)}
    <h2>严格下一交易日的价格收益统计</h2><p>以下不含受阻延期，是原始信号对应价格变化，不能当作可成交组合收益。</p><div class="scroll">{forward.to_html(index=False,border=0)}</div>
    <h2>口径与边界</h2><ol>{''.join('<li>'+n+'</li>' for n in notes)}</ol></body></html>'''
    (output/"report.html").write_text(html,encoding="utf-8")
    (output/"report.md").write_text("# 收盘跌幅−5%～−3%，三种次日退出\n\n"+table.to_markdown(index=False)+"\n\n"+yt.to_markdown()+"\n\n"+forward.to_markdown(index=False)+"\n\n"+"\n".join('- '+n for n in notes),encoding="utf-8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",default="2019-01-01")
    parser.add_argument("--end",default="2026-09-29")
    parser.add_argument("--output-dir",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--extract-only",action="store_true")
    parser.add_argument("--render-only",action="store_true")
    args=parser.parse_args()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    if args.render_only:
        out=args.output_dir
        render_report(out,pd.read_csv(out/"summary.csv"),pd.read_csv(out/"yearly.csv"),
                      json.loads((out/"results.json").read_text(encoding="utf-8")),
                      json.loads((out/"cache/manifest.json").read_text(encoding="utf-8")))
        return
    if (args.output_dir/"run_config.json").exists():
        raise RuntimeError("输出目录已有账户运行，请使用新目录，避免覆盖历史或未完成研究。")
    save_prior_hashes(args.output_dir)
    manifest=prepare_cache(args.output_dir,args.start,args.end)
    if not args.extract_only:
        run_research(args.output_dir,manifest)


if __name__=="__main__":
    main()


