"""将 LinUCB 结果导出为结果展示/组合结果页面使用的标准文件。"""
from __future__ import annotations
import json
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
RL = ROOT / "outputs/sector_peak_valley_ml/rl_bandit_v1"
SUMMARY = Path(r"D:/database/total_record")
POSITIONS = Path(r"D:/database/bs_dialy")

def export(seed: int = 42, run_tag: str = "sector881_bandit_seed42") -> dict:
    daily = pd.read_parquet(RL / f"daily_seed_{seed}.parquet")
    trades = pd.read_parquet(RL / f"trade_daily_seed_{seed}.parquet")
    if "execution_price" not in trades:
        raise ValueError("交易明细缺少 execution_price，拒绝导出")
    SUMMARY.mkdir(parents=True, exist_ok=True); POSITIONS.mkdir(parents=True, exist_ok=True)
    qty: dict[str, float] = {}; cost: dict[str, float] = {}
    pos_rows = []; order_rows = []
    for date, day in trades.groupby("time", sort=True):
        day = day.sort_values("htsc_code")
        nav = float(day["portfolio_value_after"].iloc[0])
        cash_ratio = float(day["cash_after_ratio"].iloc[0]); cash = nav * cash_ratio
        for r in day.itertuples(index=False):
            code = str(r.htsc_code); q = float(r.buy_quantity or 0) - float(r.sell_quantity or 0)
            px = float(r.execution_price); old = qty.get(code, 0.0); new = max(0.0, old + q)
            if q > 0: cost[code] = cost.get(code, 0.0) + q * px
            elif q < 0: cost[code] = max(0.0, cost.get(code, 0.0) + q * px)
            qty[code] = new
            if abs(q) > 1e-12:
                order_rows.append({"date": str(date), "code": code, "signal": "LINUCB_TARGET_WEIGHT", "status":"Completed", "side":"BUY" if q>0 else "SELL", "created_size":abs(q), "executed_size":abs(q), "executed_price":px, "executed_value":abs(q)*px, "commission":float(r.commission), "target_value":float(r.target_weight)*nav, "position_after":new, "cash_after":cash, "portfolio_value_after":nav})
            if new > 1e-12:
                market = new * px; basis = cost.get(code, 0.0); pos_rows.append({"date":str(date),"code":code,"position_size":new,"position_price":basis/new if new else px,"close":px,"market_value":market,"unrealized_pnl":market-basis,"cash_value":cash,"portfolio_value":nav,"positions_value":nav-cash,"cost_basis":basis,"unrealized_return_pct":(market/basis-1 if basis else 0),"weight_pct":market/nav*100 if nav else 0,"daily_pnl":0.0,"daily_pnl_pct":0.0,"contribution_pct":0.0,"run_tag":run_tag})
    pd.DataFrame(pos_rows).to_parquet(POSITIONS / f"position_log_{run_tag}.parquet", index=False)
    pd.DataFrame(order_rows).to_parquet(POSITIONS / f"order_log_{run_tag}.parquet", index=False)
    test = daily[daily.phase.eq("test")]
    final_nav = float(daily.nav.iloc[-1]); initial = 1.0
    summary = {"回测名称":"881板块轮动 LinUCB", "回测开始日期":str(daily.time.iloc[0]), "回测结束日期":str(daily.time.iloc[-1]), "初始资金":10_000_000.0, "策略最终总资产（扣手续费）":initial*final_nav*10_000_000, "累计收益率（扣手续费）":f"{(final_nav-1)*100:.2f}%", "总手续费":float(trades.commission.sum()), "总交易次数":float(len(order_rows)), "测试期交易次数":int((trades.time.isin(test.time)&(trades.action!="hold")).sum()), "execution":"T日收盘信号并按T日收盘价成交，滑点0，手续费万三", "run_tag":run_tag}
    (SUMMARY / f"summary_{run_tag}.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    return summary

if __name__ == "__main__":
    print(json.dumps(export(), ensure_ascii=False, indent=2))
