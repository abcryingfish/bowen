#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立研究：10点涨跌幅每1个百分点分组，补测次日开盘和9:40卖出。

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
DEFAULT_OUTPUT = ROOT / "outputs/tenam_bins_open_0940_research_20260929"
CACHE_VERSION = 6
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


def signal_mask(frame, lower=-.10, upper=-.09):
    # 舍入仅消除浮点价格相除的机器误差，不按显示的两位百分比归组。
    values = frame.signal_return.round(10)
    upper_ok = values <= upper if upper == .10 else values < upper
    return (values >= lower) & upper_ok & (frame.s_volume > 0)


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
    sleeve: int = 0

    def value(self):
        return self.cash + sum(p["units"] * p["mark"] for p in self.positions.values())

    def mark(self, rows, date, morning=None, price_key=None):
        for code, pos in self.positions.items():
            row = rows.get(code)
            if row is None:
                continue
            price = row.get(price_key or ("s_close" if morning else "d_close"))
            adj = row.get("adj")
            if is_finite_positive(price) and is_finite_positive(adj):
                pos["mark"] = price * adj
                pos["mark_date"] = date

    def sell(self, rows, date, day_index, prefix):
        commission, transfer, stamp = fees_for_date(date, self.costs)
        for code, pos in list(self.positions.items()):
            # 次日10点：严格禁止买入当日卖出。
            if self.exit_mode != "same_close" and day_index <= pos["entry_index"]:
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
                delayed=day_index-pos["entry_index"] > (0 if self.exit_mode=="same_close" else 1)))
            del self.positions[code]

    def buy(self, signals, rows, date, day_index):
        candidates = [row for row in signals if row["htsc_code"] not in self.positions
                      and not (self.skip_five_pct_up_locks and suspected_five_pct_up_lock(row))]
        pre_buy_nav=self.value()
        if not candidates or self.cash <= max(1e-300, pre_buy_nav*1e-14):
            return 0
        # 预算在看到下一分钟的成交结果之前确定。失败订单的份额留在现金。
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
        if self.cash < -max(1e-300,pre_buy_nav*1e-12) or not math.isfinite(self.value()):
            raise AssertionError(f"{self.name} 账户未闭合：{date}, cash={self.cash}")
        self.cash = max(0.,self.cash)
        return bought

    def record_point(self, date, clock):
        self.points.append(dict(time=pd.Timestamp(date)+pd.Timedelta(clock),nav=self.value()))

    def process(self, rows, signals, date, day_index, allow_buy):
        self.mark(rows,date,price_key="d_open")
        self.record_point(date,"9h30min")
        if self.exit_mode=="next_open":
            self.sell(rows,date,day_index,"o")
        self.mark(rows,date,price_key="t_close")
        self.record_point(date,"9h40min")
        if self.exit_mode=="next_0940":
            self.sell(rows,date,day_index,"t")
        self.mark(rows,date,morning=True)
        self.record_point(date,"10h")
        if self.exit_mode=="next_10":
            self.sell(rows,date,day_index,"s")
        bought=self.buy(signals,rows,date,day_index) if allow_buy else 0
        self.record_point(date,"10h1min")
        self.mark(rows,date,morning=False)
        if self.exit_mode in ("same_close","next_close"):
            self.sell(rows,date,day_index,"e")
        self.record_point(date,"15h")
        nav=self.value()
        self.daily.append(dict(date=date,nav=nav,cash=self.cash,exposure=1-self.cash/nav,
            positions=len(self.positions),signal_count=len(signals),bought=bought,
            stale_positions=sum(p["mark_date"]<date for p in self.positions.values())))


def max_drawdown(values):
    a=np.asarray([1.,*list(values)],dtype=float)
    peaks=np.maximum.accumulate(a)
    return float((a/peaks-1).min())


def band_key(lower):
    return f"bin_{'m' if lower < 0 else 'p'}{abs(lower):02d}"


BANDS = {band_key(i): (i/100, (i+1)/100, f"{i:+d}%～{i+1:+d}%") for i in range(-10, 10)}
MODES = {"next_open": "次日开盘", "next_0940": "次日9:40"}
REFERENCE_OUTPUT = ROOT / "outputs/tenam_percent_bins_research_20260929"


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
    write_json(d/"open_positions.json",[dict(p,code=p.get("code",c)) for c,p in account.positions.items()])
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


def combine_sleeves(name, band, mode, sleeves):
    """相加真实资金账本；不平均每日收益，也不重置或跨子账户借用本金。"""
    combined = Account(name, f"{BANDS[band][2]} · {MODES.get(mode,mode)}", mode, False, 0.)
    combined.cash = sum(a.cash for a in sleeves)
    combined.total_fee = sum(a.total_fee for a in sleeves)
    combined.total_slippage = sum(a.total_slippage for a in sleeves)
    combined.positions = {
        f"{a.sleeve}:{code}": dict(p, code=code, sleeve=a.sleeve)
        for a in sleeves for code, p in a.positions.items()
    }
    daily = pd.DataFrame(sleeves[0].daily).copy()
    points = pd.DataFrame(sleeves[0].points).copy()
    for a in sleeves[1:]:
        other = pd.DataFrame(a.daily)
        pd.testing.assert_series_equal(daily.date, other.date)
        for col in ["nav", "cash", "positions", "bought", "stale_positions"]:
            daily[col] += other[col]
        op = pd.DataFrame(a.points)
        pd.testing.assert_series_equal(points.time, op.time)
        points["nav"] += op.nav
    daily["exposure"] = 1-daily.cash/daily.nav
    combined.daily = daily.to_dict("records")
    combined.points = points.to_dict("records")
    return combined


def prepare_cache(output,start,end):
    import shutil
    source=ROOT/"outputs/close_drop_3_5_research_20260929/cache"
    old=json.loads((source/"manifest.json").read_text(encoding="utf-8"))
    minute_files=source_files(DATA/"stock_basic_data_mins",start,end,daily=True)
    inputs=(minute_files+source_files(DATA/"stock_basic_data_daily","2018-01-01",end)
            +source_files(DATA/"stock_adj_daily_raw","2010-01-01",end))
    signature=file_signature(inputs)
    if (old["version"],old["signature"],old["start"],old["end"])!=(5,signature,start,end):
        raise RuntimeError("已验证价格快照与当前生产源不一致，须重新建立快照后再比较。")
    reference=json.loads((REFERENCE_OUTPUT/"run_config.json").read_text(encoding="utf-8"))
    assert reference["source_signature"]==signature
    cache=output/"cache"
    cache.mkdir(parents=True,exist_ok=True)
    if (cache/"manifest.json").exists():
        ready=json.loads((cache/"manifest.json").read_text(encoding="utf-8"))
        if ready.get("version")==CACHE_VERSION and ready.get("signature")==signature:
            for name,digest in ready["snapshot_sha256"].items():
                assert hashlib.sha256((cache/name).read_bytes()).hexdigest()==digest
            return ready
    for name in ["calendar.parquet","events.parquet"]:
        shutil.copy2(source/name,cache/name)
    con=duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='5GB'")
    audits=[]
    hashes={}
    for filename in old["panels"]:
        year=int(filename.split('_')[1].split('.')[0])
        digest=hashlib.sha256((source/filename).read_bytes()).hexdigest()
        assert digest==old["snapshot_sha256"][filename]
        hashes[filename]=digest
        paths=[str(p) for p in minute_files if f"year={year}" in p.parts]
        log(f"补取 {year} 年9:40分钟，复用已验证的开盘、10点及10:01价格")
        con.execute(f"""CREATE OR REPLACE TABLE minute0940 AS SELECT htsc_code,cast(time AS DATE) date,
            close t_close,high t_high,low t_low,volume t_volume
            FROM read_parquet(?,union_by_name=true)
            WHERE cast(time AS TIME)=TIME '09:40' AND {CODE_FILTER}""",[paths])
        duplicates=con.execute("SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM minute0940 GROUP BY ALL HAVING n>1)").fetchone()[0]
        assert duplicates==0
        con.execute(f"""COPY (SELECT p.* EXCLUDE(signal_return,signal_return_1000),
            p.signal_return close_signal_return,p.signal_return_1000 signal_return,
            t.t_close,t.t_high,t.t_low,t.t_volume
            FROM read_parquet(?) p LEFT JOIN minute0940 t USING(htsc_code,date)
            ORDER BY p.date,p.htsc_code) TO '{sql_path(cache/filename)}' (FORMAT PARQUET,COMPRESSION ZSTD)""",[str(source/filename)])
        audit=con.execute("""SELECT count(*) n_rows,count(*) FILTER(WHERE t_close>0) quotes_0940,
            count(*) FILTER(WHERE t_volume>0) liquid_0940,
            count(*) FILTER(WHERE o_volume>0 AND abs(o_open-d_open)>.011) opening_mismatch,
            max(abs(signal_return-(s_close/prev_ref-1))) signal_error
            FROM read_parquet(?)""",[str(cache/filename)]).df().iloc[0].to_dict()
        audit.update(year=year,minute_duplicates=duplicates)
        assert audit["signal_error"]<1e-12
        audits.append(audit)
        log(f"{year}：9:40价格覆盖 {audit['quotes_0940']/audit['n_rows']:.2%}；10点信号公式一致")
    con.close()
    manifest=dict(version=CACHE_VERSION,signature=signature,start=start,end=end,
        daily_data_end=old["daily_data_end"],minute_data_end=old["minute_data_end"],minute_files=len(minute_files),
        panels=old["panels"],audits=audits,source_snapshot=str(source),source_snapshot_sha256=hashes,
        snapshot_sha256={n:hashlib.sha256((cache/n).read_bytes()).hexdigest() for n in old["panels"]+["calendar.parquet","events.parquet"]})
    write_json(cache/"manifest.json",manifest)
    pd.DataFrame(audits).to_csv(output/"data_audit.csv",index=False,encoding="utf-8-sig")
    return manifest


def save_prior_hashes(output):
    hashes = {}
    for directory in ["tenam_drop_research_20260929", "tenam_rise_research_20260929", "tenam_near_zero_research_20260929", "tenam_percent_bins_research_20260929", "close_drop_3_5_research_20260929"]:
        base = ROOT/"outputs"/directory
        for name in ["summary.csv", "yearly.csv", "results.json", "report.html", "run_config.json"]:
            p = base/name
            if p.exists():
                hashes[p.relative_to(ROOT).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    for p in (ROOT/"backtrader/research").glob("*tenam*research.py"):
        if "bins_open_0940" not in p.name:
            hashes[p.relative_to(ROOT).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    write_json(output/"prior_result_hashes.json", hashes)


def run_research(output, manifest):
    cache = output/"cache"
    calendar = load_panel(cache/"calendar.parquet").date.tolist()
    calendar = [pd.Timestamp(d) for d in calendar if d <= pd.Timestamp(manifest["minute_data_end"])]
    if len(calendar) < 2:
        raise ValueError("至少需要两个交易日")
    index_by_day = {d:i for i,d in enumerate(calendar)}
    accounts, groups, settings = {}, {}, []
    for band,(lower,upper,label) in BANDS.items():
        for mode,title in MODES.items():
            name = f"{band}_{mode}"
            count = 2 if mode == "next_close" else 1
            sleeves = []
            for sleeve in range(count):
                account = Account(name, f"{label} · {title}", mode, False, 0., cash=1/count, sleeve=sleeve)
                sleeves.append(account)
                accounts[f"{name}_sleeve{sleeve}"] = account
            groups[name] = (band, mode, sleeves)
            settings.append(dict(name=name,band=band,lower=lower,upper=upper,upper_inclusive=upper==.10,
                                 exit_mode=mode,costs=False,slippage=0.,sleeves=count,
                                 initial_capital_per_sleeve=1/count,
                                 enforce_entry_liquidity=True,enforce_exit_liquidity=True))
    write_json(output/"run_config.json", dict(start=manifest["start"],requested_end=manifest["end"],
        last_signal_date=str(calendar[-2].date()),last_valuation_date=str(calendar[-1].date()),
        source_signature=manifest["signature"],snapshot_version=CACHE_VERSION,
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        initial_nav=1.,signal_time="10:00 close",entry_time="10:01 open",
        interval_rule="left_closed_right_open_except_positive_10_inclusive",round_decimals=10,
        exit_price_rule="next_open=daily_open_verified_0930; next_0940=0940_minute_close",
        scenarios=settings))
    signal_parts = {b:[] for b in BANDS}
    signal_counts = {b:[] for b in BANDS}
    current_month = None
    membership_audit = []
    for filename in manifest["panels"]:
        frame = load_panel(cache/filename)
        frame = frame[frame.date <= calendar[-1]]
        log(f"模拟 {filename}：{len(frame):,} 个股票日，20个区间×2种退出；明细按月保存")
        for date,group in frame.groupby("date",sort=True):
            date = pd.Timestamp(date)
            if date not in index_by_day:
                continue
            month = (date.year,date.month)
            if current_month is not None and month != current_month:
                flush_month(output, accounts, signal_parts, *current_month)
            current_month = month
            day_index = index_by_day[date]
            rows = {r["htsc_code"]:r for r in group.to_dict("records")}
            assigned = np.zeros(len(group),dtype=np.int8)
            for band,(lower,upper,_) in BANDS.items():
                mask = signal_mask(group, lower, upper)
                assigned += mask.to_numpy(dtype=np.int8)
                selected = group.loc[mask]
                signals = [rows[code] for code in selected.htsc_code]
                if date < calendar[-1]:
                    signal_parts[band].append(selected[["date","htsc_code","signal_return","s_close","b_open","b_volume","prev_ref","adj"]])
                    signal_counts[band].append(dict(date=date,count=len(selected)))
                for mode in MODES:
                    _,_,sleeves = groups[f"{band}_{mode}"]
                    for account in sleeves:
                        allow = date < calendar[-1] and (mode != "next_close" or day_index%2 == account.sleeve)
                        account.process(rows, signals, date, day_index, allow)
            eligible = group.signal_return.round(10).between(-.10,.10)&(group.s_volume>0)
            assert np.array_equal(assigned,eligible.to_numpy(dtype=np.int8)), f"区间漏选或重复：{date}"
            membership_audit.append(dict(date=date,assigned=int(assigned.sum()),eligible=int(eligible.sum()),duplicates=int((assigned>1).sum())))
        log(f"已完成 {filename}；账户净值均为正且现金闭合")
    if current_month:
        flush_month(output,accounts,signal_parts,*current_month)
    pd.DataFrame(membership_audit).to_parquet(output/"membership_audit.parquet",index=False)
    summaries, years = [], []
    for band in BANDS:
        pd.DataFrame(signal_counts[band]).to_parquet(output/f"signal_counts_{band}.parquet",index=False)
    for name,(band,mode,sleeves) in groups.items():
        account = combine_sleeves(name,band,mode,sleeves)
        for a in sleeves:
            d=output/name/f"sleeve_{a.sleeve}"
            d.mkdir(parents=True,exist_ok=True)
            pd.DataFrame(a.daily).to_parquet(d/"daily_nav.parquet",index=False)
        statistics, yearly = summarize_account(output,account,band)
        statistics.update(exit_mode=mode,lower=BANDS[band][0],upper=BANDS[band][1])
        summaries.append(statistics)
        years.extend(yearly)
        log(f"{account.label}：年化 {statistics['annual_return']:.2%}；回撤 {statistics['max_drawdown']:.2%}")
    summary, yearly = pd.DataFrame(summaries), pd.DataFrame(years)
    summary.to_csv(output/"summary.csv",index=False,encoding="utf-8-sig")
    yearly.to_csv(output/"yearly.csv",index=False,encoding="utf-8-sig")
    details=dict(first_signal_date=str(calendar[0].date()),last_signal_date=str(calendar[-2].date()),
        last_valuation_date=str(calendar[-1].date()),sessions=len(calendar),scenario_count=len(settings),
        bands={b:dict(lower=BANDS[b][0],upper=BANDS[b][1],label=BANDS[b][2],signals=sum(x["count"] for x in v),
                      mean_candidates=float(np.mean([x["count"] for x in v])),
                      median_candidates=float(np.median([x["count"] for x in v]))) for b,v in signal_counts.items()},
        results=summaries)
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
    bands=list(BANDS)
    labels=[BANDS[b][2].replace('+0%','0%') for b in bands]
    mode_names=list(MODES)
    palette=["#1f77b4","#ff7f0e","#2ca02c","#d62728","#9467bd","#8c564b","#e377c2","#6f6f6f","#9c9c00","#00a3a3"]
    lookup=summary.set_index("scenario")
    reference=pd.read_csv(REFERENCE_OUTPUT/"summary.csv").set_index("scenario")
    reference_cfg=json.loads((REFERENCE_OUTPUT/"run_config.json").read_text(encoding="utf-8"))
    assert reference_cfg["source_signature"]==manifest["signature"]
    assert reference_cfg["last_valuation_date"]==details["last_valuation_date"]
    curves=[]
    curve_lookup={}
    for name in summary.scenario:
        d=pd.read_parquet(output/name/"daily_nav.parquet")
        years=(pd.to_datetime(d.date)-pd.Timestamp(d.date.iloc[0])).dt.days.add(1)/365.25
        cagr=np.expm1(np.log(d.nav)/years).where(years>=1.)
        assert np.isclose(cagr.iloc[-1],lookup.loc[name,"annual_return"],rtol=1e-12,atol=1e-12)
        f=pd.DataFrame(dict(date=d.date,scenario=name,nav=d.nav,total_return=d.nav-1,expanding_cagr=cagr))
        curve_lookup[name]=f
        curves.append(f)
    pd.concat(curves,ignore_index=True).to_parquet(output/"return_curves.parquet",index=False)
    comparison=pd.DataFrame({"band":bands,"区间":labels,"日均候选数":[details['bands'][b]['mean_candidates'] for b in bands]})
    for mode in mode_names:
        comparison[f"{mode}_annual_return"]=[lookup.loc[f"{b}_{mode}","annual_return"] for b in bands]
        comparison[f"{mode}_max_drawdown"]=[lookup.loc[f"{b}_{mode}","max_drawdown"] for b in bands]
        comparison[f"{mode}_mean_trade_return"]=[lookup.loc[f"{b}_{mode}","mean_trade_return"] for b in bands]
    comparison["next_10_reference_annual_return"]=[reference.loc[f"{b}_next_10","annual_return"] for b in bands]
    comparison["0940_minus_1000_annual_return"]=comparison.next_0940_annual_return-comparison.next_10_reference_annual_return
    comparison.to_csv(output/"comparison.csv",index=False,encoding="utf-8-sig")
    annual=comparison[["next_open_annual_return","next_0940_annual_return","next_10_reference_annual_return"]].to_numpy()
    fig,ax=plt.subplots(figsize=(9,11))
    ax.imshow(np.clip(annual,-1,1),cmap="RdYlGn",vmin=-1,vmax=1,aspect="auto")
    ax.set_yticks(range(20),labels,fontsize=10)
    ax.set_xticks(range(3),["次日开盘","次日9:40","原次日10点"],fontsize=12)
    for i in range(20):
        for j in range(3):
            ax.text(j,i,f"{annual[i,j]:.2%}",ha="center",va="center",fontsize=11,
                    color="white" if abs(annual[i,j])>.65 else "#152535")
    ax.set_title("每天10点选股、10:01买入：不同次日卖点的年化收益\n2019-01-02—"+details['last_valuation_date'],fontsize=13,pad=15)
    ax.set_xlabel("零手续费、零税费、零滑点；颜色限于±100%，文字为完整数值",fontsize=9,labelpad=12)
    fig.tight_layout();fig.savefig(output/"annual_return_heatmap.png",dpi=165);plt.close(fig)
    interactive=[]
    for mode in mode_names:
        fig,axes=plt.subplots(2,2,figsize=(16,10),sharex="col",gridspec_kw={"height_ratios":[1.4,1]})
        fig.suptitle(f"每天10点按涨跌幅分组，10:01买入 → {MODES[mode]}卖出\n零手续费 · 零税费 · 零滑点",fontsize=15)
        pf=make_subplots(rows=2,cols=1,shared_xaxes=True,vertical_spacing=.08,
                         subplot_titles=("净值（起点1，对数坐标）","自2019年起累计年化收益率"))
        for i,b in enumerate(bands):
            name=f"{b}_{mode}"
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
        fig.text(.5,.008,f"{details['first_signal_date']}—{details['last_valuation_date']}；含买卖受阻处理；分组信号与原20区间研究一致",ha="center",fontsize=10)
        fig.tight_layout(rect=(0,.025,1,.935))
        fig.savefig(output/f"curves_{mode}.png",dpi=160);plt.close(fig)
        pf.update_yaxes(type="log",row=1,col=1)
        pf.update_yaxes(tickformat=".0%",row=2,col=1)
        pf.update_layout(height=850,title=MODES[mode]+"：双击图例可单独查看一个区间",template="plotly_white",hovermode="x unified",legend=dict(font=dict(size=11)))
        interactive.append(pf.to_html(full_html=False,include_plotlyjs=True if mode==mode_names[0] else False,div_id=f"chart_{mode}"))
    fig,axes=plt.subplots(5,4,figsize=(16,16),sharex=True)
    styles=[("next_open","#24936e","次日开盘"),("next_0940","#d78225","次日9:40"),("next_10","#276bb0","原次日10点")]
    for i,b in enumerate(bands):
        ax=axes.flat[i]
        for mode,color,label in styles:
            f=pd.read_parquet(REFERENCE_OUTPUT/f"{b}_next_10"/"daily_nav.parquet") if mode=="next_10" else curve_lookup[f"{b}_{mode}"]
            ax.plot(f.date,f.nav,color=color,label=label,linewidth=1.1)
        ax.set_title(labels[i],fontsize=12);ax.set_yscale("log");ax.grid(alpha=.18);ax.tick_params(labelsize=8)
    handles,_=axes.flat[0].get_legend_handles_labels()
    fig.legend(handles,[s[2] for s in styles],loc="upper center",ncol=3,bbox_to_anchor=(.5,.965),fontsize=11)
    fig.suptitle("每个买入涨跌幅区间：次日开盘、9:40、10点卖出的净值对照",fontsize=16,y=.99)
    fig.tight_layout(rect=(0,0,1,.945));fig.savefig(output/"curves_by_bin.png",dpi=140);plt.close(fig)
    table=pd.DataFrame({"10点买入区间":labels,"次日开盘年化":annual[:,0],"次日9:40年化":annual[:,1],"原次日10点年化":annual[:,2]})
    for col in table.columns[1:]:
        table[col]=table[col].map(lambda v:f"{v:.2%}")
    metrics=summary[["label","annual_return","total_return","max_drawdown","mean_trade_return","completed_trades"]].copy()
    for col in ["annual_return","total_return","max_drawdown","mean_trade_return"]:
        metrics[col]=metrics[col].map(lambda v:f"{v:.3%}")
    metrics.columns=["情景","年化收益","累计收益","最大回撤","已完成单笔平均收益","完成交易数"]
    notes=[
        "沿用原问题的买入时点：每天10:00分钟收盘相对除权调整昨收选股，10:01分钟开盘买入。不是9:40选股，也不是上一轮收盘跌幅−5%～−3%的策略。",
        "从−10%到+10%，每1个百分点一组，左闭右开，最后一组包含+10%；恰好0%只属于0%～+1%。",
        "新增40个独立账户：20区间×次日开盘/次日9:40。每天可用现金等权分配，失败买单资金留现金，已有未卖出股票不重复买；不融资，小数份额。",
        "次日是下一市场交易日。开盘使用日K开盘价并核对9:30分钟开盘、成交量，允许0.011元匹配容差；9:40使用09:40分钟收盘价与该分钟流动性代理。",
        "开盘位于推定跌停价保守视为卖不掉，不使用随后分钟最高价证明开盘时已经可以成交。9:40按该分钟封板代理判断。无成交、缺报价或疑似封死跌停则延后至下一交易日原时点，不改成当天较晚时点卖。",
        "卖出在当日10:01新买之前进行，资金可在本交易日用于新一轮买入。历史ST及盘口不全，成交判断不是真实委托队列回放。",
        "佣金、税费、滑点均为0；未模拟整手、容量、冲击及真实分红到账税费。原始除权事件在次自然日生效。",
        "前一轮次日10点曲线仅作同源对照，直接引用其已核验结果，未更改原文件。新账户最大回撤取开盘、9:40、10点、10:01和收盘五个估值点；原次日10点最大回撤的采样点较少，报告主要比较收益，不混称逐分钟最大回撤。",
        "最后交易日不新买，受阻未平仓保留并按最后可得价估值。所有账户使用相同日历和实际数据终点。",
        "历史样本有退市股缺失和幸存者偏差，多个区间排名属于样本内探索。已完成单笔均值含受阻延期，不能直接按252次复利推算组合年化。",
    ]
    images=[]
    for filename in ["annual_return_heatmap.png","curves_by_bin.png"]:
        encoded=base64.b64encode((output/filename).read_bytes()).decode("ascii")
        images.append(f'<img src="data:image/png;base64,{encoded}" alt="{filename}">')
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>10点分组买入：次日开盘与9:40卖出</title>
    <style>body{{max-width:1450px;margin:28px auto;padding:0 24px;font:15px/1.75 "Microsoft YaHei",sans-serif;color:#203047}}img{{max-width:100%;height:auto}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:7px;border-bottom:1px solid #ddd;text-align:right}}li{{margin:8px 0}}.scroll{{overflow:auto}}details{{margin:20px 0}}</style></head><body>
    <h1>每天10点按涨跌幅分组买入：补测次日开盘与9:40卖出</h1>
    <p>{details['first_signal_date']}至{details['last_valuation_date']}；{details['sessions']}个交易日；最后买入日{details['last_signal_date']}。零手续费、零税费、零滑点。</p>
    <h2>年化收益对比</h2>{table.to_html(index=False,border=0)}{images[0]}
    <h2>交互式收益曲线</h2><p>点击图例隐藏、双击单看；可离线缩放。上图净值，下图自2019年起累计年化。</p>{''.join(interactive)}
    <h2>各区间与原次日10点比较</h2>{images[1]}
    <details><summary>展开40个新情景的完整指标</summary><div class="scroll">{metrics.to_html(index=False,border=0)}</div></details>
    <h2>口径与边界</h2><ol>{''.join('<li>'+n+'</li>' for n in notes)}</ol>
    <p>同目录保存comparison.csv、summary.csv、yearly.csv、return_curves.parquet及分月信号、成交、受阻明细和逐日账户。</p></body></html>'''
    (output/"report.html").write_text(html,encoding="utf-8")
    (output/"report.md").write_text("# 10点分组买入：次日开盘与9:40卖出\n\n"+table.to_markdown(index=False)+"\n\n"+metrics.to_markdown(index=False)+"\n\n"+"\n".join('- '+n for n in notes),encoding="utf-8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",default="2019-01-01")
    parser.add_argument("--end",default="2026-09-29")
    parser.add_argument("--output-dir",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--render-only",action="store_true")
    parser.add_argument("--extract-only",action="store_true")
    args=parser.parse_args()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    if args.render_only:
        out=args.output_dir
        render_report(out,pd.read_csv(out/"summary.csv"),pd.read_csv(out/"yearly.csv"),
                      json.loads((out/"results.json").read_text(encoding="utf-8")),
                      json.loads((out/"cache/manifest.json").read_text(encoding="utf-8")))
        return
    if (args.output_dir/"run_config.json").exists():
        raise RuntimeError("该目录已有账户结果或未完成任务；使用新的输出目录，避免覆盖研究记录。")
    save_prior_hashes(args.output_dir)
    manifest=prepare_cache(args.output_dir,args.start,args.end)
    if not args.extract_only:
        run_research(args.output_dir,manifest)


if __name__=="__main__":
    main()


