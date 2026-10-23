"""Run frozen v5 models over 2019 through 2026-08 and export CSV ledgers.

This module builds a separate post-training data snapshot when the frozen panel
does not cover the requested end date. It never changes the training snapshot
or model selection.
"""
from collections import defaultdict, deque
from pathlib import Path
import json
import math
import shutil
import duckdb
import numpy as np
import pandas as pd

from .config import Config
from .data import DEST as FROZEN_DEST, PROBS, SOURCE, reconstruct, features_for_prices, save_panel, sha, write_json
from .environment import Panel
from .evaluation import evaluate, metrics
from .training import model_class


BASE = Path('D:/database/sector_rl')
EXTENDED = BASE / '881_v5_eval_2026_08'
OUT = BASE / 'long_range_2019_2026_08_v5'
START = '2019-01-01'
END = '2026-08-31'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def build_extended_snapshot(out=EXTENDED):
    out = Path(out)
    if (out / 'manifest.json').exists():
        manifest = read(out / 'manifest.json')
        if manifest.get('status') == 'complete' and manifest.get('end') >= END:
            return out
        raise ValueError(f'扩展快照已存在但范围不足: {out}')
    out.mkdir(parents=True, exist_ok=False)
    prob, hashes, error = reconstruct(out)
    codes = sorted(prob.htsc_code.unique())
    if len(codes) != 90 or not all(str(c).startswith('881') for c in codes):
        raise ValueError('扩展概率快照不是完整90个881板块')
    files = sorted(Path('D:/database/index_data_daily').glob('year=*/month=*/merged.parquet'))
    files = [p for p in files if 2015 <= int(p.parent.parent.name.split('=')[1]) <= 2026]
    con = duckdb.connect()
    frames = con.execute(
        "SELECT htsc_code,time,open,high,low,close FROM read_parquet(?) "
        "WHERE (htsc_code LIKE '881%' OR htsc_code='000001.SH') "
        "AND time>='2015-01-01' AND time<'2026-09-15'",
        [[str(p) for p in files]],
    ).df()
    con.close()
    frames['time'] = pd.to_datetime(frames['time']).dt.normalize()
    calendar = pd.DatetimeIndex(sorted(frames.loc[frames.htsc_code.eq('000001.SH'), 'time'].unique()))
    market = frames[frames.htsc_code.isin(codes) & frames.time.isin(calendar)].copy()
    if market.duplicated(['htsc_code', 'time']).any():
        raise ValueError('扩展行情存在重复主键')
    values = market[['open', 'high', 'low', 'close']].to_numpy(float)
    if not np.isfinite(values).all() or (market[['open', 'close']] <= 0).any().any():
        raise ValueError('扩展行情包含非法价格')
    hashes.update({str(p): sha(p) for p in files})
    frame, cols, market_cols = features_for_prices(market, prob)
    frame = frame[frame.time.ge('2016-01-01')].sort_values(['time', 'htsc_code']).reset_index(drop=True)
    save_panel(out, frame, codes, cols, market_cols, hashes, error,
               provenance=dict(path=str(FROZEN_DEST), hashes={'panel.npz': sha(FROZEN_DEST / 'panel.npz')}))
    validation = dict(passed=True, source_end=str(frames.time.max().date()), requested_end=END,
                      panel_end=read(out / 'manifest.json')['end'], source_probabilities_end=str(prob.time.max().date()))
    write_json(out / 'long_range_data_validation.json', validation)
    return out


def selected_models():
    rows = read(BASE / 'evaluation_v5' / 'frozen_selection.json')
    return [r for r in rows if r['selected_on_2022']]


def _safe_div(a, b):
    return float(a / b) if b else 0.0


def yearly_rows(ledger, orders, initial_cash):
    ledger = ledger.copy()
    ledger['date'] = pd.to_datetime(ledger['date'])
    orders = orders.copy()
    if len(orders):
        orders['date'] = pd.to_datetime(orders['date'])
    rows = []
    previous_nav = float(initial_cash)
    for year, group in ledger.groupby(ledger.date.dt.year):
        first = previous_nav; last = float(group.nav.iloc[-1])
        ret = last / first - 1.0
        values = np.r_[first, group.nav.to_numpy(float)]
        dd = float((1 - values / np.maximum.accumulate(values)).max())
        oo = orders[orders.date.dt.year.eq(year)] if len(orders) else orders
        rows.append(dict(year=int(year), start_date=group.date.iloc[0].strftime('%Y-%m-%d'),
                         end_date=group.date.iloc[-1].strftime('%Y-%m-%d'), start_nav=first,
                         end_nav=last, total_return=ret, max_drawdown=dd,
                         mean_exposure=float(group.exposure.mean()), min_exposure=float(group.exposure.min()),
                         max_exposure=float(group.exposure.max()), cumulative_turnover=float(group.turnover.sum()),
                         annualized_turnover=float(group.turnover.sum() * 252 / max(len(group) - 1, 1)),
                         commission=float(oo.commission.sum()) if len(oo) else 0.0,
                         slippage_cost=float((abs(oo.price - oo.reference_price) * oo['size']).sum()) if len(oo) else 0.0,
                         order_count=int(len(oo)), buy_count=int((oo.side == 'buy').sum()) if len(oo) else 0,
                         sell_count=int((oo.side == 'sell').sum()) if len(oo) else 0,
                         policy_order_count=int((oo.phase == 'policy').sum()) if len(oo) else 0,
                         risk_order_count=int((oo.risk_size > 1e-10).sum()) if len(oo) else 0,
                         net_cost_to_start=_safe_div((oo.commission.sum() + (abs(oo.price - oo.reference_price) * oo['size']).sum()) if len(oo) else 0.0, first),
                         initial_cash=float(initial_cash)))
        previous_nav = last
    return pd.DataFrame(rows)


def holding_cycles(orders, positions, panel, end_date):
    """FIFO lot matching; open lots are marked at the final available close."""
    orders = orders.copy()
    positions = positions.copy()
    orders['date'] = pd.to_datetime(orders['date'])
    orders['decision_date'] = pd.to_datetime(orders['decision_date'])
    positions['date'] = pd.to_datetime(positions['date'])
    codes = {str(c): i for i, c in enumerate(panel.codes)}
    dates = pd.DatetimeIndex(pd.to_datetime(panel.dates))
    end_ts = pd.Timestamp(end_date)
    queues = defaultdict(deque)
    rows = []
    sequence = 0
    for order in orders.sort_values(['date', 'code', 'order_id'] if 'order_id' in orders else ['date', 'code']).itertuples(index=False):
        code = str(order.code); size = float(order.size); date = pd.Timestamp(order.date)
        price = float(order.price); commission = float(order.commission)
        if order.side == 'buy':
            queues[code].append(dict(entry_date=date, entry_price=price, remaining=size,
                                     buy_commission=commission, buy_value=size * price,
                                     entry_decision_date=pd.Timestamp(order.decision_date),
                                     entry_phase=str(order.phase), entry_order_id=sequence))
            sequence += 1
            continue
        remaining = size
        while remaining > 1e-9:
            if not queues[code]:
                raise ValueError(f'卖出无法匹配持仓: {code} {date.date()} 剩余{remaining}')
            lot = queues[code][0]; matched = min(remaining, lot['remaining'])
            buy_commission = lot['buy_commission'] * matched / lot['remaining']
            sell_commission = commission * matched / size
            gross = matched * (price - lot['entry_price'])
            net = gross - buy_commission - sell_commission
            hold_days = int((date - lot['entry_date']).days)
            entry_idx = int(np.searchsorted(dates.values, lot['entry_date'].to_datetime64()))
            exit_idx = int(np.searchsorted(dates.values, date.to_datetime64()))
            trade_days = max(0, exit_idx - entry_idx)
            rows.append(dict(code=code, status='closed', entry_date=lot['entry_date'].strftime('%Y-%m-%d'),
                             exit_date=date.strftime('%Y-%m-%d'), holding_calendar_days=hold_days,
                             holding_trading_days=trade_days, quantity=matched,
                             entry_price=lot['entry_price'], exit_price=price, gross_pnl=gross,
                             buy_commission=buy_commission, sell_commission=sell_commission,
                             total_commission=buy_commission + sell_commission, net_pnl=net,
                             return_on_cost=_safe_div(net, matched * lot['entry_price']),
                             annualized_return=(1 + _safe_div(net, matched * lot['entry_price'])) ** (252 / trade_days) - 1 if trade_days else 0.0,
                             entry_decision_date=lot['entry_decision_date'].strftime('%Y-%m-%d'),
                             exit_decision_date=pd.Timestamp(order.decision_date).strftime('%Y-%m-%d'),
                             entry_phase=lot['entry_phase'], exit_phase=str(order.phase),
                             exit_reason='risk' if float(order.risk_size) > 1e-10 else 'policy',
                             realized_pnl=float(order.pnl) * matched / size,
                             order_cost_slippage=float(abs(price - float(order.reference_price)) * matched)))
            lot['remaining'] -= matched; lot['buy_commission'] -= buy_commission; remaining -= matched
            if lot['remaining'] <= 1e-9: queues[code].popleft()
    final_date = dates[dates <= end_ts][-1]
    final_idx = int(np.searchsorted(dates.values, final_date.to_datetime64()))
    for code, lots in queues.items():
        price = float(panel.close[final_idx, codes[code]])
        for lot in lots:
            qty = lot['remaining']; gross = qty * (price - lot['entry_price']); net = gross - lot['buy_commission']
            entry_idx = int(np.searchsorted(dates.values, lot['entry_date'].to_datetime64()))
            trade_days = max(0, final_idx - entry_idx)
            rows.append(dict(code=code, status='open', entry_date=lot['entry_date'].strftime('%Y-%m-%d'),
                             exit_date=final_date.strftime('%Y-%m-%d'), holding_calendar_days=int((final_date - lot['entry_date']).days),
                             holding_trading_days=trade_days, quantity=qty, entry_price=lot['entry_price'],
                             exit_price=price, gross_pnl=gross, buy_commission=lot['buy_commission'], sell_commission=0.0,
                             total_commission=lot['buy_commission'], net_pnl=net,
                             return_on_cost=_safe_div(net, qty * lot['entry_price']),
                             annualized_return=(1 + _safe_div(net, qty * lot['entry_price'])) ** (252 / trade_days) - 1 if trade_days else 0.0,
                             entry_decision_date=lot['entry_decision_date'].strftime('%Y-%m-%d'), exit_decision_date='',
                             entry_phase=lot['entry_phase'], exit_phase='', exit_reason='open', realized_pnl=0.0,
                             order_cost_slippage=0.0))
    return pd.DataFrame(rows)


def daily_holdings(positions, panel, orders=None, execution='close'):
    rows = []
    codes = {str(c): i for i, c in enumerate(panel.codes)}
    events = {}
    if orders is not None:
        from .holding_records import sector_cycles
        cycles = sector_cycles(orders,panel,positions.date.iloc[-1])
        for code,g in cycles.groupby('code'):
            events[code] = np.sort(g.entry_date.to_numpy(str))
    for rec in positions.itertuples(index=False):
        date = str(pd.Timestamp(rec.date).date()); gi = int(np.searchsorted(panel.dates, date))
        quantities = np.asarray(rec.quantities, float); weights = np.asarray(rec.weights, float); costs = np.asarray(rec.cost, float)
        for code, i in codes.items():
            qty = float(quantities[i])
            close = float(panel.close[gi, i]); cost = float(costs[i])
            if qty*close <= 1e-4: continue
            starts=events.get(code,[])
            ei=int(np.searchsorted(starts,date,side='left' if execution=='close' else 'right'))-1
            entry=str(starts[ei]) if ei>=0 else None
            holding_days=(pd.Timestamp(date)-pd.Timestamp(entry)).days if entry else None
            rows.append(dict(date=date, code=code, quantity=qty, close=close, market_value=qty * close,
                             weight=float(weights[i]), average_cost=cost, floating_pnl=qty * (close - cost),
                             floating_return=_safe_div(close - cost, cost), entry_date=entry,
                             holding_days_from_entry=holding_days))
    return pd.DataFrame(rows)


def run():
    out = OUT; out.mkdir(parents=True, exist_ok=True)
    dataset = build_extended_snapshot()
    panel = Panel(dataset)
    if panel.dates[-1] < END:
        raise ValueError(f'扩展面板仍未覆盖{END}: {panel.dates[-1]}')
    all_yearly=[];all_cycles=[];all_daily=[];run_rows=[]
    for model in selected_models():
        algorithm=model['algorithm']; execution=model['execution']; seed=model['seed']
        name=f'{algorithm}_{execution}_seed{seed}'
        folder=out/'runs'/name; folder.mkdir(parents=True, exist_ok=True)
        bundle_path=Path(model['folder'])
        policy=model_class(algorithm).load(bundle_path/'selected.zip',device='cpu')
        cfg=Config(execution=execution)
        result=evaluate(panel,cfg,START,END,policy,folder)
        ledger=pd.read_parquet(folder/'ledger.parquet'); orders=pd.read_parquet(folder/'orders.parquet'); positions=pd.read_parquet(folder/'positions.parquet')
        yearly=yearly_rows(ledger,orders,cfg.initial_cash); yearly.insert(0,'model',name)
        cycles=holding_cycles(orders,positions,panel,END); cycles.insert(0,'model',name)
        daily=daily_holdings(positions,panel,orders,execution); daily.insert(0,'model',name)
        yearly.to_csv(folder/'yearly_metrics.csv',index=False,encoding='utf-8-sig')
        cycles.to_csv(folder/'holding_cycles.csv',index=False,encoding='utf-8-sig')
        daily.to_csv(folder/'daily_holdings.csv',index=False,encoding='utf-8-sig')
        all_yearly.append(yearly);all_cycles.append(cycles);all_daily.append(daily)
        run_rows.append(dict(model=name,algorithm=algorithm,execution=execution,seed=seed,selected_steps=model['steps'],
                             start=START,end=END,final_nav=result['final_nav'],total_return=result['total_return'],
                             max_drawdown=result['max_drawdown'],mean_exposure=result['mean_exposure'],orders=result['orders'],
                             folder=str(folder)))
        print(dict(model=name,return_=result['total_return'],dd=result['max_drawdown'],exposure=result['mean_exposure'],orders=result['orders']),flush=True)
    pd.concat(all_yearly,ignore_index=True).to_csv(out/'yearly_metrics_all_models.csv',index=False,encoding='utf-8-sig')
    pd.concat(all_cycles,ignore_index=True).to_csv(out/'holding_cycles_all_models.csv',index=False,encoding='utf-8-sig')
    pd.concat(all_daily,ignore_index=True).to_csv(out/'daily_holdings_all_models.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(run_rows).to_csv(out/'run_summary_all_models.csv',index=False,encoding='utf-8-sig')
    write_json(out/'run_manifest.json',dict(dataset=str(dataset),dataset_end=panel.dates[-1],start=START,end=END,
        model_count=len(run_rows),models=run_rows,files=['yearly_metrics_all_models.csv','holding_cycles_all_models.csv','daily_holdings_all_models.csv','run_summary_all_models.csv'],
        holding_definition='FIFO matching of actual BT fills; open lots marked to final close; net_pnl includes allocated commissions and excludes future exit commission for open lots.'))
    print(dict(done=True,output=str(out),models=len(run_rows),years=sorted(pd.concat(all_yearly).year.unique().tolist()),cycles=len(pd.concat(all_cycles)),daily_rows=len(pd.concat(all_daily))),flush=True)


if __name__ == '__main__':
    run()
