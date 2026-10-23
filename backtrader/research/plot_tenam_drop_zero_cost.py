# -*- coding: utf-8 -*-
"""展示已经落盘的下跌策略零成本曲线；不改回测逻辑或原结果。"""
from pathlib import Path
import base64
import hashlib
import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "outputs/tenam_drop_research_20260929"


def main():
    config=json.loads((OUTPUT/"run_config.json").read_text(encoding="utf-8"))
    configs={s["name"]:s for s in config["scenarios"]}
    summary=pd.read_csv(OUTPUT/"summary.csv").set_index("scenario")
    items=[("same_close_gross","same_close_net","收盘卖出·考虑卖不掉（T+0理论）","#d78225"),
           ("next_10_gross","next_10_net","次日10点卖出","#276bb0"),
           ("same_close_quote_gross","same_close_quote_net","收盘理想成交·忽略卖出受阻","#24936e")]
    plt.rcParams["font.sans-serif"]=["Microsoft YaHei","SimHei","DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"]=False
    fig,axes=plt.subplots(2,1,figsize=(12,7.7),sharex=True,gridspec_kw={"height_ratios":[1.3,1]})
    curves=[];metrics=[];checks=[]
    for name,net_name,label,color in items:
        setting=configs[name]
        assert setting["costs"] is False and setting["slippage"]==0.
        assert setting["enforce_exit_liquidity"] == ("quote" not in name)
        frame=pd.read_parquet(OUTPUT/name/"daily_nav.parquet")
        frame["date"]=pd.to_datetime(frame.date)
        trades=pd.read_parquet(OUTPUT/name/"trades.parquet")
        net_trades=pd.read_parquet(OUTPUT/net_name/"trades.parquet")
        opened=json.loads((OUTPUT/name/"open_positions.json").read_text(encoding="utf-8"))
        assert (trades.fees==0.).all()
        assert summary.loc[name,"fees_in_initial_nav"]==0.
        assert summary.loc[name,"slippage_in_initial_nav"]==0.
        assert np.allclose(trades.net_return,trades.gross_return,rtol=1e-12,atol=1e-12)
        # 和已经独立验收的含费情景比较：只有费用不同，成交日期/原价一致。
        compare=["code","entry_date","exit_date","entry_raw","exit_raw","entry_adj","exit_adj"]
        pd.testing.assert_frame_equal(trades[compare],net_trades[compare])
        flows=pd.concat([pd.DataFrame(dict(date=pd.to_datetime(trades.entry_date),flow=-trades.entry_cost)),
            pd.DataFrame(dict(date=pd.to_datetime(trades.exit_date),flow=trades.exit_received)),
            pd.DataFrame([dict(date=pd.Timestamp(p["entry_date"]),flow=-p["cost"]) for p in opened])],ignore_index=True)
        independent_cash=1.+flows.groupby("date").flow.sum().reindex(frame.date,fill_value=0.).cumsum()
        cash_error=float(np.max(np.abs(independent_cash.to_numpy()-frame.cash.to_numpy())))
        assert cash_error<1e-10
        end_nav=float(frame.nav.iloc[-1])
        open_value=sum(p["units"]*p["mark"] for p in opened)
        assert np.isclose(end_nav,frame.cash.iloc[-1]+open_value,rtol=1e-12,atol=1e-12)
        days=(frame.date-frame.date.iloc[0]).dt.days+1
        annualized=np.expm1(np.log(frame.nav)/(days/365.25)).where(days>=365.25)
        cagr=float(annualized.iloc[-1])
        assert np.isclose(cagr,summary.loc[name,"annual_return"],rtol=1e-12,atol=1e-12)
        axes[0].plot(frame.date,frame.nav,color=color,linewidth=1.6,
                     label=f"{label}  |  年化 {cagr:.2%}",linestyle="--" if "quote" in name else "-")
        axes[1].plot(frame.date,annualized,color=color,linewidth=1.6,linestyle="--" if "quote" in name else "-")
        curves.append(pd.DataFrame(dict(date=frame.date,scenario=name,nav=frame.nav,expanding_cagr=annualized)))
        metrics.append(dict(scenario=name,label=label,annual_return=cagr,total_return=end_nav-1,
            max_drawdown=float(summary.loc[name,"max_drawdown"]),final_nav=end_nav,
            completed_trades=len(trades),open_positions=len(opened),start=str(frame.date.iloc[0].date()),end=str(frame.date.iloc[-1].date())))
        checks.append(dict(scenario=name,costs=False,slippage=0.,trade_fees_total=float(trades.fees.sum()),
            max_daily_cash_error=cash_error,same_execution_as_verified_net_scenario=True,
            annualized_curve_endpoint_verified=True,open_positions=len(opened),open_value=open_value))
    axes[0].set_yscale("log")
    axes[0].set_ylabel("净值（起点1，对数坐标）")
    axes[0].legend(loc="best",fontsize=10)
    axes[0].set_title("每天10点买入跌幅 −7%～−5% 的股票：零成本收益曲线\n佣金0 · 印花税0 · 过户费0 · 滑点0",fontsize=13,pad=12)
    axes[1].set_ylabel("自2019年起累计年化收益率")
    axes[1].yaxis.set_major_formatter(PercentFormatter(xmax=1.))
    axes[1].set_title("累计年化曲线：满一年后显示，末值为全期年化",fontsize=10)
    axes[1].axhline(0,color="#888888",linewidth=.8)
    axes[1].set_xlabel(f"{metrics[0]['start']}—{metrics[0]['end']}；10:01买入，实线保留卖出受阻处理；虚线为理想收盘成交")
    for ax in axes: ax.grid(alpha=.2)
    fig.tight_layout();fig.savefig(OUTPUT/"zero_cost_return_curve.png",dpi=170);plt.close(fig)
    pd.concat(curves,ignore_index=True).to_parquet(OUTPUT/"zero_cost_curves.parquet",index=False)
    table=pd.DataFrame(metrics)
    table.to_csv(OUTPUT/"zero_cost_summary.csv",index=False,encoding="utf-8-sig")
    visible=table[["label","annual_return","total_return","max_drawdown","final_nav"]].copy()
    for col in ["annual_return","total_return","max_drawdown"]:
        visible[col]=visible[col].map(lambda v:f"{v:.2%}")
    visible["final_nav"]=visible.final_nav.map(lambda v:f"{v:.6f}")
    visible.columns=["退出方式","年化收益","累计收益","最大回撤","期末净值"]
    image=base64.b64encode((OUTPUT/"zero_cost_return_curve.png").read_bytes()).decode("ascii")
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>跌幅5%—7%买入：零成本收益曲线</title>
    <style>body{{max-width:1150px;margin:30px auto;padding:0 20px;font:16px/1.7 "Microsoft YaHei",sans-serif;color:#203047}}img{{width:100%}}table{{width:100%;border-collapse:collapse}}td,th{{padding:10px;border-bottom:1px solid #ddd;text-align:right}}</style></head><body>
    <h1>10点买入跌幅−7%～−5%：零成本曲线</h1>
    <p>区间{metrics[0]['start']}至{metrics[0]['end']}。10点筛选，10:01买入全部候选，可用现金等权；最后新开仓日2026-09-23。</p>
    <p><strong>佣金、印花税、过户费、滑点全部设为0。</strong>实线保留缺行情、无成交或疑似跌停时延期卖出的原成交约束；绿色虚线假设有收盘价就能卖出。两种当天收盘退出均为T+0理论对照。</p>
    {visible.to_html(index=False,border=0)}<img src="data:image/png;base64,{image}" alt="零成本净值及累计年化曲线">
    <p>上下分别是净值、累计年化收益率，后者从满一年开始显示，不是各自然年收益。成交约束情景期末各有8笔未平仓，按最后可得价格估值。历史退市样本缺失、历史ST/盘口代理、未计整手和容量等限制沿用原研究。</p>
    <p>已核验费用为0、所有成交日期及原价与已验收含费情景一致、逐日现金账本闭合、累计年化末值正确。本页只读取原回测结果，没有修改交易逻辑或原报告。</p></body></html>'''
    (OUTPUT/"zero_cost_report.html").write_text(html,encoding="utf-8")
    (OUTPUT/"zero_cost_validation.json").write_text(json.dumps(dict(checks=checks,
        source_config_sha256=hashlib.sha256((OUTPUT/"run_config.json").read_bytes()).hexdigest()),ensure_ascii=False,indent=2),encoding="utf-8")
    print(table.to_string(index=False));print(json.dumps(checks,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
