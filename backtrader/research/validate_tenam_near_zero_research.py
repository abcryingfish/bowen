# -*- coding: utf-8 -*-
"""独立验证零成本账户；按证券份额变动重建全部逐日净值，不调用账户引擎。"""
from pathlib import Path
import hashlib
import json

import duckdb
import numpy as np
import pandas as pd


OUTPUT=Path(__file__).resolve().parents[2]/"outputs/tenam_near_zero_research_20260929"


def validate(output=OUTPUT):
    cfg=json.loads((output/"run_config.json").read_text(encoding="utf-8"))
    manifest=json.loads((output/"cache/manifest.json").read_text(encoding="utf-8"))
    results=json.loads((output/"results.json").read_text(encoding="utf-8"))
    assert manifest["version"]==4 and cfg["zero_in_both"]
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
        path=(output/name/"trades/year=*/month=*/merged.parquet").as_posix().replace("'","''")
        con.execute(f"CREATE OR REPLACE VIEW t AS SELECT * FROM read_parquet('{path}')")
        fact=con.execute("""SELECT count(*) n,max(abs(fees)) max_fee,
            max(abs(net_return-(exit_raw*exit_adj/(entry_raw*entry_adj)-1))) return_error,
            count(*) FILTER(WHERE signal_return<? OR signal_return>? OR signal_return IS NULL) out_of_band,
            min(holding_sessions) min_holding_sessions FROM t""",[setting["lower"]-1e-10,setting["upper"]+1e-10]).df().iloc[0]
        assert fact.max_fee==0. and fact.return_error<1e-10 and fact.out_of_band==0
        if setting["exit_mode"]=="next_10": assert fact.min_holding_sessions>=1
        bad_index=con.execute("""SELECT count(*) FROM t JOIN calendar e ON e.i=t.entry_index
            JOIN calendar x ON x.i=t.exit_index WHERE e.date<>t.entry_date OR x.date<>t.exit_date""").fetchone()[0]
        assert bad_index==0
        daily=pd.read_parquet(output/name/"daily_nav.parquet")
        pd.testing.assert_series_equal(pd.to_datetime(daily.date).reset_index(drop=True),calendar.date.reset_index(drop=True),check_names=False)
        opened=json.loads((output/name/"open_positions.json").read_text(encoding="utf-8"))
        pending=pd.DataFrame([dict(code=p["code"],entry_index=p["entry_index"],entry_cost=p["cost"],units=p["units"]) for p in opened],columns=["code","entry_index","entry_cost","units"]).astype(dict(code="string",entry_index="int64",entry_cost="float64",units="float64"))
        con.register("pending",pending)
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
        for p in opened: expected_last[code_map[p["code"]]]=p["units"]
        assert np.allclose(units[-1],expected_last,rtol=1e-9,atol=1e-11)
        del units
        scale=np.maximum(1.,daily.nav.to_numpy())
        cash_error=float(np.max(np.abs(cash-daily.cash.to_numpy())/scale))
        nav_error=float(np.max(np.abs(cash+valued-daily.nav.to_numpy())/scale))
        assert cash_error<1e-9 and nav_error<1e-9,(name,cash_error,nav_error)
        audits.append(dict(scenario=name,trades=int(fact.n),max_scaled_cash_error=cash_error,
            max_scaled_nav_error=nav_error,max_trade_return_error=float(fact.return_error),
            zero_fees_confirmed=True,band_boundaries_confirmed=True,open_positions=len(opened)))
        sample=con.execute("""SELECT code,entry_date,exit_date,entry_raw,exit_raw
            FROM t ORDER BY hash(code,entry_date,exit_date) LIMIT 25""").df()
        sample["exit_clock"]="15:00:00" if setting["exit_mode"]=="same_close" else "10:00:00"
        samples.append(sample)
        print("Passed:",name,"NAV error",nav_error,flush=True)
    max_raw_error=0.
    for row in pd.concat(samples,ignore_index=True).itertuples(index=False):
        for date,clock,field,price in [(row.entry_date,"10:01:00","open",row.entry_raw),(row.exit_date,row.exit_clock,"close",row.exit_raw)]:
            date=pd.Timestamp(date)
            path=Path("D:/database/stock_basic_data_mins")/f"year={date.year}"/f"month={date.month:02d}"/f"day={date.day:02d}"/"merged.parquet"
            vals=con.execute(f"SELECT {field} FROM read_parquet(?) WHERE htsc_code=? AND cast(time AS TIME)=?::TIME",[str(path),row.code,clock]).fetchall()
            assert len(vals)==1
            max_raw_error=max(max_raw_error,min(abs(v[0]-price) for v in vals))
    assert max_raw_error<1e-12
    # 检查全部信号区间和0%重叠，防止将两个账户变成隐含互斥分组。
    overlaps={}
    for band in ["down3_0","up0_3"]:
        path=(output/"signals"/f"band={band}/year=*/month=*/merged.parquet").as_posix().replace("'","''")
        n,z=con.execute(f"SELECT count(*),count(*) FILTER(WHERE abs(signal_return)<=1e-10) FROM read_parquet('{path}')").fetchone()
        assert n==results["bands"][band]["signals"]
        overlaps[band]=z
    assert overlaps["down3_0"]==overlaps["up0_3"]
    curves=pd.read_parquet(output/"annualized_curve.parquet")
    summary=pd.read_csv(output/"summary.csv").set_index("scenario")
    for name,g in curves.groupby("scenario"):
        assert np.isclose(g.expanding_cagr.iloc[-1],summary.loc[name,"annual_return"],rtol=1e-12,atol=1e-12)
        early=(pd.to_datetime(g.date)-pd.Timestamp(g.date.iloc[0])).dt.days.add(1)<365.25
        assert g.loc[early,"expanding_cagr"].isna().all()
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
    result=dict(account_audits=audits,raw_minute_trades_checked=100,raw_prices_checked=200,max_raw_price_error=max_raw_error,
        zero_return_overlap=overlaps["down3_0"],adjustment_rows_checked=adj[0],max_adjustment_relative_error=adj[1],
        annualized_curve_checks_passed=True,prior_results_unchanged=True)
    (output/"validation.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    note=(f"独立从{sum(a['trades'] for a in audits):,}笔交易重建四个账户全部逐日证券份额、现金和净值；"
          f"最大归一误差{max(a['max_scaled_nav_error'] for a in audits):.3g}。抽查200个原始分钟价格完全一致；"
          f"核对{adj[0]:,}条除权参考价；恰好0%的{overlaps['down3_0']:,}条信号同时进入两组；原研究文件指纹未变。")
    hp=output/"report.html";html=hp.read_text(encoding="utf-8")
    marker="<!-- independent-validation -->"
    html=html.split(marker)[0].removesuffix("</body></html>")
    hp.write_text(html+marker+"<h2>独立核验</h2><p>"+note+"</p></body></html>",encoding="utf-8")
    mp=output/"report.md";md=mp.read_text(encoding="utf-8").split("\n\n## 独立核验")[0]
    mp.write_text(md+"\n\n## 独立核验\n\n"+note+"\n",encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__": validate()
