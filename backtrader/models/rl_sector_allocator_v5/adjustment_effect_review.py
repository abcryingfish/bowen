"""冻结回测的事后仓位调整评价；不改变策略、成交或训练输入。"""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path('D:/database/sector_rl/long_range_2019_2026_08_v5')
DATA = Path('D:/database/sector_rl/881_v5_eval_2026_08')
OUT = ROOT / 'holding_review' / 'adjustment_effect'
MODELS = ('ppo_close_seed29', 'ppo_next_open_seed29', 'lstm_ppo_close_seed11', 'lstm_ppo_next_open_seed11')
HORIZONS = (5, 20, 60)
COMMISSION, SLIPPAGE = .0003, .005


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def delta_value(signed_quantity, reference, fill_price, commission, future):
    """实际成交后持仓/现金与不交易之差，滑点已包含在fill_price。"""
    return signed_quantity * (np.asarray(future) - fill_price) - commission


def max_drawdown(path):
    values = np.asarray(path, float)
    assert np.isfinite(values).all() and (values > 0).all()
    return float(np.max(1 - values / np.maximum.accumulate(values)))


def block_interval(numerators, denominators, horizon, seed=20260921):
    """按连续交易日整块重采样，保留同日板块相关性与重叠窗口依赖。"""
    x, w = np.asarray(numerators, float), np.asarray(denominators, float)
    assert x.shape == w.shape and (w >= 0).all()
    if w.sum() <= 0 or len(x) < 2 or np.count_nonzero(w) < 20:
        return None, None
    n = len(x)
    length = min(max(20, horizon), n)
    full, remainder = divmod(n, length)
    rng = np.random.default_rng(seed)
    px, pw = np.r_[0., np.cumsum(x)], np.r_[0., np.cumsum(w)]
    starts = rng.integers(0, n - length + 1, size=(2000, full))
    sx = (px[starts + length] - px[starts]).sum(axis=1)
    sw = (pw[starts + length] - pw[starts]).sum(axis=1)
    if remainder:
        tail = rng.integers(0, n - remainder + 1, size=2000)
        sx += px[tail + remainder] - px[tail]
        sw += pw[tail + remainder] - pw[tail]
    ratios = sx[sw > 1e-15] / sw[sw > 1e-15]
    if not len(ratios):
        return None, None
    return tuple(map(float, np.quantile(ratios, [.025, .975])))


def protocol():
    return dict(version=1, source_end='2026-08-31', horizons=list(HORIZONS),
        commission=COMMISSION, slippage=SLIPPAGE, cash_interest=0,
        primary='Mark-to-market wealth difference vs skipping ordinary fill, with actual one-way fee/slippage. No artificial exit at horizon.',
        additional_cost='Sensitivity reserves one additional side of trading friction at horizon, not an executable liquidation/backtest.',
        groups='Policy buys into existing >=1bp NAV holdings are additions; smaller/new entries separate. All ordinary sells are reductions, risk_size excluded.',
        counterfactual='Keep all other holdings/cash fixed after same necessary risk sales. Apply ordinary batch once vs skip batch; no later rebalancing in either path. Sell-only also compared with same-notional proportional reduction of currently sellable holdings.',
        timing='Use actual execution date and reference price; next_open path includes execution-day close. Horizon h ends at close h sessions after execution.',
        censoring='Do not use panel dates after Aug31. Incomplete horizons retained with complete=false; no shortening of horizons.',
        inference='Conditional descriptive event study, not a complete closed-loop counterfactual PPO/BT replay. Overlapping profits must not be summed as strategy return.',
        uncertainty='2000 moving block bootstrap samples of calendar trading days, block=max(20,h); group all same-day sectors together. No interval with fewer than 20 active days. Exploratory 95% intervals, no multiplicity adjustment.',
        evaluation='2019-2021 training; 2022 selection; later periods already viewed; reconstructed probabilities. 2024+ inherits older positions, not independent initialization.',
        market_control='Equal-weight available valid 881 sectors at decision, buy-and-hold over event horizon; descriptive selection comparison, not a risk/industry matched causal control.')


def summarize(events, batches, dates):
    rows = []
    periods = [('all', '2019-01-01', '2026-08-31'), ('recent', '2024-01-01', '2026-08-31')]
    periods += [(str(y), f'{y}-01-01', f'{y}-12-31') for y in range(2019, 2027)]
    for period, start, end in periods:
        for horizon in HORIZONS:
            calendar = dates[(dates >= start) & (dates <= end) & (dates <= dates[-1-horizon])]
            # Include event only if its future horizon ends within the global evaluation cutoff.
            # Calendar-year rows attribute to execution year; horizon may cross into following year.
            sample = events[events.date.between(start, end) & events.horizon.eq(horizon) & events.complete]
            groups = {
                'add_existing': sample.kind.eq('add_existing'),
                'new_or_tiny_entry': sample.kind.eq('new_or_tiny_entry'),
                'reduce': sample.kind.eq('reduce'),
                'add_after_20d_drop5': sample.kind.eq('add_existing') & sample.return20.le(-.05),
                'add_underwater10': sample.kind.eq('add_existing') & sample.floating_pnl.le(-.10),
                'reduce_after_20d_rise5': sample.kind.eq('reduce') & sample.return20.ge(.05),
                'reduce_profitable20': sample.kind.eq('reduce') & sample.floating_pnl.ge(.20),
            }
            for group, mask in groups.items():
                part = sample.loc[mask]
                if part.empty:
                    continue
                daily = part.groupby('date')[['benefit_nav', 'capital_nav']].sum().reindex(calendar, fill_value=0)
                low, high = block_interval(daily.benefit_nav, daily.capital_nav, horizon)
                amount = part.capital_nav.sum()
                rows.append(dict(period=period, horizon=horizon, group=group, events=len(part),
                    active_days=part.date.nunique(), mean_net_effect=part.benefit_nav.sum()/amount,
                    ci_low=low, ci_high=high,
                    win_rate=float(part.net_effect.gt(0).mean()),
                    weighted_win_rate=part.loc[part.net_effect.gt(0), 'capital_nav'].sum()/amount,
                    before_cost_effect=part.gross_benefit_nav.sum()/amount,
                    cost_effect=part.friction_nav.sum()/amount,
                    extra_side_cost_effect=part.extra_side_benefit_nav.sum()/amount,
                    market_relative_effect=(part.selection_excess * part.capital_nav).sum()/amount,
                    reversal_before_horizon_rate=float(part.reversal_within_horizon.mean())))
            bp = batches[batches.date.between(start, end) & batches.horizon.eq(horizon) & batches.complete]
            for kind in ['all_policy', 'buys_only', 'sells_only']:
                part = bp[bp.variant.eq(kind)]
                if part.empty:
                    continue
                daily = part.groupby('date')[['benefit_nav', 'gross_nav', 'dd_reduction']].sum().reindex(calendar, fill_value=0)
                low, high = block_interval(daily.benefit_nav, daily.gross_nav, horizon)
                dd_daily = part.groupby('date').dd_reduction.agg(['sum','count']).reindex(calendar,fill_value=0)
                dd_low, dd_high = block_interval(dd_daily['sum'],dd_daily['count'],horizon)
                result = dict(period=period, horizon=horizon, group='batch_' + kind, events=len(part),
                    active_days=part.date.nunique(), mean_net_effect=part.benefit_nav.sum()/part.gross_nav.sum(),
                    ci_low=low, ci_high=high, win_rate=float(part.benefit_nav.gt(0).mean()),
                    mean_portfolio_effect_bp=1e4 * part.benefit_nav.mean(),
                    mean_dd_reduction_bp=1e4 * part.dd_reduction.mean(),
                    dd_ci_low_bp=None if dd_low is None else dd_low*1e4,
                    dd_ci_high_bp=None if dd_high is None else dd_high*1e4,
                    dd_improved_rate=float(part.dd_reduction.gt(1e-10).mean()),
                    both_better_rate=float((part.benefit_nav.gt(0) & part.dd_reduction.gt(1e-10)).mean()))
                if kind == 'sells_only':
                    result.update(mean_vs_proportional_effect_bp=1e4*part.benefit_vs_proportional_nav.mean(),
                        mean_dd_vs_proportional_bp=1e4*part.dd_vs_proportional.mean())
                rows.append(result)
    return pd.DataFrame(rows)


def run_model(model):
    if model not in MODELS:
        raise ValueError(model)
    OUT.mkdir(exist_ok=True)
    write(OUT / 'protocol.json', protocol())
    folder = ROOT / 'runs' / model
    dest = OUT / model
    dest.mkdir(exist_ok=True)
    source_paths = [folder / f'{n}.parquet' for n in ['orders', 'positions', 'ledger', 'actions']]
    source_paths += [ROOT / 'holding_review' / model / 'trade_audit.csv', DATA / 'panel.npz']
    source_hashes = {str(p): sha(p) for p in source_paths}
    with np.load(DATA / 'panel.npz') as p:
        dates, codes, close, opening, valid, tradable = [p[k] for k in ['dates', 'codes', 'close', 'open', 'valid', 'trade']]
    cut = int(np.searchsorted(dates, '2026-08-31', side='right') - 1)
    date_idx, code_idx = pd.Index(dates), pd.Index(codes)
    trades = pd.read_csv(source_paths[-2])
    np.testing.assert_allclose(trades.policy_size - trades.risk_size,
                               np.where(trades.side.eq('buy'), trades['size'], -trades['size']), atol=1e-7)
    positions = pd.read_parquet(folder / 'positions.parquet').set_index('date')
    ledger = pd.read_parquet(folder / 'ledger.parquet').set_index('date')
    opening_mode = 'next_open' in model
    ordinary = trades[trades.phase.eq('policy') & trades.policy_size.abs().gt(1e-8)].copy()
    # Next opposite actual ordinary trade is diagnostic only, never used to choose holding horizon.
    next_opposite = {}
    for _, group in ordinary.groupby('code', sort=False):
        later = {1: None, -1: None}
        for row in reversed(list(group.itertuples())):
            sign = int(np.sign(row.policy_size))
            next_opposite[row.order_id] = later[-sign]
            later[sign] = int(date_idx.get_loc(row.date))
    event_rows, batch_rows = [], []
    for decision_date, all_orders in trades[trades.phase.eq('policy')].groupby('decision_date', sort=True):
        fills = all_orders[all_orders.policy_size.abs().gt(1e-8)]
        if fills.empty:
            continue
        gi = int(date_idx.get_loc(decision_date))
        date = fills.date.iloc[0]
        fi = int(date_idx.get_loc(date))
        assert fi == gi + int(opening_mode) and fi <= cut
        state, account = positions.loc[decision_date], ledger.loc[decision_date]
        qty, cost = np.array(state.quantities), np.array(state.cost)
        reference = opening[fi] if opening_mode else close[fi]
        risk_qty = np.zeros(len(codes))
        j_all = code_idx.get_indexer(all_orders.code)
        assert (j_all >= 0).all()
        risk_qty[j_all] = all_orders.risk_size
        risk_prices = reference * (1 - SLIPPAGE)
        base_qty = qty - risk_qty
        base_cash = account.cash + float(np.dot(risk_qty, risk_prices)) * (1 - COMMISSION)
        base_nav = float(base_cash + np.dot(base_qty, reference))
        sizes, fill_prices, fees = np.zeros(len(codes)), np.zeros(len(codes)), np.zeros(len(codes))
        indexes = code_idx.get_indexer(fills.code)
        sizes[indexes] = fills.policy_size
        fill_prices[indexes] = fills.price
        fees[indexes] = abs(fills.policy_size) * fills.price * COMMISSION
        assert base_cash >= -1e-5 and base_qty.min() >= -1e-7
        np.testing.assert_allclose(fills.price, reference[indexes]*(1+np.sign(sizes[indexes])*SLIPPAGE), rtol=1e-10)
        np.testing.assert_allclose(fills.commission, fills['size']*fills.price*COMMISSION, rtol=1e-10)
        universe = valid[gi] & np.isfinite(reference) & (reference > 0)
        for horizon in HORIZONS:
            hi = fi + horizon
            complete = hi <= cut
            horizon_date = str(dates[hi]) if complete else None
            market_return = float(np.mean(close[hi, universe]/reference[universe]-1)) if complete else np.nan
            for row in fills.itertuples():
                j = int(code_idx.get_loc(row.code))
                size = float(row.policy_size)
                sign = np.sign(size)
                capital = abs(size)*reference[j]
                fee = abs(size)*row.price*COMMISSION
                friction = abs(size)*abs(row.price-reference[j])+fee
                kind = ('add_existing' if state.weights[j] >= .0001 else 'new_or_tiny_entry') if size > 0 else 'reduce'
                event = dict(model=model, order_id=row.order_id, decision_date=decision_date, date=date,
                    code=row.code, kind=kind, horizon=horizon, complete=complete, horizon_date=horizon_date,
                    policy_size=size, reference_price=reference[j], fill_price=row.price, allocated_commission=fee,
                    reference_capital=capital, capital_nav=capital/row.pretrade_nav,
                    floating_pnl=row.decision_pnl, return20=close[gi,j]/close[gi-20,j]-1,
                    risk_component_excluded=float(row.risk_size),
                    next_opposite_date=str(dates[next_opposite[row.order_id]]) if next_opposite[row.order_id] is not None else None)
                if complete:
                    future = close[hi,j]
                    gross = size*(future-reference[j])
                    benefit = float(delta_value(size, reference[j], row.price, fee, future))
                    np.testing.assert_allclose(benefit, gross-friction, atol=1e-6)
                    # One more adverse trade side: a cost-reserve stress, not an executable exit.
                    extra = abs(size)*future*(SLIPPAGE+COMMISSION*(1-sign*SLIPPAGE))
                    path = np.r_[reference[j], close[fi:hi+1,j]]
                    event.update(future_price=future, forward_return=future/reference[j]-1,
                        benefit_currency=benefit, net_effect=benefit/capital,
                        benefit_nav=benefit/row.pretrade_nav, gross_benefit_nav=gross/row.pretrade_nav,
                        friction_nav=friction/row.pretrade_nav, extra_side_benefit_nav=(benefit-extra)/row.pretrade_nav,
                        selection_excess=sign*(future/reference[j]-1-market_return),
                        max_favorable_move=float(path.max()/reference[j]-1),
                        max_adverse_move=float(path.min()/reference[j]-1),
                        reversal_within_horizon=next_opposite[row.order_id] is not None and next_opposite[row.order_id] <= hi)
                event_rows.append(event)
            for variant, signed in [('all_policy',sizes), ('buys_only',np.maximum(sizes,0)), ('sells_only',np.minimum(sizes,0))]:
                if not np.any(signed):
                    continue
                chosen = signed != 0
                outlay = float(np.dot(signed, fill_prices)+fees[chosen].sum())
                row = dict(model=model, decision_date=decision_date, date=date, horizon=horizon, complete=complete,
                    horizon_date=horizon_date, variant=variant,
                    gross_nav=float(np.dot(abs(signed),reference))/base_nav)
                if complete:
                    market_path = close[fi:hi+1]
                    baseline = np.r_[base_nav, base_nav, base_cash+market_path@base_qty]
                    actual = np.r_[base_nav, base_nav+np.dot(signed,reference)-outlay,
                                   base_cash-outlay+market_path@(base_qty+signed)]
                    benefit = actual[-1]-baseline[-1]
                    expected = float(np.dot(signed,close[hi])-outlay)
                    np.testing.assert_allclose(benefit,expected,atol=1e-6)
                    if variant == 'all_policy':
                        assert base_cash-outlay >= -1e-5 and (base_qty+signed).min() >= -1e-7
                    row.update(benefit_nav=benefit/base_nav,
                        hold_return=baseline[-1]/base_nav-1, adjusted_return=actual[-1]/base_nav-1,
                        hold_dd=max_drawdown(baseline), adjusted_dd=max_drawdown(actual),
                        dd_reduction=max_drawdown(baseline)-max_drawdown(actual),
                        hypothetical_cash=base_cash-outlay,
                        financing_needed=bool(base_cash-outlay < -1e-5))
                    if variant == 'sells_only':
                        # Same reference notional and friction; only the selection of sold sectors differs.
                        sellable = valid[gi] & tradable[fi] & (reference/close[fi-1]-1 >= -.098-1e-12)
                        holdings = np.where(sellable,base_qty,0.)
                        amount = -float(np.dot(signed,reference))
                        capacity = float(np.dot(holdings,reference))
                        assert capacity >= amount-1e-5
                        proportional = -holdings * amount/capacity
                        matched_cash = base_cash + amount*(1-SLIPPAGE)*(1-COMMISSION)
                        matched = np.r_[base_nav, matched_cash+np.dot(base_qty+proportional,reference),
                                        matched_cash+market_path@(base_qty+proportional)]
                        np.testing.assert_allclose(matched[1],actual[1],atol=1e-6)
                        row.update(benefit_vs_proportional_nav=(actual[-1]-matched[-1])/base_nav,
                            dd_vs_proportional=max_drawdown(matched)-max_drawdown(actual))
                batch_rows.append(row)
    events, batches = pd.DataFrame(event_rows), pd.DataFrame(batch_rows)
    # buys_only may need proceeds of omitted sells; retain for transparency, exclude from aggregate claims.
    batches['standalone_feasible'] = ~batches.get('financing_needed',pd.Series(False,index=batches.index)).eq(True)
    usable_batches = batches[batches.standalone_feasible]
    summary = summarize(events, usable_batches, dates[date_idx.get_loc('2019-01-02'):cut+1])
    summary.insert(0,'model',model)
    for name, frame in [('event_effects',events), ('batch_counterfactual',batches), ('summary',summary)]:
        frame.to_csv(dest / f'{name}.csv', index=False, encoding='utf-8-sig')
        frame.to_parquet(dest / f'{name}.parquet', index=False)
    for path, digest in source_hashes.items():
        assert sha(path) == digest, f'源文件变化：{path}'
    check = dict(model=model, ordinary_fills=len(ordinary), event_rows=len(events),
        complete_events=int(events.complete.sum()), censored_events=int((~events.complete).sum()),
        batch_rows=len(batches), source_hashes=source_hashes, checks_passed=True,
        financing_needed_buy_only=int(batches.get('financing_needed',pd.Series(dtype=bool)).eq(True).sum()))
    assert len(events) == len(ordinary)*len(HORIZONS)
    assert events.loc[events.complete,'horizon_date'].le('2026-08-31').all()
    write(dest / 'verification.json',check)
    print(json.dumps({k:v for k,v in check.items() if k!='source_hashes'}, ensure_ascii=False),flush=True)
    print(summary[(summary.period=='recent') & (summary.horizon==20)][
        ['group','events','mean_net_effect','ci_low','ci_high','win_rate','mean_dd_reduction_bp']].to_string(index=False),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',choices=MODELS,required=True)
    run_model(parser.parse_args().model)
