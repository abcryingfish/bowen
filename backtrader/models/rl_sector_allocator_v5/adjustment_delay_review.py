"""固定原信号/份额，比较延后执行；仅作事后研究，不修改原BT交易。"""
import argparse
import numpy as np
import pandas as pd
from .adjustment_effect_review import ROOT, DATA, OUT, MODELS, COMMISSION, SLIPPAGE, read, write, sha, block_interval, max_drawdown

LAGS=(1,3,5)


def execution_cost(sizes, prices):
    sizes,prices=np.asarray(sizes,float),np.asarray(prices,float)
    fills=prices*(1+np.sign(sizes)*SLIPPAGE)
    fees=abs(sizes)*fills*COMMISSION
    return sizes*fills+fees


def paired_paths(base_qty,base_cash,sizes,reference,closes,delay_reference,lag):
    """共同观测时点：原成交前后、逐日收盘、延迟成交前后。"""
    initial=base_cash+base_qty@reference
    now_cash=base_cash-float(execution_cost(sizes,reference).sum())
    later_cash=base_cash-float(execution_cost(sizes,delay_reference).sum())
    now=[initial,now_cash+(base_qty+sizes)@reference]
    later=[initial,initial]
    for step,close in enumerate(closes):
        if step==lag:
            now_mark=now_cash+(base_qty+sizes)@delay_reference
            now.extend([now_mark,now_mark])
            later.extend([base_cash+base_qty@delay_reference,later_cash+(base_qty+sizes)@delay_reference])
        now.append(now_cash+(base_qty+sizes)@close)
        later.append((later_cash+(base_qty+sizes)@close) if step>=lag else (base_cash+base_qty@close))
    return np.asarray(now),np.asarray(later)


def feasibility(base_qty,base_cash,sizes,price,previous,valid):
    """冻结本地账户的基础可执行性；不等同未来RL重新决策或BT完整订单重算。"""
    chosen=abs(sizes)>1e-8
    nav=float(base_cash+base_qty@price)
    cash=base_cash-float(execution_cost(sizes,price).sum())
    quantities=base_qty+sizes
    final_nav=float(cash+quantities@price)
    weights=quantities*price/final_nav
    move=price/previous-1
    reasons=[]
    if np.any(chosen&~valid):reasons.append('untradable')
    if np.any((sizes>1e-8)&(move>.098+1e-12)):reasons.append('up_limit_buy')
    if np.any((sizes<-1e-8)&(move<-.098-1e-12)):reasons.append('down_limit_sell')
    if cash < -1e-5:reasons.append('cash_shortfall')
    if quantities.min() < -1e-7:reasons.append('oversell')
    if weights.sum()>.95+1e-8:reasons.append('exposure_cap')
    if weights.max()>.10+1e-8:reasons.append('sector_cap')
    gross=float(np.dot(abs(sizes),price*(1+np.sign(sizes)*SLIPPAGE)))
    if gross/nav>.20+1e-8:reasons.append('turnover_cap')
    return not reasons,';'.join(reasons)


def run_model(model):
    dest=OUT/model
    original_check=read(dest/'verification.json')
    for path,digest in original_check['source_hashes'].items():assert sha(path)==digest
    with np.load(DATA/'panel.npz') as panel:
        dates,codes,close,opening,valid,trade=[panel[k] for k in ('dates','codes','close','open','valid','trade')]
    di,ci=pd.Index(dates),pd.Index(codes)
    cut=int(di.searchsorted('2026-08-31',side='right')-1)
    mode_open='next_open' in model
    positions=pd.read_parquet(ROOT/'runs'/model/'positions.parquet').set_index('date')
    ledger=pd.read_parquet(ROOT/'runs'/model/'ledger.parquet').set_index('date')
    fills=pd.read_csv(ROOT/'holding_review'/model/'trade_audit.csv')
    source_events=pd.read_parquet(dest/'event_effects.parquet')
    source_events=source_events[source_events.complete].set_index(['order_id','horizon'])
    event_rows,batch_rows=[],[]
    for decision,all_fills in fills[fills.phase.eq('policy')].groupby('decision_date',sort=True):
        ordinary=all_fills[all_fills.policy_size.abs().gt(1e-8)]
        if ordinary.empty:continue
        gi=int(di.get_loc(decision));date=ordinary.date.iloc[0];fi=int(di.get_loc(date))
        state,account=positions.loc[decision],ledger.loc[decision]
        qty=np.array(state.quantities);reference=opening[fi] if mode_open else close[fi]
        risk=np.zeros(len(codes));risk[ci.get_indexer(all_fills.code)]=all_fills.risk_size
        base_qty=qty-risk
        base_cash=account.cash+float(risk@reference)*(1-SLIPPAGE)*(1-COMMISSION)
        base_nav=base_cash+float(base_qty@reference)
        sizes=np.zeros(len(codes));sizes[ci.get_indexer(ordinary.code)]=ordinary.policy_size
        for lag in LAGS:
            li=fi+lag
            if li>cut:continue
            later_reference=opening[li] if mode_open else close[li]
            later_valid=valid[li-int(mode_open)]&trade[li]
            move=later_reference/close[li-1]-1
            savings=execution_cost(sizes,reference)-execution_cost(sizes,later_reference)
            for horizon in (5,20,60):
                hi=fi+horizon
                if hi>cut:continue
                for row in ordinary.itertuples():
                    event=source_events.loc[(row.order_id,horizon)]
                    j=int(ci.get_loc(row.code))
                    allowed=bool(later_valid[j] and not (row.policy_size>0 and move[j]>.098+1e-12)
                                 and not (row.policy_size<0 and move[j]<-.098-1e-12))
                    event_rows.append(dict(model=model,order_id=row.order_id,decision_date=decision,date=date,
                        delayed_date=str(dates[li]),horizon_date=str(dates[hi]),code=row.code,
                        horizon=horizon,lag=lag,kind=event.kind,return20=event.return20,floating_pnl=event.floating_pnl,
                        capital_nav=event.capital_nav,original_reference_price=reference[j],
                        delayed_reference_price=later_reference[j],direction_tradable=allowed,
                        immediate_benefit_nav=event.benefit_nav,
                        delay_improvement_nav=savings[j]/row.pretrade_nav,
                        delayed_benefit_nav=event.benefit_nav+savings[j]/row.pretrade_nav,
                        relative_execution_saving=savings[j]/event.reference_capital))
                for variant,signed in [('all_policy',sizes),('buys_only',np.maximum(sizes,0)),('sells_only',np.minimum(sizes,0))]:
                    if not np.any(signed):continue
                    old_ok,old_reason=feasibility(base_qty,base_cash,signed,reference,close[fi-1],valid[gi]&trade[fi])
                    later_ok,reason=feasibility(base_qty,base_cash,signed,later_reference,close[li-1],later_valid)
                    # Even infeasible fixed-quantity alternatives are recorded, but never counted as valid executions.
                    now,later=paired_paths(base_qty,base_cash,signed,reference,close[fi:hi+1],later_reference,lag)
                    improvement=float((execution_cost(signed,reference)-execution_cost(signed,later_reference)).sum())
                    np.testing.assert_allclose(later[-1]-now[-1],improvement,atol=1e-6)
                    batch_rows.append(dict(model=model,date=date,delayed_date=str(dates[li]),horizon_date=str(dates[hi]),
                        horizon=horizon,lag=lag,variant=variant,immediate_feasible=old_ok,delayed_feasible=later_ok,
                        immediate_reasons=old_reason,delayed_reasons=reason,
                        gross_nav=float(abs(signed)@reference)/base_nav,
                        improvement_nav=improvement/base_nav,
                        dd_improvement=max_drawdown(now)-max_drawdown(later),
                        immediate_return=now[-1]/base_nav-1,delayed_return=later[-1]/base_nav-1))
    events,batches=pd.DataFrame(event_rows),pd.DataFrame(batch_rows)
    rows=[]
    periods=[('all','2019-01-01','2026-08-31'),('recent','2024-01-01','2026-08-31')]
    periods += [(str(y),f'{y}-01-01',f'{y}-12-31') for y in (2024,2025,2026)]
    for period,start,end in periods:
        for horizon in (5,20,60):
            calendar=dates[(dates>=start)&(dates<=end)&(dates<=dates[cut-horizon])]
            for lag in LAGS:
                all_events=events[events.date.between(start,end)&events.horizon.eq(horizon)&events.lag.eq(lag)]
                for group,mask in {'add_existing':all_events.kind.eq('add_existing'),
                    'reduce':all_events.kind.eq('reduce'),
                    'add_after_20d_drop5':all_events.kind.eq('add_existing')&all_events.return20.le(-.05),
                    'reduce_profitable20':all_events.kind.eq('reduce')&all_events.floating_pnl.ge(.20)}.items():
                    candidates=all_events[mask];part=candidates[candidates.direction_tradable]
                    if part.empty:continue
                    daily=part.groupby('date')[['delay_improvement_nav','capital_nav']].sum().reindex(calendar,fill_value=0)
                    low,high=block_interval(daily.delay_improvement_nav,daily.capital_nav,horizon)
                    denom=part.capital_nav.sum()
                    rows.append(dict(model=model,period=period,horizon=horizon,lag=lag,group=group,
                        candidate_events=len(candidates),events=len(part),coverage=len(part)/len(candidates),
                        mean_improvement=part.delay_improvement_nav.sum()/denom,ci_low=low,ci_high=high,
                        immediate_net_effect=part.immediate_benefit_nav.sum()/denom,
                        delayed_net_effect=part.delayed_benefit_nav.sum()/denom,
                        win_rate=float(part.delay_improvement_nav.gt(0).mean()),
                        scope='Execution-price event diagnostic; does not guarantee whole-account financing/caps.'))
                for variant in ('all_policy','buys_only','sells_only'):
                    candidates=batches[batches.date.between(start,end)&batches.horizon.eq(horizon)&batches.lag.eq(lag)&batches.variant.eq(variant)]
                    part=candidates[candidates.immediate_feasible&candidates.delayed_feasible]
                    if part.empty:continue
                    daily=part.groupby('date')[['improvement_nav','gross_nav']].sum().reindex(calendar,fill_value=0)
                    low,high=block_interval(daily.improvement_nav,daily.gross_nav,horizon)
                    rows.append(dict(model=model,period=period,horizon=horizon,lag=lag,group='batch_'+variant,
                        candidate_events=len(candidates),events=len(part),coverage=len(part)/len(candidates),
                        mean_improvement=part.improvement_nav.sum()/part.gross_nav.sum(),ci_low=low,ci_high=high,
                        win_rate=float(part.improvement_nav.gt(0).mean()),
                        mean_account_improvement_bp=1e4*part.improvement_nav.mean(),
                        mean_dd_improvement_bp=1e4*part.dd_improvement.mean(),
                        both_better_rate=float((part.improvement_nav.gt(0)&part.dd_improvement.gt(1e-10)).mean()),
                        scope='Frozen local account; matched feasible subset. Not closed-loop backtest.'))
    summary=pd.DataFrame(rows)
    for name,frame in [('delay_events',events),('delay_batches',batches),('delay_summary',summary)]:
        frame.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
        frame.to_parquet(dest/f'{name}.parquet',index=False)
    assert not events.duplicated(['order_id','horizon','lag']).any()
    assert events.horizon_date.le('2026-08-31').all()
    for path,digest in original_check['source_hashes'].items():assert sha(path)==digest
    verification=dict(model=model,events=len(events),batches=len(batches),checks_passed=True,
        lags=list(LAGS),common_terminal_horizons=[5,20,60],
        counterfactual='Same frozen original signal, quantities and reference account; costs repriced at delayed execution. No waiting for a favorable future price.',
        limitations='No later RL feedback or later necessary risk liquidation simulated. Batch checks cover cash, shares, directional limits, 95%/10% caps and 20% turnover, but not full planner relative deadband/projection. Feasible-only comparisons may select samples; coverage must be shown.',
        censoring='Reuse complete original event horizons only, same endpoint for immediate and delayed arms. Near-cutoff censored events remain in event_effects.csv.')
    write(dest/'delay_verification.json',verification)
    print(verification,flush=True)
    print(summary[summary.period.eq('recent')&summary.horizon.eq(20)&summary.group.isin(['add_existing','reduce','batch_all_policy'])][
        ['group','lag','events','coverage','mean_improvement','ci_low','ci_high','immediate_net_effect','delayed_net_effect','mean_dd_improvement_bp']].round(5).to_string(index=False),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--model',choices=MODELS,required=True)
    run_model(parser.parse_args().model)
