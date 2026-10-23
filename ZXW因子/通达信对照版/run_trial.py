"""20股独立试算；只读取生产数据，产出全部写入指定试验目录。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import duckdb
import numpy as np
import pandas as pd

from formula import Program, OUTPUTS, PREFIX

ROOT=Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT/"ZXW因子"))
# 用户明确要求沿用现有 COST；只调用无持久化副作用的纯数组内核。
from 筹码结构因子 import _compute_chouma_cost_series

CODES=["000001.SZ","000002.SZ","000333.SZ","002223.SZ","002338.SZ","002594.SZ","002845.SZ",
       "300041.SZ","300750.SZ","301023.SZ","301303.SZ","301418.SZ","600000.SH","600519.SH",
       "600777.SH","601318.SH","601398.SH","688010.SH","688197.SH","688981.SH"]
SIGNALS=OUTPUTS+["五日内六级（去掉集中总）"]
DISPLAY={"E":"MAC总信号","K":"K线底信号","A":"集中总信号","B":"筹码峰信号","I":"均线类信号","R":"KDJ超卖R信号"}
OLD_MAP={"E":"tdx_signal_e","K":"tdx_signal_k","A":"tdx_signal_a","B":"tdx_signal_b",
         "I":"tdx_signal_i","R":"tdx_signal_r","五日内六级":"tdx_five_day_level6",
         "五日内六级（去掉集中总）":"tdx_five_day_level6_no_concentration"}
DB=Path("D:/database")


def label(name):
    return PREFIX+DISPLAY.get(name,name)


def validate_keys(frame,kind):
    if frame.duplicated(["htsc_code","time"]).any():
        raise ValueError(f"{kind}: duplicate stock-date key")


def load_inputs(con,codes,end):
    con.register("selected_codes",pd.DataFrame({"htsc_code":codes}))
    def load(root,cols):
        files=[str(p) for p in root.glob("year=*/month=*/merged.parquet")]
        con.read_parquet(files,hive_partitioning=False,union_by_name=True).create_view("source")
        return con.execute(f"SELECT {cols} FROM source SEMI JOIN selected_codes USING(htsc_code) WHERE time<=? ORDER BY htsc_code,time",[end]).df()
    raw=load(DB/"stock_basic_data_daily","htsc_code,time,open,high,low,close,volume")
    adj=load(DB/"stock_adj_daily/adj_factor_daily","htsc_code,time,adj_factor")
    turnover=load(DB/"qmt_turnover_data","htsc_code,time,turnover_rate")
    for frame,kind in [(raw,"raw"),(adj,"adj"),(turnover,"turnover")]:validate_keys(frame,kind)
    raw=raw.merge(adj,on=["htsc_code","time"],how="left",validate="one_to_one")
    raw=raw.merge(turnover,on=["htsc_code","time"],how="left",validate="one_to_one")
    segments=pd.read_parquet(DB/"stock_adj_daily/adj_factor_segments.parquet")
    segments=segments[segments.htsc_code.isin(codes)].sort_values(["htsc_code","begin_date"])
    if segments.duplicated(["htsc_code","begin_date"]).any():raise ValueError("Duplicate adjustment segment")
    reports=[]
    pieces=[]
    for code,g in raw.groupby("htsc_code",sort=True):
        g=g.copy()
        sg=segments[segments.htsc_code.eq(code)]
        expected=np.ones(len(g))
        if len(sg):
            if not np.all(np.isfinite(sg.xdy)&(sg.xdy>0)):raise ValueError("Invalid xdy")
            dates=pd.DatetimeIndex(sg.begin_date)
            loc=dates.searchsorted(g.time,side="right")-1
            active=loc>=0
            expected[active]=np.cumprod(sg.xdy.to_numpy())[loc[active]]
        else:
            active=np.zeros(len(g),dtype=bool)
        if g.loc[active,"adj_factor"].isna().any():raise ValueError(f"{code}: missing post-event adjustment")
        got=g.adj_factor.fillna(1).to_numpy()
        if not np.allclose(got,expected,rtol=1e-10,atol=1e-12):raise ValueError(f"{code}: daily/segment adjustment mismatch")
        reports.append({"code":code,"rows":len(g),"adj_max_error":float(np.max(np.abs(got-expected))),
                        "adjustment_events":len(sg),"missing_turnover":int(g.turnover_rate.isna().sum()),
                        "zero_volume":int(g.volume.eq(0).sum())})
        for col in ["open","high","low","close"]:g[col]=g[col]*got
        # Match the existing COST input adapter's explicit fillna(0) rule.
        g["turnover_rate"]=g.turnover_rate.fillna(0)
        pieces.append(g)
    if set(raw.htsc_code)!=set(codes):raise ValueError("Some selected stocks have no data")
    return pd.concat(pieces,ignore_index=True),reports,load


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--end",default="2026-10-09")
    parser.add_argument("--out",type=Path,default=ROOT/"temp/tdx_reference_20261013")
    parser.add_argument("--cost-mode",choices=["saved","kernel"],default="saved")
    args=parser.parse_args()
    args.out=args.out.resolve()
    if args.out==DB or DB in args.out.parents:raise ValueError("Trial output must not be inside production database")
    args.out.mkdir(parents=True,exist_ok=True)
    program=Program()
    native=program.native(args.out/"build")
    con=duckdb.connect();con.execute("SET threads=4")
    raw,input_report,loader=load_inputs(con,CODES,args.end)
    old_frames=[]
    saved_cost_percentiles=[1,5,15,33,34,35,66,67,85,95,99]
    for f in list(OLD_MAP.values())+[f"cost_{q}pct" for q in saved_cost_percentiles]:
        x=loader(DB/"signal_daily"/("factor="+f),"htsc_code,time,value")
        validate_keys(x,f)
        old_frames.append(x.rename(columns={"value":f}).set_index(["htsc_code","time"]))
    old=pd.concat(old_frames,axis=1)
    by_stock=[]; diffs=[]; performance=[]; out_frames=[]; cost_checks=[]
    native_errors={}; all_prefix_checks=[]
    discrete_mismatch={}
    for index,(code,g) in enumerate(raw.groupby("htsc_code",sort=True),1):
        g=g.sort_values("time").reset_index(drop=True)
        arrays={name:np.ascontiguousarray(g[col],dtype=float) for name,col in
                [("O","open"),("H","high"),("L","low"),("C","close"),("V","volume")]}
        pct=np.array([int(k[4:]) for k in program.costs],dtype=np.int64)
        t0=time.perf_counter()
        costs=_compute_chouma_cost_series(arrays["H"],arrays["L"],arrays["C"],arrays["V"],
                                         np.ascontiguousarray(g.turnover_rate,dtype=float),pct)
        costs=np.asarray(costs,dtype=float)
        costs[costs<=0]=np.nan
        cost_seconds=time.perf_counter()-t0
        arrays.update(dict(zip(program.costs,costs)))
        old_one=old.reindex(pd.MultiIndex.from_arrays([[code]*len(g),g.time],names=["htsc_code","time"]))
        # Keep the user's already saved COST values bit-for-bit for available
        # percentiles. Only unexported percentiles use the existing pure kernel.
        # The final Boolean A/B need only saved COST(5/33/95); no regenerated
        # unexported percentile can affect the final signal.
        replay_cost={q:arrays[f"cost{q}"].copy() for q in [5,33,95]}
        if args.cost_mode=="saved":
            for q in saved_cost_percentiles:
                y=old_one[f"cost_{q}pct"].to_numpy(dtype=float)
                if not np.isfinite(y).all():raise ValueError(f"{code}: saved COST({q}) coverage missing")
                arrays[f"cost{q}"]=np.where(y>0,y,np.nan)
        t0=time.perf_counter(); actual=native(arrays); native_seconds=time.perf_counter()-t0
        t0=time.perf_counter(); expected=program.python(arrays); python_seconds=time.perf_counter()-t0
        for name in expected:
            x,y=actual[name],expected[name]
            if not np.array_equal(np.isnan(x),np.isnan(y)):raise AssertionError(f"{code}/{name}: NaN mask mismatch")
            finite=np.isfinite(x)&np.isfinite(y)
            max_error=float(np.max(np.abs(x[finite]-y[finite]))) if finite.any() else 0.
            native_errors[name]=max(native_errors.get(name,0),max_error)
            np.testing.assert_allclose(x,y,rtol=1e-8,atol=1e-8,equal_nan=True,err_msg=f"{code}/{name}")
            if name in SIGNALS:
                discrete_mismatch[name]=discrete_mismatch.get(name,0)+int(np.count_nonzero(x!=y))
        for stop in sorted(set([min(249,len(g)),min(250,len(g)),len(g)//2,len(g)-1])):
            subset={k:v[:stop] for k,v in arrays.items()}
            short=native(subset)
            for name in SIGNALS:
                np.testing.assert_allclose(short[name],actual[name][:stop],rtol=0,atol=0,equal_nan=True,err_msg=f"prefix {code}/{stop}/{name}")
            all_prefix_checks.append({"code":code,"bars":stop,"status":"PASS"})
        enough=np.arange(len(g))>=249
        assert np.all(actual["五日内六级"][~enough]==0)
        assert np.all(actual["五日内六级"]<=actual["五日内六级（去掉集中总）"])
        assert np.array_equal(actual["五日内六级"],pd.Series(actual["超强底"]).rolling(5,min_periods=1).max())
        # All intermediate vectors preserve original formula variable names with prefix.
        frame=pd.DataFrame({label(k):v for k,v in actual.items() if k!="DRAWNULL"})
        frame.insert(0,"time",g.time);frame.insert(0,"htsc_code",code)
        frame.to_parquet(args.out/f"{code}_all_factors.parquet",index=False)
        saved_input=pd.DataFrame(arrays);saved_input.insert(0,"time",g.time);saved_input.insert(0,"htsc_code",code)
        saved_input.to_parquet(args.out/f"{code}_inputs.parquet",index=False)
        selected=frame[["htsc_code","time"]+[label(k) for k in SIGNALS]].copy()
        selected=selected.join(old,on=["htsc_code","time"])
        if selected[list(OLD_MAP.values())].isna().any().any():raise ValueError(f"{code}: missing old signal comparison keys")
        for q in [5,33,95]:
            x=replay_cost[q];y=selected[f"cost_{q}pct"].to_numpy()
            ok=np.isfinite(x)&np.isfinite(y)&(y>0)
            cost_checks.append({"code":code,"percentile":q,"matched":int(ok.sum()),
                                "missing_old":int((~np.isfinite(y)).sum()),
                                "max_abs":float(np.max(np.abs(x[ok]-y[ok]))) if ok.any() else None,
                                "median_abs":float(np.median(np.abs(x[ok]-y[ok]))) if ok.any() else None})
        if args.cost_mode=="saved":
            finite=np.isfinite(arrays["cost33"])
            assert np.array_equal(actual["B"][finite]>0,(arrays["C"]>=arrays["cost33"]*0.98)[finite])
        # Comparisons use mature history; retain all dates in output for debugging.
        evaluation=(g.time>=pd.Timestamp("2025-01-01"))&enough
        new=actual["五日内六级"]>0
        omit=selected["tdx_five_day_level6_no_concentration"].to_numpy()>0
        standard=selected["tdx_five_day_level6"].to_numpy()>0
        row={"code":code,"history_start":str(g.time.min().date()),"history_end":str(g.time.max().date()),"history_bars":len(g),
             "evaluation_rows":int(evaluation.sum()),"new_positive":int((new&evaluation).sum()),
             "old_omit_positive":int((omit&evaluation).sum()),"old_full_positive":int((standard&evaluation).sum()),
             "both_vs_omit":int((new&omit&evaluation).sum()),"new_only_vs_omit":int((new&~omit&evaluation).sum()),
             "old_only_vs_omit":int((~new&omit&evaluation).sum()),
             "new_only_vs_full":int((new&~standard&evaluation).sum()),"old_only_vs_full":int((~new&standard&evaluation).sum())}
        for k in ["E","K","A","B","I","R"]:
            row[f"{k}_different"]=int(((actual[k]>0)!=(selected[OLD_MAP[k]].to_numpy()>0))[evaluation].sum())
        by_stock.append(row)
        m=evaluation&((new!=omit)|(new!=standard))
        diffs.append(selected.loc[m].copy())
        out_frames.append(selected)
        performance.append({"code":code,"cost_seconds":cost_seconds,"native_seconds":native_seconds,"python_seconds":python_seconds})
        print(f"[{index}/20] {code} bars={len(g)} new={row['new_positive']} old_omit={row['old_omit_positive']} C++={native_seconds:.3f}s Python={python_seconds:.3f}s",flush=True)
    all_signals=pd.concat(out_frames,ignore_index=True)
    all_signals.to_parquet(args.out/"signals_20stocks.parquet",index=False)
    pd.concat(diffs,ignore_index=True).to_parquet(args.out/"differences_2025_onward.parquet",index=False)
    total={k:sum(r[k] for r in by_stock) for k in by_stock[0] if k not in ["code","history_start","history_end"]}
    report={"end":args.end,"scope":"independent 20-stock trial; not TDX or THS terminal ground truth",
            "formula_sha256":hashlib.sha256(program.source.encode()).hexdigest(),
            "cost_mode":args.cost_mode,
            "cost_source":("saved COST percentiles "+str(saved_cost_percentiles)+"; unexported percentiles from existing pure kernel; final A/B depend only on saved COST(5/33/95)"
                           if args.cost_mode=="saved" else "existing _compute_chouma_cost_series, same minD=0.01/AC=1/turnover-based defaults; read-only fresh history computation"),
            "adjustment":"existing ratio backward adj_factor_daily, validated against cumulative segment xdy",
            "cost_source_sha256":hashlib.sha256((ROOT/"ZXW因子/筹码结构因子.py").read_bytes()).hexdigest(),
            "evaluation_start":"2025-01-01","inputs":input_report,"summary":total,"per_stock":by_stock,
            "python_cpp_max_abs_error":native_errors,"python_cpp_discrete_mismatch":discrete_mismatch,
            "prefix_checks":all_prefix_checks,"performance":performance,"existing_cost_comparison":cost_checks,
            "names":{name:label(name) for name in SIGNALS},"native_library":native.dll}
    (args.out/"trial_report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(total,ensure_ascii=False,indent=2),flush=True)


if __name__=="__main__":
    main()
