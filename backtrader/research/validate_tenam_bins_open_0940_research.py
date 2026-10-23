# -*- coding: utf-8 -*-
"""独立验证零成本账户；按证券份额变动重建全部逐日净值，不调用账户引擎。"""
from pathlib import Path
import hashlib
import json

import duckdb
import numpy as np
import pandas as pd


OUTPUT=Path(__file__).resolve().parents[2]/"outputs/tenam_bins_open_0940_research_20260929"


def validate(output=OUTPUT):
    cfg=json.loads((output/"run_config.json").read_text(encoding="utf-8"))
    manifest=json.loads((output/"cache/manifest.json").read_text(encoding="utf-8"))
    results=json.loads((output/"results.json").read_text(encoding="utf-8"))
    assert manifest["version"]==6 and len(cfg["scenarios"])==40
    assert cfg["interval_rule"]=="left_closed_right_open_except_positive_10_inclusive"
    con=duckdb.connect();con.execute("SET threads=2");con.execute("SET memory_limit='4GB'")
    panels=[str(output/"cache"/p) for p in manifest["panels"]]
    codes=con.execute("SELECT DISTINCT htsc_code FROM read_parquet(?) ORDER BY 1",[panels]).df().htsc_code.tolist()
    sample_daily=pd.read_parquet(output/cfg["scenarios"][0]["name"]/"daily_nav.parquet")
    calendar=pd.DataFrame(dict(date=pd.to_datetime(sample_daily.date),i=np.arange(len(sample_daily))))
    day_map=dict(zip(calendar.date,calendar.i));code_map={c:j for j,c in enumerate(codes)}
    prices=np.full((len(calendar),len(codes)),np.nan,dtype=float)
    for path in panels:
        frame=pd.read_parquet(path,columns=["date","htsc_code","d_close","adj"])
        di=pd.to_datetime(frame.date).map(day_map)
        mask=di.notna()
        prices[di[mask].to_numpy(dtype=int),frame.loc[mask,"htsc_code"].map(code_map).to_numpy(dtype=int)]=(frame.d_close*frame.adj)[mask].to_numpy()
    del frame
    prices=pd.DataFrame(prices).ffill().to_numpy()
    known=np.isfinite(prices);np.nan_to_num(prices,copy=False,nan=0.)
    cm=pd.DataFrame(dict(code=codes,j=np.arange(len(codes))))
    con.register("code_map",cm);con.register("calendar",calendar)
    audits=[];samples=[]
    for setting in cfg["scenarios"]:
        name=setting["name"];print("Validating:",name,flush=True)
        assert setting["costs"] is False and setting["slippage"]==0.
        path=(output/name/"trades/sleeve=*/year=*/month=*/merged.parquet").as_posix().replace("'","''")
        con.execute(f"CREATE OR REPLACE VIEW t AS SELECT * FROM read_parquet('{path}')")
        fact=con.execute("""SELECT count(*) n,max(abs(fees)) max_fee,
            max(abs(net_return-(exit_raw*exit_adj/(entry_raw*entry_adj)-1))) return_error,
            count(*) FILTER(WHERE round(signal_return,10)<? OR round(signal_return,10)>? OR (round(signal_return,10)=? AND NOT ?) OR signal_return IS NULL) out_of_band,
            min(holding_sessions) min_holding_sessions FROM t""",[setting["lower"],setting["upper"],setting["upper"],setting["upper_inclusive"]]).df().iloc[0]
        assert fact.max_fee==0. and fact.return_error<1e-10 and fact.out_of_band==0
        if setting["exit_mode"]!="same_close": assert fact.min_holding_sessions>=1
        bad_index=con.execute("""SELECT count(*) FROM t JOIN calendar e ON e.i=t.entry_index
            JOIN calendar x ON x.i=t.exit_index WHERE e.date<>t.entry_date OR x.date<>t.exit_date""").fetchone()[0]
        assert bad_index==0
        daily=pd.read_parquet(output/name/"daily_nav.parquet")
        pd.testing.assert_series_equal(pd.to_datetime(daily.date).reset_index(drop=True),calendar.date.reset_index(drop=True),check_names=False)
        opened=json.loads((output/name/"open_positions.json").read_text(encoding="utf-8"))
        pending=pd.DataFrame([dict(code=p["code"],entry_index=p["entry_index"],entry_cost=p["cost"],units=p["units"],sleeve=p["sleeve"]) for p in opened],columns=["code","entry_index","entry_cost","units","sleeve"]).astype(dict(code="string",entry_index="int64",entry_cost="float64",units="float64",sleeve="int64"))
        con.register("pending",pending)
        sleeve_errors=[]
        for sleeve in range(setting["sleeves"]):
            sd=pd.read_parquet(output/name/f"sleeve_{sleeve}/daily_nav.parquet")
            sf=con.execute("""SELECT i,sum(buys) buys,sum(sales) sales FROM (
                SELECT entry_index i,entry_cost buys,0. sales FROM t WHERE sleeve=? UNION ALL
                SELECT exit_index i,0. buys,exit_received sales FROM t WHERE sleeve=? UNION ALL
                SELECT entry_index i,entry_cost buys,0. sales FROM pending WHERE sleeve=?)
                GROUP BY i ORDER BY i""",[sleeve,sleeve,sleeve]).df()
            buys=np.zeros(len(calendar));sales=np.zeros(len(calendar))
            buys[sf.i.to_numpy(dtype=int)]=sf.buys.to_numpy()
            sales[sf.i.to_numpy(dtype=int)]=sf.sales.to_numpy()
            initial=setting["initial_capital_per_sleeve"]
            opening=np.r_[initial,sd.cash.to_numpy()[:-1]]
            relative_scale=np.maximum(np.r_[initial,sd.nav.to_numpy()[:-1]],1e-300)
            closing=opening+sales-buys
            step_error=float(np.max(np.abs(closing-sd.cash.to_numpy())/relative_scale))
            assert step_error<1e-9,(name,sleeve,step_error)
            available=opening+sales if setting["exit_mode"] in ("next_open","next_0940") else opening
            assert np.all((available-buys)/relative_scale>=-1e-9),"提前使用收盘卖出资金或融资"
            if setting["exit_mode"]=="next_close":
                assert np.all(buys[np.arange(len(calendar))%2!=sleeve]==0.)
            assert (sd.cash>=0.).all()
            sleeve_errors.append(step_error)
        flows=con.execute("""SELECT i,sum(flow) flow FROM (
            SELECT entry_index i,-entry_cost flow FROM t UNION ALL
            SELECT exit_index i,exit_received flow FROM t UNION ALL
            SELECT entry_index i,-entry_cost flow FROM pending) GROUP BY i ORDER BY i""").df()
        movement=np.zeros(len(calendar));movement[flows.i.to_numpy(dtype=int)]=flows.flow.to_numpy()
        cash=1.+np.cumsum(movement)
        changes=con.execute("""SELECT q.i,c.j,sum(q.dq) dq FROM (
            SELECT code,entry_index i,entry_cost/(entry_raw*entry_adj) dq FROM t UNION ALL
            SELECT code,exit_index i,-entry_cost/(entry_raw*entry_adj) dq FROM t UNION ALL
            SELECT code,entry_index i,units dq FROM pending) q
            JOIN code_map c USING(code) GROUP BY q.i,c.j""").df()
        delta=np.zeros_like(prices)
        delta[changes.i.to_numpy(dtype=int),changes.j.to_numpy(dtype=int)]=changes.dq.to_numpy()
        del changes
        units=np.cumsum(delta,axis=0);del delta
        assert not ((np.abs(units)>1e-10)&~known).any(),"存在无法估值的持仓"
        assert units.min()>-1e-10,"独立账本出现负持仓"
        valued=np.einsum("ij,ij->i",units,prices)
        expected_last=np.zeros(len(codes))
        for p in opened: expected_last[code_map[p["code"]]]+=p["units"]
        assert np.allclose(units[-1],expected_last,rtol=1e-9,atol=1e-11)
        del units
        scale=np.maximum(1.,daily.nav.to_numpy())
        cash_error=float(np.max(np.abs(cash-daily.cash.to_numpy())/scale))
        nav_error=float(np.max(np.abs(cash+valued-daily.nav.to_numpy())/scale))
        assert cash_error<1e-9 and nav_error<1e-9,(name,cash_error,nav_error)
        audits.append(dict(scenario=name,trades=int(fact.n),max_scaled_cash_error=cash_error,
            max_scaled_nav_error=nav_error,max_trade_return_error=float(fact.return_error),
            zero_fees_confirmed=True,band_boundaries_confirmed=True,open_positions=len(opened),
            max_sleeve_step_cash_error=max(sleeve_errors),no_early_reuse_of_close_proceeds=True))
        sample=con.execute("""SELECT code,entry_date,exit_date,entry_raw,exit_raw
            FROM t ORDER BY hash(code,entry_date,exit_date) LIMIT 3""").df()
        sample["exit_clock"]="09:30:00" if setting["exit_mode"]=="next_open" else "09:40:00"
        sample["exit_mode"]=setting["exit_mode"]
        samples.append(sample)
        print("Passed:",name,"NAV error",nav_error,flush=True)
    max_raw_error=0.
    max_opening_minute_difference=0.
    for row in pd.concat(samples,ignore_index=True).itertuples(index=False):
        for entry,date,clock,field,price in [(True,row.entry_date,"10:01:00","open",row.entry_raw),(False,row.exit_date,row.exit_clock,"close",row.exit_raw)]:
            date=pd.Timestamp(date)
            path=Path("D:/database/stock_basic_data_mins")/f"year={date.year}"/f"month={date.month:02d}"/f"day={date.day:02d}"/"merged.parquet"
            if not entry and row.exit_mode=="next_open":
                daily=Path("D:/database/stock_basic_data_daily")/f"year={date.year}"/f"month={date.month:02d}"/"merged.parquet"
                vals=con.execute("SELECT open FROM read_parquet(?) WHERE htsc_code=? AND cast(time AS DATE)=?",[str(daily),row.code,date.date()]).fetchall()
                minute=con.execute("SELECT open,volume FROM read_parquet(?) WHERE htsc_code=? AND cast(time AS TIME)=TIME '09:30'",[str(path),row.code]).fetchall()
                assert len(minute)==1 and minute[0][1]>0
                difference=abs(minute[0][0]-price)
                assert difference<=.011
                max_opening_minute_difference=max(max_opening_minute_difference,difference)
            else:
                vals=con.execute(f"SELECT {field} FROM read_parquet(?) WHERE htsc_code=? AND cast(time AS TIME)=?::TIME",[str(path),row.code,clock]).fetchall()
            assert len(vals)==1
            max_raw_error=max(max_raw_error,abs(vals[0][0]-price))
    assert max_raw_error<1e-12
    # 用独立的floor映射检查全部信号，区间边界不可重叠或遗漏。
    all_signal_paths=(output/"signals/band=*/year=*/month=*/merged.parquet").as_posix().replace("'","''")
    con.execute(f"CREATE VIEW signals AS SELECT * FROM read_parquet('{all_signal_paths}')")
    duplicates=con.execute("SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM signals GROUP BY htsc_code,date HAVING n>1)").fetchone()[0]
    assert duplicates==0
    band_audits=[]
    for band,setting in results["bands"].items():
        rows=con.execute("SELECT count(*) n,count(*) FILTER(WHERE least(9,floor(round(signal_return*100,8)))<>?) bad FROM signals WHERE band=?",[round(setting["lower"]*100),band]).fetchone()
        assert rows[0]==setting["signals"] and rows[1]==0
        band_audits.append(dict(band=band,signals=rows[0]))
    audit=pd.read_parquet(output/"membership_audit.parquet")
    assert (audit.assigned==audit.eligible).all() and audit.duplicates.sum()==0
    eligible=con.execute("SELECT count(*) FROM read_parquet(?) WHERE round(signal_return,10) BETWEEN -.10 AND .10 AND s_volume>0 AND date<?",[panels,cfg["last_valuation_date"]]).fetchone()[0]
    assert eligible==sum(b["signals"] for b in band_audits)
    reference=output.parent/"tenam_percent_bins_research_20260929"
    ref_paths=(reference/"signals/band=*/year=*/month=*/merged.parquet").as_posix().replace("'","''")
    con.execute(f"CREATE VIEW reference_signals AS SELECT * FROM read_parquet('{ref_paths}')")
    fingerprint="SELECT band,date,count(*),sum(cast(hash(htsc_code,signal_return) AS HUGEINT)) FROM {} GROUP BY band,date ORDER BY band,date"
    assert con.execute(fingerprint.format("signals")).fetchall()==con.execute(fingerprint.format("reference_signals")).fetchall()
    reference_summary=pd.read_csv(reference/"summary.csv").set_index("scenario")
    comparison=pd.read_csv(output/"comparison.csv")
    for r in comparison.itertuples(index=False):
        assert np.isclose(r.next_10_reference_annual_return,reference_summary.loc[f"{r.band}_next_10","annual_return"],rtol=1e-12,atol=1e-12)
    curves=pd.read_parquet(output/"return_curves.parquet")
    summary=pd.read_csv(output/"summary.csv").set_index("scenario")
    for name,g in curves.groupby("scenario"):
        assert np.isclose(g.expanding_cagr.iloc[-1],summary.loc[name,"annual_return"],rtol=1e-12,atol=1e-12)
        early=(pd.to_datetime(g.date)-pd.Timestamp(g.date.iloc[0])).dt.days.add(1)<365.25
        assert g.loc[early,"expanding_cagr"].isna().all()
        daily=pd.read_parquet(output/name/"daily_nav.parquet")
        points=pd.read_parquet(output/name/"intraday_nav.parquet")
        assert np.array_equal(g.nav.to_numpy(),daily.nav.to_numpy())
        assert np.allclose(g.total_return.to_numpy(),g.nav.to_numpy()-1,rtol=1e-12,atol=1e-12)
        full=np.r_[1.,points.nav.to_numpy()]
        drawdown=float(np.min(full/np.maximum.accumulate(full)-1))
        assert np.isclose(drawdown,summary.loc[name,"max_drawdown"],rtol=1e-12,atol=1e-12)
        assert np.isclose(daily.nav.iloc[-1]-1,summary.loc[name,"total_return"],rtol=1e-12,atol=1e-12)
        sleeves=[pd.read_parquet(p) for p in sorted((output/name).glob("sleeve_*/daily_nav.parquet"))]
        assert np.allclose(sum(s.nav.to_numpy() for s in sleeves),daily.nav.to_numpy(),rtol=1e-12,atol=1e-12)
    # 拷贝的价格快照有源文件指纹，复权口径仍独立核对生产日频因子。
    pp=(output/"cache/panel_*.parquet").as_posix().replace("'","''")
    con.execute(f"CREATE VIEW panel AS SELECT * FROM read_parquet('{pp}')")
    con.execute("CREATE TABLE actions AS SELECT htsc_code,date,prev_date,prev_ref FROM panel WHERE abs(adj/prev_adj-1)>1e-8")
    con.execute("CREATE TABLE action_keys AS SELECT htsc_code,date FROM actions UNION SELECT htsc_code,prev_date date FROM actions")
    con.execute("""CREATE TABLE a AS SELECT p.htsc_code,p.time date,p.adj_factor FROM read_parquet('D:/database/stock_adj_daily/adj_factor_daily/year=*/month=*/merged.parquet') p JOIN action_keys k ON p.htsc_code=k.htsc_code AND p.time=k.date""")
    con.execute("""CREATE TABLE d AS SELECT p.htsc_code,cast(p.time AS DATE) date,p.close FROM read_parquet('D:/database/stock_basic_data_daily/year=*/month=*/merged.parquet') p JOIN action_keys k ON p.htsc_code=k.htsc_code AND cast(p.time AS DATE)=k.date""")
    adj=con.execute("""SELECT count(*) n,max(abs(p.prev_ref-d.close*a0.adj_factor/a1.adj_factor)/(d.close*a0.adj_factor/a1.adj_factor)) AS reference_error
        FROM actions p JOIN d ON d.htsc_code=p.htsc_code AND d.date=p.prev_date
        JOIN a a0 ON a0.htsc_code=p.htsc_code AND a0.date=p.prev_date
        JOIN a a1 ON a1.htsc_code=p.htsc_code AND a1.date=p.date""").fetchone()
    assert adj[1]<1e-8
    for path,expected in json.loads((output/"prior_result_hashes.json").read_text()).items():
        assert hashlib.sha256((output.parents[1]/path).read_bytes()).hexdigest()==expected
    snapshot_hashes=manifest.get("snapshot_sha256",{})
    for name,digest in snapshot_hashes.items():
        assert hashlib.sha256((output/"cache"/name).read_bytes()).hexdigest()==digest
    script=output.parents[1]/"backtrader/research/tenam_bins_open_0940_research.py"
    assert hashlib.sha256(script.read_bytes()).hexdigest()==cfg["script_sha256"]
    result=dict(account_audits=audits,raw_trades_checked=sum(len(s) for s in samples),
        raw_prices_checked=sum(len(s) for s in samples)*2,max_raw_price_error=max_raw_error,
        max_opening_minute_difference=max_opening_minute_difference,reference_signals_matched=True,reference_cagr_matched=True,
        signal_rows_checked=eligible,signal_duplicates=duplicates,band_audits=band_audits,
        adjustment_rows_checked=adj[0],max_adjustment_relative_error=adj[1],
        annualized_curve_checks_passed=True,prior_results_unchanged=True,
        snapshot_hashes_passed=True,script_hash_passed=True)
    (output/"validation.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    note=(f"独立从{sum(a['trades'] for a in audits):,}笔交易重建40个账户全部逐日证券份额、现金和净值；"
          f"最大归一误差{max(a['max_scaled_nav_error'] for a in audits):.3g}。逐份资金核对无融资、无提前使用收盘卖出款；"
          f"抽查{result['raw_prices_checked']}个成交价格与对应日线或分钟来源完全一致；核对{adj[0]:,}条除权参考价；"
          f"{eligible:,}条信号无分组重复或遗漏，并与原20区间研究一致；源快照、脚本指纹及原研究文件核验通过。")
    hp=output/"report.html";html=hp.read_text(encoding="utf-8")
    marker="<!-- independent-validation -->"
    html=html.split(marker)[0].removesuffix("</body></html>")
    hp.write_text(html+marker+"<h2>独立核验</h2><p>"+note+"</p></body></html>",encoding="utf-8")
    mp=output/"report.md";md=mp.read_text(encoding="utf-8").split("\n\n## 独立核验")[0]
    mp.write_text(md+"\n\n## 独立核验\n\n"+note+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k not in ('account_audits','band_audits')},ensure_ascii=False,indent=2))
    print(note,flush=True)


if __name__=="__main__": validate()
