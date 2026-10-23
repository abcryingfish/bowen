#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立研究：收盘涨跌幅−10%～+10%分1个百分点，收盘价买入，次日开盘/10点/收盘退出。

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
DEFAULT_OUTPUT = ROOT / "outputs/tenam_close_buy_bins_research_20260929"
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


def signal_mask(frame, lower=-.05, upper=-.03, upper_inclusive=False):
    values=frame.signal_return.round(10)
    mask=(values>=lower) & ((values<=upper) if upper_inclusive else (values<upper))
    return mask & (frame.d_volume>0)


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
            elif prefix == "e" and (not is_finite_positive(row.get("d_close")) or abs(row["e_close"]-row["d_close"])>.011):
                reason = "closing_quote_mismatch"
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


BANDS={}
for _i in range(20):
    _lower=(_i-10)/100
    _upper=(_i-9)/100
    _key=(f"down{abs(round(_lower*100)):02d}_{abs(round(_upper*100)):02d}" if _upper<=0
          else f"up{round(max(_lower,0)*100):02d}_{round(_upper*100):02d}")
    _label=f"收盘{_lower:+.0%}～{_upper:+.0%}"
    BANDS[_key]=(_lower,_upper,_label,_i==19)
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
    """复制已核验的收盘价格快照；只读验证生产源与快照指纹。"""
    import shutil
    source=ROOT/"outputs/close_drop_3_5_research_20260929/cache"
    old=json.loads((source/"manifest.json").read_text(encoding="utf-8"))
    inputs=(source_files(DATA/"stock_basic_data_mins",start,end,daily=True)
            +source_files(DATA/"stock_basic_data_daily","2018-01-01",end)
            +source_files(DATA/"stock_adj_daily_raw","2010-01-01",end))
    signature=file_signature(inputs)
    if (old["version"],old["signature"],old["start"],old["end"])!=(CACHE_VERSION,signature,start,end):
        raise RuntimeError("收盘价格快照与请求日期或生产数据不一致，拒绝使用过期缓存。")
    cache=output/"cache";cache.mkdir(parents=True,exist_ok=True)
    for name in old["panels"]+["calendar.parquet","events.parquet"]:
        digest=hashlib.sha256((source/name).read_bytes()).hexdigest()
        assert digest==old["snapshot_sha256"][name], name
        if not (cache/name).exists() or hashlib.sha256((cache/name).read_bytes()).hexdigest()!=digest:
            shutil.copy2(source/name,cache/name)
        assert hashlib.sha256((cache/name).read_bytes()).hexdigest()==digest
    manifest=dict(old,price_snapshot_source=str(source),source_snapshot_sha256=old["snapshot_sha256"])
    con=duckdb.connect();con.execute("SET threads=2")
    audits=[]
    for name in old["panels"]:
        audit=con.execute("""SELECT count(*) n,
            count(*) FILTER(WHERE o_volume>0 AND abs(o_open-d_open)>.011) opening_price_mismatch,
            count(*) FILTER(WHERE e_close>0 AND abs(e_close-d_close)>.011) closing_price_mismatch,
            count(*) FILTER(WHERE round(signal_return,10) BETWEEN -.10 AND .10 AND d_volume>0) signals,
            count(*) FILTER(WHERE abs(signal_return-(d_close/prev_ref-1))>1e-12) signal_reference_mismatch,
            count(*) FILTER(WHERE adj IS NULL OR NOT isfinite(adj) OR adj<=0) bad_adjustment
            FROM read_parquet(?)""",[str(cache/name)]).df().iloc[0].to_dict()
        audit={k:int(v) for k,v in audit.items()};audit['year']=int(name.split('_')[1].split('.')[0])
        assert audit['signal_reference_mismatch']==0 and audit['bad_adjustment']==0
        audits.append(audit)
    con.close();manifest['audits']=audits
    write_json(cache/"manifest.json",manifest)
    pd.DataFrame(audits).to_csv(output/"data_audit.csv",index=False,encoding="utf-8-sig")
    log("已核验并复制收盘、次日开盘/10点价格缓存，无需重扫全量分钟数据")
    return manifest


def save_prior_hashes(output):
    hashes={}
    for base in (ROOT/"outputs").glob("*research_20260929"):
        if base.resolve()==output.resolve(): continue
        for name in ["summary.csv","yearly.csv","results.json","report.html","run_config.json","validation.json"]:
            path=base/name
            if path.exists(): hashes[path.relative_to(ROOT).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    for path in (ROOT/"backtrader/research").glob("*research.py"):
        if "tenam_close_buy_bins" in path.name: continue
        hashes[path.relative_to(ROOT).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    write_json(output/"prior_result_hashes.json",hashes)


def calculate_forward_returns(output,manifest,calendar):
    """每条收盘信号严格连接下一市场交易日，并保留所属百分比区间。"""
    con=duckdb.connect()
    con.execute("SET threads=2")
    dates=pd.DataFrame(dict(date=calendar[:-1],next_date=calendar[1:]))
    bands=pd.DataFrame([dict(band=k,lower=v[0],upper=v[1],upper_inclusive=v[3]) for k,v in BANDS.items()])
    con.register("dates",dates); con.register("bands",bands)
    paths=[str(output/"cache"/p) for p in manifest["panels"]]
    con.read_parquet(paths).create_view("p")
    forward=con.execute("""SELECT a.htsc_code,a.date,d.next_date,b.band,a.signal_return,a.d_close entry_close,
        a.adj entry_adj,p2.adj exit_adj,p2.d_open next_open,p2.s_close next_10,p2.d_close next_close,
        p2.d_open*p2.adj/(a.d_close*a.adj)-1 return_next_open,
        p2.s_close*p2.adj/(a.d_close*a.adj)-1 return_next_10,
        p2.d_close*p2.adj/(a.d_close*a.adj)-1 return_next_close
        FROM p a JOIN dates d ON a.date=d.date
        JOIN bands b ON round(a.signal_return,10)>=b.lower
          AND (round(a.signal_return,10)<b.upper OR (b.upper_inclusive AND round(a.signal_return,10)<=b.upper))
        LEFT JOIN p p2 ON p2.htsc_code=a.htsc_code AND p2.date=d.next_date
        WHERE a.d_volume>0
        ORDER BY a.date,a.htsc_code""").df()
    forward.to_parquet(output/"forward_returns.parquet",index=False,compression="zstd")
    stats=[]
    for band,group in forward.groupby("band",sort=False):
        for mode,label in MODES.items():
            r=group[f"return_{mode}"].replace([np.inf,-np.inf],np.nan).dropna()
            daily=group.groupby("date")[f"return_{mode}"].mean().dropna()
            stats.append(dict(band=band,exit_mode=mode,label=label,signals=len(group),valid=len(r),missing=len(group)-len(r),
                              mean_return=float(r.mean()) if len(r) else np.nan,median_return=float(r.median()) if len(r) else np.nan,
                              win_rate=float((r>0).mean()) if len(r) else np.nan,
                              daily_equal_weight_mean=float(daily.mean()) if len(daily) else np.nan))
    pd.DataFrame(stats).to_csv(output/"forward_summary.csv",index=False,encoding="utf-8-sig")
    con.close()
    return stats

def run_research(output,manifest):
    cache=output/"cache"
    calendar=[pd.Timestamp(d) for d in load_panel(cache/"calendar.parquet").date if d<=pd.Timestamp(manifest["minute_data_end"])]
    index_by_day={d:i for i,d in enumerate(calendar)}
    accounts={}
    settings=[]
    for band,(lower,upper,label,upper_inclusive) in BANDS.items():
        for mode,mode_label in MODES.items():
            name=f"{band}__{mode}"
            accounts[name]=Account(name,f"{label}｜{mode_label}",mode,False,0.)
            settings.append(dict(name=name,band=band,band_label=label,lower=lower,upper=upper,
                                 upper_inclusive=upper_inclusive,exit_mode=mode,costs=False,slippage=0.,sleeves=1,
                                 initial_capital_per_sleeve=1.,entry_price="same_day_close",
                                 close_reinvestment_theoretical=mode=="next_close"))
    write_json(output/"run_config.json",dict(start=manifest["start"],requested_end=manifest["end"],
        last_signal_date=str(calendar[-2].date()),last_valuation_date=str(calendar[-1].date()),
        source_signature=manifest["signature"],snapshot_version=CACHE_VERSION,script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        initial_nav=1.,signal_time="same-day final close",entry_time="same-day final close (idealized)",
        interval_rule="left_closed_right_open_except_last_right_closed",bands={k:dict(lower=v[0],upper=v[1],label=v[2],upper_inclusive=v[3]) for k,v in BANDS.items()},
        next_close_capital="same_close_sell_then_buy_netting_theoretical",scenarios=settings))
    signal_parts={band:[] for band in BANDS}
    counts=[]; current_month=None
    for filename in manifest["panels"]:
        frame=load_panel(cache/filename); frame=frame[frame.date<=calendar[-1]]
        log(f"模拟 {filename}：20个收盘涨跌幅区间，三种次日退出")
        for date,group in frame.groupby("date",sort=True):
            date=pd.Timestamp(date)
            if date not in index_by_day: continue
            month=(date.year,date.month)
            if current_month is not None and month!=current_month:
                flush_month(output,accounts,signal_parts,*current_month)
            current_month=month
            rows={r["htsc_code"]:r for r in group.to_dict("records")}
            selected_by_band={}
            assigned=np.zeros(len(group),dtype=np.int8)
            for band,(lower,upper,label,upper_inclusive) in BANDS.items():
                mask=signal_mask(group,lower,upper,upper_inclusive)
                assigned+=mask.to_numpy(dtype=np.int8)
                selected=group.loc[mask]
                selected_by_band[band]=[rows[code] for code in selected.htsc_code]
                if date<calendar[-1]:
                    if len(selected):
                        signal_parts[band].append(selected[["date","htsc_code","signal_return","d_close","d_volume","e_close","e_volume","prev_ref","adj"]].assign(band=band))
                    counts.append(dict(date=date,band=band,count=len(selected)))
            eligible=group.signal_return.round(10).between(-.10,.10)&(group.d_volume>0)
            assert np.array_equal(assigned,eligible.to_numpy(dtype=np.int8)), f"分组重复或遗漏：{date}"
            for band in BANDS:
                signals=selected_by_band[band]
                for mode in MODES:
                    accounts[f"{band}__{mode}"].process(rows,signals,date,index_by_day[date],date<calendar[-1])
    if current_month is not None: flush_month(output,accounts,signal_parts,*current_month)
    pd.DataFrame(counts).to_parquet(output/"signal_counts.parquet",index=False)
    summaries=[]; years=[]
    for name,account in accounts.items():
        d=output/name/"sleeve_0"; d.mkdir(parents=True,exist_ok=True)
        pd.DataFrame(account.daily).to_parquet(d/"daily_nav.parquet",index=False)
        band=name.split("__",1)[0]; lower,upper,label,upper_inclusive=BANDS[band]
        stats,yearly=summarize_account(output,account,label)
        stats.update(exit_mode=account.exit_mode,band=band,lower=lower,upper=upper,upper_inclusive=upper_inclusive)
        summaries.append(stats); years.extend(yearly)
        log(f"{account.label}：年化 {stats['annual_return']:.2%}；最大回撤 {stats['max_drawdown']:.2%}；单笔平均 {stats['mean_trade_return']:.4%}")
    summary,yearly=pd.DataFrame(summaries),pd.DataFrame(years)
    summary.to_csv(output/"summary.csv",index=False,encoding="utf-8-sig"); yearly.to_csv(output/"yearly.csv",index=False,encoding="utf-8-sig")
    forwards=calculate_forward_returns(output,manifest,calendar)
    details=dict(first_signal_date=str(calendar[0].date()),last_signal_date=str(calendar[-2].date()),last_valuation_date=str(calendar[-1].date()),
        sessions=len(calendar),scenario_count=len(accounts),bands={k:dict(lower=v[0],upper=v[1],label=v[2],signals=int(sum(x["count"] for x in counts if x["band"]==k)),
        mean_candidates=float(np.mean([x["count"] for x in counts if x["band"]==k])) if any(x["band"]==k for x in counts) else 0.) for k,v in BANDS.items()},
        forward_statistics=forwards,results=summaries)
    write_json(output/"results.json",details); render_report(output,summary,yearly,details,manifest)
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
    bands=list(BANDS)
    labels=[BANDS[b][2].replace('+0%','0%') for b in bands]
    mode_names=list(MODES)
    palette=["#1f77b4","#ff7f0e","#2ca02c","#d62728","#9467bd","#8c564b","#e377c2","#6f6f6f","#9c9c00","#00a3a3"]
    lookup=summary.set_index("scenario")
    curves=[]
    curve_lookup={}
    for name in summary.scenario:
        d=pd.read_parquet(output/name/"daily_nav.parquet")
        years=(pd.to_datetime(d.date)-pd.Timestamp(d.date.iloc[0])).dt.days.add(1)/365.25
        cagr=np.expm1(np.log(d.nav)/years).where(years>=1.)
        assert np.isclose(cagr.iloc[-1],lookup.loc[name,"annual_return"],rtol=1e-12,atol=1e-12)
        f=pd.DataFrame(dict(date=d.date,scenario=name,nav=d.nav,total_return=d.nav-1,expanding_cagr=cagr,drawdown=d.nav/np.maximum.accumulate(np.r_[1.,d.nav.to_numpy()])[1:]-1))
        curve_lookup[name]=f
        curves.append(f)
    pd.concat(curves,ignore_index=True).to_parquet(output/"return_curves.parquet",index=False)
    comparison=pd.DataFrame({"band":bands,"区间":labels,"日均候选数":[details['bands'][b]['mean_candidates'] for b in bands]})
    for mode in mode_names:
        comparison[f"{mode}_annual_return"]=[lookup.loc[f"{b}__{mode}","annual_return"] for b in bands]
        comparison[f"{mode}_max_drawdown"]=[lookup.loc[f"{b}__{mode}","max_drawdown"] for b in bands]
        comparison[f"{mode}_mean_trade_return"]=[lookup.loc[f"{b}__{mode}","mean_trade_return"] for b in bands]
    comparison.to_csv(output/"comparison.csv",index=False,encoding="utf-8-sig")
    annual=comparison[[f"{mode}_annual_return" for mode in mode_names]].to_numpy()
    fig,ax=plt.subplots(figsize=(9,11))
    ax.imshow(np.clip(annual,-1,1),cmap="RdYlGn",vmin=-1,vmax=1,aspect="auto")
    ax.set_yticks(range(20),labels,fontsize=10)
    ax.set_xticks(range(3),["次日开盘","次日10点","次日收盘"],fontsize=12)
    for i in range(20):
        for j in range(3):
            ax.text(j,i,f"{annual[i,j]:.2%}",ha="center",va="center",fontsize=11,
                    color="white" if abs(annual[i,j])>.65 else "#152535")
    ax.set_title("按收盘涨跌幅分组、收盘买入：不同次日卖点的年化收益\n2019-01-02—"+details['last_valuation_date'],fontsize=13,pad=15)
    ax.set_xlabel("零手续费、零税费、零滑点；颜色限于±100%，文字为完整数值",fontsize=9,labelpad=12)
    fig.tight_layout();fig.savefig(output/"annual_return_heatmap.png",dpi=165);plt.close(fig)
    interactive=[]
    for mode in mode_names:
        fig,axes=plt.subplots(2,2,figsize=(16,10),sharex="col",gridspec_kw={"height_ratios":[1.4,1]})
        fig.suptitle(f"按收盘涨跌幅分组、收盘价买入 → {MODES[mode]}\n零手续费 · 零税费 · 零滑点",fontsize=15)
        pf=make_subplots(rows=2,cols=1,shared_xaxes=True,vertical_spacing=.08,
                         subplot_titles=("净值（起点1，对数坐标）","自2019年起累计年化收益率"))
        for i,b in enumerate(bands):
            name=f"{b}__{mode}"
            f=curve_lookup[name];color=palette[i%10];col=0 if i<10 else 1
            label=f"{labels[i]} | 年化 {lookup.loc[name,'annual_return']:.2%}"
            axes[0,col].plot(f.date,f.nav,color=color,label=label,linewidth=1.25)
            axes[1,col].plot(f.date,f.expanding_cagr,color=color,linewidth=1.1)
            for row,y in [(1,f.nav),(2,f.expanding_cagr)]:
                pf.add_trace(go.Scatter(x=f.date,y=y,name=label,legendgroup=b,showlegend=row==1,
                    line=dict(color=color,dash="solid" if i<10 else "dash"),
                    hovertemplate="%{x|%Y-%m-%d}<br>%{y:.4f}<extra>"+labels[i]+"</extra>" if row==1 else "%{x|%Y-%m-%d}<br>%{y:.2%}<extra>"+labels[i]+"</extra>"),row=row,col=1)
        for col,title in enumerate(["下跌区间 −10%～0%","平盘及上涨区间 0%～+10%"]):
            axes[0,col].set_title(title,fontsize=13)
            axes[0,col].set_yscale("log")
            axes[0,col].set_ylabel("净值（起点1，对数坐标）")
            axes[0,col].legend(fontsize=8,ncol=2,loc="best",framealpha=.88)
            axes[1,col].set_ylabel("累计年化收益率")
            axes[1,col].yaxis.set_major_formatter(PercentFormatter(xmax=1.))
            axes[1,col].axhline(0,color="#777",linewidth=.8)
            axes[1,col].set_xlabel("累计年化满一年后显示；空仓日也计入账户收益")
        for ax in axes.flat:
            ax.grid(alpha=.2)
        fig.text(.5,.008,f"{details['first_signal_date']}—{details['last_valuation_date']}；含买卖受阻处理；收盘筛选并同价成交为理想化假设",ha="center",fontsize=10)
        fig.tight_layout(rect=(0,.025,1,.935))
        fig.savefig(output/f"curves_{mode}.png",dpi=160);plt.close(fig)
        pf.update_yaxes(type="log",row=1,col=1)
        pf.update_yaxes(tickformat=".0%",row=2,col=1)
        pf.update_layout(height=850,title=MODES[mode]+"：双击图例可单独查看一个区间",template="plotly_white",hovermode="x unified",legend=dict(font=dict(size=11)))
        interactive.append(pf.to_html(full_html=False,include_plotlyjs=True if mode==mode_names[0] else False,div_id=f"chart_{mode}"))
    fig,axes=plt.subplots(5,4,figsize=(16,16),sharex=True)
    styles=[("next_open","#24936e","次日开盘"),("next_10","#276bb0","次日10点"),("next_close","#d78225","次日收盘")]
    for i,b in enumerate(bands):
        ax=axes.flat[i]
        for mode,color,label in styles:
            f=curve_lookup[f"{b}__{mode}"]
            ax.plot(f.date,f.nav,color=color,label=label,linewidth=1.1)
        ax.set_title(labels[i],fontsize=12);ax.set_yscale("log");ax.grid(alpha=.18);ax.tick_params(labelsize=8)
    handles,_=axes.flat[0].get_legend_handles_labels()
    fig.legend(handles,[s[2] for s in styles],loc="upper center",ncol=3,bbox_to_anchor=(.5,.965),fontsize=11)
    fig.suptitle("每个收盘买入区间：次日开盘、10点、收盘卖出的净值对照",fontsize=16,y=.99)
    fig.tight_layout(rect=(0,0,1,.945));fig.savefig(output/"curves_by_bin.png",dpi=140);plt.close(fig)
    table=pd.DataFrame({"收盘涨跌幅区间":labels,"次日开盘年化":annual[:,0],"次日10点年化":annual[:,1],"次日收盘年化":annual[:,2]})
    for col in table.columns[1:]:
        table[col]=table[col].map(lambda v:f"{v:.2%}")
    yt=yearly.pivot(index="scenario",columns="year",values="return_net").reindex(summary.scenario)
    yt.index=summary.label.to_list()
    yt.to_csv(output/"yearly_comparison.csv",encoding="utf-8-sig")
    yearly_html=yt.map(lambda v:f"{v:.2%}").to_html(border=0)
    metrics=summary[["label","annual_return","total_return","max_drawdown","mean_trade_return","completed_trades"]].copy()
    for col in ["annual_return","total_return","max_drawdown","mean_trade_return"]:
        metrics[col]=metrics[col].map(lambda v:f"{v:.3%}")
    metrics.columns=["情景","年化收益","累计收益","最大回撤","已完成单笔平均收益","完成交易数"]
    notes=[
        "当日最终收盘价相对除权调整昨收计算涨跌幅，并以同一收盘价买入。属于理想化条件回测；实际执行需要在收盘前确定筛选结果。",
        "从−10%到+10%，每1个百分点一组，左闭右开，最后一组包含+10%；0%归入0%～+1%。",
        "60个独立账户：20区间×3种卖点。每日可用现金等权分配候选，失败买单留现金，已有未卖出股票不重复买；不融资，允许小数份额。",
        "次日指下一市场交易日。开盘用日K开盘并核对9:30分钟开盘与成交量；10点用10:00分钟收盘；收盘买卖用日K收盘并核对15:00分钟收盘与成交量，日线分钟价容差0.011元。",
        "缺行情、零成交或疑似封死跌停时，延期至下一交易日同一卖点。买入遇疑似封死涨停则拒单。历史ST及盘口不全，涨跌停判断是保守代理，并非真实委托队列回放。",
        "次日收盘账户先卖旧仓、再按同一收盘价买入当日候选，卖出资金用于理论净额换仓；这也是理想化撮合假设。",
        "手续费、税费和滑点均为0；未模拟整手、容量、市场冲击及真实分红到账税费。复权事件在原始事件日的下一自然日生效。",
        "期末前一交易日停止新买；最后交易日退出，受阻未平仓保留并按最后可得价估值。年化按自然日跨度计算；累计年化曲线满一年后展示。",
        "最大回撤取开盘、10点、收盘换仓前后估值点；不是逐分钟最大回撤。全部账户共用相同日历和数据终点。",
        "历史样本5231只，存在退市股票缺失及幸存者偏差。区间排名是样本内探索，已完成单笔均值含受阻延期，不可直接按252次复利作为组合年化。",
        "严格下一交易日价格收益另存forward_returns.parquet及forward_summary.csv；缺失报价不填0、不跳至该股票下一有报价日。这项价格统计不等于可成交组合收益。",
    ]
    images=[]
    for filename in ["annual_return_heatmap.png","curves_by_bin.png"]:
        encoded=base64.b64encode((output/filename).read_bytes()).decode("ascii")
        images.append(f'<img src="data:image/png;base64,{encoded}" alt="{filename}">')
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>收盘分组买入：次日开盘、10点与收盘卖出</title>
    <style>body{{max-width:1450px;margin:28px auto;padding:0 24px;font:15px/1.75 "Microsoft YaHei",sans-serif;color:#203047}}img{{max-width:100%;height:auto}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:7px;border-bottom:1px solid #ddd;text-align:right}}li{{margin:8px 0}}.scroll{{overflow:auto}}details{{margin:20px 0}}</style></head><body>
    <h1>按收盘涨跌幅分组买入：次日开盘、10点与收盘卖出</h1>
    <p>{details['first_signal_date']}至{details['last_valuation_date']}；{details['sessions']}个交易日；最后买入日{details['last_signal_date']}。零手续费、零税费、零滑点。</p>
    <p><strong>收盘筛选并假定同价买入；次日收盘账户允许同价卖出后再买入。均为理想化成交条件。</strong></p><h2>年化收益对比</h2>{table.to_html(index=False,border=0)}{images[0]}
    <h2>交互式收益曲线</h2><p>点击图例隐藏、双击单看；可离线缩放。上图净值，下图自2019年起累计年化。</p>{''.join(interactive)}
    <h2>各区间三种卖法比较</h2>{images[1]}
    <details><summary>展开60个情景的完整指标</summary><div class="scroll">{metrics.to_html(index=False,border=0)}</div></details>
    <details><summary>逐年收益</summary><div class="scroll">{yearly_html}</div></details><h2>口径与边界</h2><ol>{''.join('<li>'+n+'</li>' for n in notes)}</ol>
    <p>同目录保存comparison.csv、summary.csv、yearly.csv、return_curves.parquet及分月信号、成交、受阻明细和逐日账户。</p></body></html>'''
    (output/"report.html").write_text(html,encoding="utf-8")
    (output/"report.md").write_text("# 收盘分组买入：次日开盘、10点与收盘卖出\n\n"+table.to_markdown(index=False)+"\n\n"+metrics.to_markdown(index=False)+"\n\n"+"\n".join('- '+n for n in notes),encoding="utf-8")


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


