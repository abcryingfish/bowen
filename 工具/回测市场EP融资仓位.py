#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""冻结E/P信号的融资场景估算：固定授信、实际余额计息、自有净资产绩效。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

LABELS = {'full': '全仓', 'fixed76': '固定目标76%', 'linear': '原始线性',
          'smooth20': '20日平滑线性', 'sine': '原始正弦', 'sine20': '20日平滑正弦'}


def finance_simulate(frame: pd.DataFrame, key: str, initial_equity: float = 10_000_000.,
                     credit_limit: float = 10_000_000., annual_interest: float = .04,
                     cost: float = .001) -> pd.DataFrame:
    """信号已滞后；月初结息，期末未付息作为负债扣除。指标不包含未用额度。"""
    if initial_equity <= 0 or credit_limit < 0 or annual_interest < 0 or not 0 <= cost < 1:
        raise ValueError('无效资金、利率或费率')
    cash, stock, debt, interest_due = initial_equity, 0., 0., 0.
    last_target, previous_equity = None, initial_equity
    interest_total, paid_total, fee_total = 0., 0., 0.
    records = []
    for row in frame.itertuples(index=False):
        target = float(getattr(row, key))
        if not np.isfinite(target) or not .5 <= target <= 1:
            raise ValueError('目标不在50%至100%之间或缺失')
        elapsed = (row.time - row.previous_day).days
        if elapsed <= 0 or not all(np.isfinite(x) and x > -1 for x in [row.overnight_return, row.intraday_return]):
            raise ValueError('无效日历或行情收益')
        stock *= 1 + row.overnight_return
        # 前次收盘本金承担到本次开盘的自然日利息，含周末节假日；未付利息不重复计息。
        interest = debt * annual_interest * elapsed / 365.
        interest_due += interest
        interest_total += interest
        equity_open = stock + cash - debt - interest_due
        if equity_open <= 0:
            raise ValueError(f'{key} 在 {row.time} 开盘净资产非正，不能继续正常融资回测')
        ratio_open = (stock + cash) / (debt + interest_due) if debt + interest_due > 1e-9 else np.nan
        position_before = stock / (equity_open + credit_limit)
        changed = last_target is None or abs(target - last_target) > 1e-8
        rebalance_drift = key == 'fixed76' and abs(position_before - target) >= .02 - 1e-10
        # 月初第一个交易日支付全部应付利息；先记现金应付款，随后净额融资/还款。
        interest_paid = 0.
        if row.time.to_period('M') != row.previous_day.to_period('M'):
            interest_paid = interest_due
            cash -= interest_paid
            interest_due = 0.
            paid_total += interest_paid
        equity_before_trade = stock + cash - debt - interest_due
        delta, fee, reason = 0., 0., ''
        if changed or rebalance_drift:
            # S_new = target * (E_after_cost + fixed_credit_limit).
            gap = target * (equity_before_trade + credit_limit) - stock
            delta = gap / (1 + target * cost if gap >= 0 else 1 - target * cost)
            reason = 'initial' if last_target is None else ('target_change' if changed else 'fixed_drift')
            last_target = target
        elif cash < -(credit_limit - debt) - 1e-8:
            # 授信已用完，卖出足够股票支付月度利息和该卖单费用。
            delta = -(-cash - (credit_limit - debt)) / (1 - cost)
            reason = 'interest_payment'
        fee = abs(delta) * cost
        stock += delta
        cash -= delta + fee
        fee_total += fee
        draw, repay = 0., 0.
        if cash < 0:
            draw = -cash
            debt += draw
            cash = 0.
        else:
            repay = min(cash, debt)
            debt -= repay
            cash -= repay
        tolerance = max(initial_equity, credit_limit) * 1e-9
        if stock < -tolerance or cash < -tolerance or debt < -tolerance or debt > credit_limit + tolerance:
            raise ValueError(f'{key} 在{row.time}融资额度或资产约束失败')
        equity_after_trade = stock + cash - debt - interest_due
        if not np.isclose(equity_after_trade, equity_open-fee, rtol=1e-10, atol=1e-5):
            raise ValueError('买卖、融资、还款或付息记账不守恒')
        position = stock / (equity_after_trade + credit_limit)
        equity_exposure = stock / equity_after_trade
        debt_open = debt
        stock *= 1 + row.intraday_return
        equity_close = stock + cash - debt - interest_due
        if equity_close <= 0:
            raise ValueError(f'{key} 在 {row.time} 收盘净资产非正，无法继续')
        ratio_close = (stock + cash) / (debt + interest_due) if debt + interest_due > 1e-9 else np.nan
        records.append(dict(time=row.time, target=target, position=position, equity_exposure=equity_exposure,
            equity_open=equity_open, equity_after_trade=equity_after_trade, equity=equity_close,
            nav=equity_close/initial_equity, daily_return=equity_close/previous_equity-1,
            stock=stock, cash=cash, debt=debt, debt_open=debt_open, accrued_interest=interest_due,
            interest=interest, interest_paid=interest_paid, interest_total=interest_total,
            interest_paid_total=paid_total, fee=fee, fee_total=fee_total, trade_value=delta,
            traded=int(abs(delta) > tolerance), trade_reason=reason if abs(delta) > tolerance else '',
            debt_draw=draw, debt_repay=repay, maintenance_ratio_open=ratio_open,
            maintenance_ratio_close=ratio_close))
        previous_equity = equity_close
    return pd.DataFrame(records)


def finance_metrics(curve: pd.DataFrame, initial_equity: float, baseline: pd.Timestamp) -> dict:
    nav = curve.nav.to_numpy()
    maxdd = np.min(nav / np.maximum.accumulate(np.r_[1.,nav])[1:] - 1)
    years = (curve.time.iloc[-1] - baseline).days / 365.25
    ratios = curve[['maintenance_ratio_open','maintenance_ratio_close']]
    return dict(cumulative_return=float(nav[-1]-1), annualized_return=float(nav[-1]**(1/years)-1),
        max_drawdown=float(maxdd), trades=int(curve.traded.sum()),
        initial_trades=int((curve.trade_reason=='initial').sum()),
        interest_payment_trades=int((curve.trade_reason=='interest_payment').sum()),
        average_position=float(curve.position.mean()), average_equity_exposure=float(curve.equity_exposure.mean()),
        average_debt=float(curve.debt.mean()), max_debt=float(curve.debt.max()),
        final_equity=float(curve.equity.iloc[-1]), profit=float(curve.equity.iloc[-1]-initial_equity),
        total_interest=float(curve.interest_total.iloc[-1]), total_fees=float(curve.fee_total.iloc[-1]),
        minimum_maintenance_ratio=float(ratios.min().min()),
        below_130pct_days=int(ratios.lt(1.3).any(axis=1).sum()),
        final_debt=float(curve.debt.iloc[-1]), unpaid_interest=float(curve.accrued_interest.iloc[-1]))


def render(curves: dict[str,pd.DataFrame], summary: pd.DataFrame, output: Path, baseline: pd.Timestamp,
           rate: float, cost: float) -> None:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    colors = dict(full='#64748b',fixed76='#9333ea',linear='#2563eb',smooth20='#d97706',sine='#dc2626',sine20='#0891b2')
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei','SimHei','DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    titles = ['自有净资产累计收益（已扣利息及费用）', '实际仓位：股票 /（净资产＋固定融资额度）', '实际融资余额']
    fig = make_subplots(rows=3,cols=1,shared_xaxes=True,vertical_spacing=.085,
                        row_heights=[.48,.28,.24],subplot_titles=titles)
    static, axes = plt.subplots(3,1,figsize=(16,12),sharex=True,gridspec_kw={'height_ratios':[1.8,1,.85]})
    for key,curve in curves.items():
        dates=[baseline,*curve.time.tolist()]
        returns=np.r_[0.,curve.nav.to_numpy()-1]
        name=f'{LABELS[key]}（成交{int(curve.traded.sum())}次）'
        fig.add_trace(go.Scatter(x=dates,y=returns,name=name,line=dict(color=colors[key]),
            hovertemplate='%{y:.2%}<extra>%{fullData.name}</extra>'),row=1,col=1)
        fig.add_trace(go.Scatter(x=curve.time,y=curve.position,name=LABELS[key]+'仓位',line=dict(color=colors[key]),
            hovertemplate='%{y:.2%}<extra>%{fullData.name}</extra>'),row=2,col=1)
        fig.add_trace(go.Scatter(x=curve.time,y=curve.debt/1e4,name=LABELS[key]+'借款',line=dict(color=colors[key]),
            hovertemplate='%{y:.2f}万元<extra>%{fullData.name}</extra>'),row=3,col=1)
        axes[0].plot(dates,returns,label=name,color=colors[key],lw=1.2)
        axes[1].plot(curve.time,curve.position,color=colors[key],lw=1.)
        axes[2].plot(curve.time,curve.debt/1e4,color=colors[key],lw=1.)
    axes[0].legend(ncol=2,fontsize=9,loc='upper left')
    for i,ax in enumerate(axes):
        ax.set_title(titles[i],loc='left',fontsize=11)
        ax.grid(alpha=.2)
    axes[0].yaxis.set_major_formatter(PercentFormatter(1))
    axes[1].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].set_ylabel('累计收益率')
    axes[1].set_ylabel('实际仓位')
    axes[2].set_ylabel('借款（万元）')
    static.suptitle(f'E/P 融资场景：本金1,000万元＋固定融资额度1,000万元\n融资利率{rate:.1%}｜单边交易成本{cost:.2%}｜自然日计息、月初付息｜初始至多约2倍敞口',fontsize=14)
    static.text(.06,.02,'基于此前不完整沪深样本收益的条件估算；未模拟券商保证金折算、强平、可融资股票限制。利润复投，融资额度不随盈利增加。',fontsize=10,color='#475569')
    static.tight_layout(rect=(0,.04,1,.94))
    static.savefig(output/'融资六方案曲线.png',dpi=160)
    plt.close(static)
    fig.update_layout(title='融资后自有净资产收益、仓位与借款余额',template='plotly_white',height=1100,
                      hovermode='x unified',legend=dict(orientation='h',y=-.09),margin=dict(b=165))
    fig.update_yaxes(tickformat='.0%',row=1,col=1)
    fig.update_yaxes(tickformat='.0%',row=2,col=1)
    fig.update_yaxes(title_text='万元',row=3,col=1)
    table=summary[['label','cumulative_return','annualized_return','max_drawdown','trades','interest_payment_trades',
                   'average_position','average_equity_exposure','final_equity','total_interest','minimum_maintenance_ratio']].copy()
    for col in ['cumulative_return','annualized_return','max_drawdown','average_position','average_equity_exposure','minimum_maintenance_ratio']:
        table[col]=table[col].map(lambda x:f'{x:.2%}' if pd.notna(x) else '无借款')
    for col in ['final_equity','total_interest']:
        table[col]=table[col].map(lambda x:f'{x/1e4:,.2f}')
    table=table.rename(columns=dict(label='方案',cumulative_return='累计收益',annualized_return='年化收益',max_drawdown='最大回撤',
        trades='成交次数含建仓',interest_payment_trades='其中付息卖出',average_position='平均仓位',
        average_equity_exposure='平均自有净资产敞口',final_equity='期末净资产万元',total_interest='累计利息万元',
        minimum_maintenance_ratio='最低维持担保比例'))
    html='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>E/P融资六方案</title><style>body{font:16px Microsoft YaHei,sans-serif;margin:28px}p{line-height:1.7}table{border-collapse:collapse;font-size:13px}td,th{border:1px solid #ccc;padding:8px}</style>'
    html+=f'<h1>E/P融资场景估算</h1><p>2012-01-04至2026-09-14；初始净资产1,000万元，融资额度固定1,000万元；利率{rate:.1%}，交易单边成本{cost:.2%}，现金收益0。利润复投。目标股票市值=目标仓位×（扣费后净资产＋固定额度）。50%/100%在初始时约为1,000万/2,000万元，后续随净资产变化。</p>'
    html+='<p>真实借款余额ACT/365计息（含休息日），月初首个交易日支付；期末未付息计入负债并扣净资产。自有资金优先使用，现金优先还款。满额度且现金不足付息时卖出股票，计入成交次数。目标变化仍为2个百分点，不按融资后的实际成交金额强制最小2%。固定76%在漂移达2个百分点时再平衡；其他策略目标不变不主动再平衡，付息除外。</p>'
    html+='<p>净资产=股票＋现金−借款本金−应付利息；累计收益、回撤及年化均针对自有净资产，未使用的融资额度不是资产。平均仓位=股票/(净资产＋额度)；自有净资产敞口=股票/净资产，均取开盘调仓后样本算术均值。成交次数含首次建仓和付息所需股票买卖，不含纯借款还款。未模拟券商强平，130%仅作敏感性观察线，并非你的实际合同阈值。</p>'
    html+='<p>该估算沿用此前有停牌、复权起点及历史退市覆盖缺陷的市场代理收益，融资会放大偏差。未修复的基础数据不能用于确认真实可交易全A杠杆业绩；不包含券商保证金折算和融资名单限制。曲线与具体值仅用于条件场景比较。</p>'
    html+=table.to_html(index=False)+fig.to_html(full_html=False,include_plotlyjs=True)+'</html>'
    (output/'融资六方案曲线.html').write_text(html,encoding='utf-8')


def main() -> None:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-file',type=Path,default=Path('outputs/market_ep_margin_inputs_20260923/融资场景共同输入.parquet'))
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--interest-rate',type=float,default=.04)
    args=parser.parse_args()
    frame=pd.read_parquet(args.input_file)
    if frame.time.duplicated().any() or not frame.time.is_monotonic_increasing or frame[list(LABELS)].isna().any().any():
        raise ValueError('输入日期/目标验证失败')
    curves={key:finance_simulate(frame,key,annual_interest=args.interest_rate) for key in LABELS}
    summary=pd.DataFrame([dict(strategy=key,label=LABELS[key],**finance_metrics(curve,1e7,frame.previous_day.iloc[0])) for key,curve in curves.items()])
    args.output_dir.mkdir(parents=True,exist_ok=True)
    pd.concat([v.assign(strategy=k) for k,v in curves.items()],ignore_index=True).to_parquet(args.output_dir/'融资逐日账户.parquet',index=False)
    summary.to_json(args.output_dir/'融资汇总.json',orient='records',force_ascii=False,indent=2)
    meta=dict(input_snapshot=str(args.input_file.resolve()),initial_equity=1e7,fixed_credit_limit=1e7,
        annual_interest=args.interest_rate,interest_day_basis=365,cost=.001,cash_interest=0,
        target_basis='post-cost equity + fixed credit limit',interest_settlement='first trading day of each calendar month',
        margin_call_simulated=False,warning='Conditional estimate on incomplete historical equity-return proxy; not executable full-market backtest.')
    (args.output_dir/'融资口径.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    render(curves,summary,args.output_dir,frame.previous_day.iloc[0],args.interest_rate,.001)
    print(summary.to_string(index=False))


if __name__=='__main__':
    main()
