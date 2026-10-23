# -*- coding: utf-8 -*-
"""从导出的交易、报价独立重算逐日资金，不调用回测引擎的账户函数。"""
import argparse
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd


def validate(output: Path):
    manifest=json.loads((output/"cache/manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"]==3,"上涨研究使用独立版本3缓存"
    config=json.loads((output/"run_config.json").read_text(encoding="utf-8"))
    scenarios={s["name"]:s for s in config["scenarios"]}
    con=duckdb.connect(); con.execute("SET threads=2"); con.execute("SET memory_limit='4GB'")
    paths=[str(p) for p in sorted((output/"cache").glob("panel_*.parquet"))]
    con.execute("CREATE TABLE prices AS SELECT htsc_code,cast(date AS TIMESTAMP) date,d_close*adj price FROM read_parquet(?)",[paths])
    audits=[]
    for name in ["same_close_quote_net","same_close_net","next_10_net","next_10_cap5","next_10_skip5up"]:
        print("Verifying account:",name,flush=True)
        cfg=scenarios[name]
        trades=pd.read_parquet(output/name/"trades.parquet")
        assert trades.signal_return.between(.05-1e-10,.07+1e-10).all(),"上涨信号范围错误"
        daily=pd.read_parquet(output/name/"daily_nav.parquet")
        opened=json.loads((output/name/"open_positions.json").read_text(encoding="utf-8"))
        entry=pd.to_datetime(trades.entry_date); exit_=pd.to_datetime(trades.exit_date)
        bf=.0003+np.where(entry<pd.Timestamp("2022-04-29"),.00002,.00001)
        sf=.0003+np.where(exit_<pd.Timestamp("2022-04-29"),.00002,.00001)+np.where(exit_<pd.Timestamp("2023-08-28"),.001,.0005)
        gross=trades.exit_raw*trades.exit_adj/(trades.entry_raw*trades.entry_adj)
        formula=gross*(1-cfg["slippage"])/(1+cfg["slippage"])*(1-sf)/(1+bf)-1
        formula_error=float(np.max(np.abs(formula-trades.net_return)))
        assert formula_error<1e-12
        if cfg["exit_mode"]=="next_10":
            assert (exit_>entry).all(),"T+1违规"
        flows=pd.concat([pd.DataFrame(dict(date=entry,flow=-trades.entry_cost)),pd.DataFrame(dict(date=exit_,flow=trades.exit_received)),
            pd.DataFrame([dict(date=pd.Timestamp(p["entry_date"]),flow=-p["cost"]) for p in opened])],ignore_index=True)
        daily["date"]=pd.to_datetime(daily.date)
        cash=1+flows.groupby("date").flow.sum().reindex(daily.date,fill_value=0).cumsum()
        cash_error=float(np.max(np.abs(cash.to_numpy()-daily.cash.to_numpy())))
        scale=np.maximum(1.,daily.nav.to_numpy())
        relative_cash_error=float(np.max(np.abs(cash.to_numpy()-daily.cash.to_numpy())/scale))
        assert relative_cash_error<1e-10
        holdings=pd.DataFrame(dict(code=trades.code,entry=entry,exit=exit_,
            units=trades.entry_cost/(1+bf)/(trades.entry_raw*trades.entry_adj*(1+cfg["slippage"])) ))
        if opened:
            pending=pd.DataFrame([dict(code=p["code"],entry=pd.Timestamp(p["entry_date"]),
                exit=daily.date.iloc[-1]+pd.Timedelta(days=1),units=p["units"]) for p in opened])
            holdings=pd.concat([holdings,pending],ignore_index=True)
        cal=daily[["date"]]
        dates=cal.date.to_numpy(dtype="datetime64[ns]")
        starts=np.searchsorted(dates,pd.to_datetime(holdings.entry).to_numpy(dtype="datetime64[ns]"))
        ends=np.searchsorted(dates,pd.to_datetime(holdings.exit).to_numpy(dtype="datetime64[ns]"))
        lengths=ends-starts
        if lengths.sum():
            lots=np.repeat(np.arange(len(holdings)),lengths)
            day_indices=np.concatenate([np.arange(s,e) for s,e in zip(starts,ends) if e>s])
            active=holdings.iloc[lots][["code","units"]].reset_index(drop=True)
            active["lot"]=lots; active["date"]=dates[day_indices]
            keys=active[["code","date"]].drop_duplicates()
            con.register("needed_keys",keys)
            quoted=con.execute('''SELECT p.htsc_code code,p.date,p.price FROM prices p
                JOIN needed_keys k ON p.htsc_code=k.code AND p.date=k.date''').df()
            active=active.merge(quoted,on=["code","date"],how="left").sort_values(["lot","date"])
            active["price"]=active.groupby("lot").price.ffill()
            assert active.price.notna().all(),"首日持仓估值缺失"
            values=(active.units*active.price).groupby(active.date).sum()
            marked=values.reindex(cal.date,fill_value=0.).to_numpy()
        else:
            marked=np.zeros(len(cal))
        nav_error=float(np.max(np.abs(marked+cash.to_numpy()-daily.nav.to_numpy())))
        relative_nav_error=float(np.max(np.abs(marked+cash.to_numpy()-daily.nav.to_numpy())/scale))
        assert relative_nav_error<1e-10,(name,nav_error,relative_nav_error)
        audits.append(dict(scenario=name,trades=len(trades),max_return_formula_error=formula_error,
                          max_daily_cash_error=cash_error,max_daily_nav_error=nav_error,
                          max_scaled_cash_error=relative_cash_error,max_scaled_nav_error=relative_nav_error))
        print("Passed:",name,"NAV max error",nav_error,flush=True)
    # 将100笔随机交易直接回到生产分钟文件，防止缓存列/日期错位。
    sample=pd.read_parquet(output/"next_10_net/trades.parquet").sample(100,random_state=20260929)
    maximum_price_error=0.
    print("Checking 200 original minute prices",flush=True)
    for row in sample.itertuples(index=False):
        for date,clock,field,price in [(row.entry_date,"10:01:00","open",row.entry_raw),(row.exit_date,"10:00:00","close",row.exit_raw)]:
            date=pd.Timestamp(date)
            path=Path("D:/database/stock_basic_data_mins")/f"year={date.year:04d}"/f"month={date.month:02d}"/f"day={date.day:02d}"/"merged.parquet"
            actual=con.execute(f"SELECT {field} FROM read_parquet(?) WHERE htsc_code=? AND cast(time AS TIME)=?::TIME",[str(path),row.code,clock]).fetchall()
            assert len(actual)==1
            maximum_price_error=max(maximum_price_error,abs(actual[0][0]-price))
    assert maximum_price_error<1e-12
    # 对除权日信号参考价，与现有adj_factor_daily产品独立核对。
    panel_glob=(output/"cache/panel_*.parquet").as_posix().replace("'","''")
    con.execute(f"CREATE VIEW all_panel AS SELECT * FROM read_parquet('{panel_glob}')")
    # 纯价格事件研究单独导出；缺失下一交易日结果不冒充真实一日持有。
    events=con.execute('''WITH calendar AS (
        SELECT date,lead(date) OVER (ORDER BY date) next_date FROM (SELECT DISTINCT date FROM all_panel)
    ) SELECT p.date,p.htsc_code,p.b_open,p.adj,p.e_close,p.e_volume,p.signal_return,
        n.s_close nprice,n.adj nadj,n.s_volume nvolume,
        p.e_close/p.b_open-1 same_return,n.s_close*n.adj/(p.b_open*p.adj)-1 next_return
        FROM all_panel p JOIN calendar c USING(date)
        LEFT JOIN all_panel n ON n.htsc_code=p.htsc_code AND n.date=c.next_date
        WHERE p.signal_return BETWEEN .0499999999 AND .0700000001 AND p.s_volume>0
        AND p.b_volume>0 AND c.next_date IS NOT NULL''').df()
    events.to_parquet(output/"independent_event_study.parquet",index=False)
    print("Checking ex-right reference prices against existing adjustment product",flush=True)
    con.execute('''CREATE TABLE actions AS SELECT htsc_code,date,prev_date,prev_ref,adj,prev_adj
        FROM all_panel WHERE abs(adj/prev_adj-1)>1e-8''')
    con.execute('''CREATE TABLE action_keys AS SELECT htsc_code,date FROM actions
        UNION SELECT htsc_code,prev_date date FROM actions''')
    con.execute('''CREATE TABLE selected_adj AS SELECT a.htsc_code,a.time date,a.adj_factor
        FROM read_parquet('D:/database/stock_adj_daily/adj_factor_daily/year=*/month=*/merged.parquet') a
        JOIN action_keys k ON a.htsc_code=k.htsc_code AND a.time=k.date''')
    con.execute('''CREATE TABLE selected_daily AS SELECT d.htsc_code,cast(d.time AS DATE) date,d.close
        FROM read_parquet('D:/database/stock_basic_data_daily/year=*/month=*/merged.parquet') d
        JOIN action_keys k ON d.htsc_code=k.htsc_code AND cast(d.time AS DATE)=k.date''')
    adjustments=con.execute('''SELECT p.htsc_code,p.date,p.prev_date,p.prev_ref,p.adj,p.prev_adj,
        d.close*a0.adj_factor/a1.adj_factor independent_ref
        FROM actions p
        JOIN selected_daily d ON d.htsc_code=p.htsc_code AND d.date=p.prev_date
        JOIN selected_adj a0 ON a0.htsc_code=p.htsc_code AND a0.date=p.prev_date
        JOIN selected_adj a1 ON a1.htsc_code=p.htsc_code AND a1.date=p.date
        ''').df()
    adjustment_relative_error=float(((adjustments.prev_ref-adjustments.independent_ref).abs()/adjustments.independent_ref).max())
    adjustments["relative_error"]=(adjustments.prev_ref-adjustments.independent_ref).abs()/adjustments.independent_ref
    adjustments.to_parquet(output/"adjustment_reference_audit.parquet",index=False)
    if adjustment_relative_error>=1e-8:
        print(adjustments.nlargest(15,"relative_error").to_string(index=False),flush=True)
    assert adjustment_relative_error<1e-8
    result=dict(account_audits=audits,raw_minute_trades_checked=100,raw_minute_prices_checked=200,
        max_raw_price_error=maximum_price_error,ex_right_rows_checked=len(adjustments),
        max_adjustment_reference_relative_error=adjustment_relative_error,
        independent_event_study_rows=len(events),missing_next_day_outcomes=int(events.next_return.isna().sum()),
        cache_version=manifest["version"])
    # 年化曲线末值必须与全期年化指标一致；首年不显示短样本外推。
    curves=pd.read_parquet(output/"annualized_curve.parquet")
    summary=pd.read_csv(output/"summary.csv").set_index("scenario")
    for name,g in curves.groupby("scenario"):
        expected=float(summary.loc[name,"annual_return"])
        assert np.isclose(g.expanding_cagr.iloc[-1],expected,rtol=1e-12,atol=1e-12)
        first_year=(pd.to_datetime(g.date)-pd.Timestamp(g.date.iloc[0])).dt.days.add(1)<365.25
        assert g.loc[first_year,"expanding_cagr"].isna().all()
    result["annualized_curve_checks_passed"]=True
    (output/"validation.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    # 附加验收结果，重复运行保持幂等；不触碰生产数据。
    maximum_nav_error=max(a["max_scaled_nav_error"] for a in audits)
    verification=(f"独立重建5种情景的全部逐日现金与资产，按账户规模归一后的最大误差{maximum_nav_error:.3g}；"
        f"随机100笔回源核对200个分钟价格完全一致；{len(adjustments):,}条除权参考价与既有复权产品对照，"
        f"最大相对误差{adjustment_relative_error:.3g}。复权生效日沿用上次已经核验的约定，"
        "本报告使用上涨策略独立缓存版本3。逐笔平均与每日组合收益权重不同：候选很多的日期在逐笔平均中占更大权重，"
        "不能将逐笔平均直接按交易日复利。")
    htmlpath=output/"report.html"; html=htmlpath.read_text(encoding="utf-8")
    marker="<!-- independent-verification -->"
    if marker in html:
        html=html.split(marker)[0]+"</body></html>"
    html=html.replace("</html>",marker+"<h2>独立核验与修复记录</h2><p>"+verification+"</p></html>")
    htmlpath.write_text(html,encoding="utf-8")
    mdpath=output/"report.md"; md=mdpath.read_text(encoding="utf-8").split("\n\n## 独立核验与修复记录")[0]
    mdpath.write_text(md+"\n\n## 独立核验与修复记录\n\n"+verification+"\n",encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output-dir",type=Path,default=Path(__file__).resolve().parents[2]/"outputs/tenam_rise_research_20260929")
    validate(parser.parse_args().output_dir)
