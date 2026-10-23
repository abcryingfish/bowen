"""板块从空仓到完全清仓的事件账本。报告用途，不改变冻结交易逻辑。"""
import numpy as np
import pandas as pd


def sector_cycles(orders, panel, end_date):
    dates = pd.DatetimeIndex(pd.to_datetime(panel.dates))
    final_i = int(dates.searchsorted(pd.Timestamp(end_date), side='right') - 1)
    if final_i < 0:
        raise ValueError('结束日期早于行情')
    final_date = dates[final_i]
    mapping = {str(c): i for i, c in enumerate(panel.codes)}
    states, rows = {}, []
    # 用成交原始顺序，不能对同日订单重新排列而改变真实现金路径。
    frame = orders.copy()
    frame['date'] = pd.to_datetime(frame.date)
    if not frame.date.is_monotonic_increasing:
        raise ValueError('成交未按时间排序')

    def finish(s, date, mark, status, reason):
        entry = s['entry_date']
        month_date = entry + pd.DateOffset(months=1)
        mv = s['quantity'] * mark
        # 总卖出现金 + 期末市值 - 总买入现金 - 已发生手续费。
        # 浮盈只标记一次；滑点已在实际成交价中，不能再扣。
        realized_gross = s['sell_value'] - s['sold_cost']
        unrealized_gross = mv - s['cost_value']
        realized_net = realized_gross - s['allocated_buy_commission'] - s['sell_commission']
        unrealized_net = unrealized_gross - (s['buy_commission'] - s['allocated_buy_commission'])
        net = s['sell_value'] + mv - s['buy_value'] - s['buy_commission'] - s['sell_commission']
        np.testing.assert_allclose(realized_net + unrealized_net, net, atol=1e-5)
        rows.append(dict(code=s['code'], status=status,
            entry_date=str(entry.date()), exit_date=str(date.date()) if status == 'closed' else '',
            valuation_date=str(date.date()), one_month_date=str(month_date.date()),
            holding_calendar_days=(date-entry).days,
            holding_trading_days=int(dates.searchsorted(date)-dates.searchsorted(entry)),
            minimum_month_met=bool(date >= month_date),
            early_full_exit=bool(status == 'closed' and date < month_date),
            remaining_quantity=s['quantity'], peak_quantity=s['peak_quantity'],
            total_bought_quantity=s['bought_quantity'], total_sold_quantity=s['sold_quantity'],
            buy_value=s['buy_value'], sell_value=s['sell_value'], market_value=mv,
            average_entry_price=s['buy_value']/s['bought_quantity'],
            average_exit_price=s['sell_value']/s['sold_quantity'] if s['sold_quantity'] else None,
            valuation_price=mark, remaining_cost_value=s['cost_value'],
            realized_net_pnl=realized_net, unrealized_net_pnl=unrealized_net, net_pnl=net,
            return_on_cost=net/s['buy_value'],
            buy_commission=s['buy_commission'], sell_commission=s['sell_commission'],
            total_commission=s['buy_commission']+s['sell_commission'],
            buy_count=s['buy_count'], sell_count=s['sell_count'],
            risk_sell_count=s['risk_sell_count'], policy_sell_count=s['policy_sell_count'],
            risk_sell_value=s['risk_sell_value'], policy_sell_value=s['policy_sell_value'],
            exit_reason=reason, close_dust_value=s.get('close_dust_value',0.)))

    for o in frame.itertuples(index=False):
        code, size, price = str(o.code), float(o.size), float(o.price)
        if not np.isfinite([size,price,o.commission]).all() or size <= 0 or price <= 0:
            raise ValueError('非法成交数量/价格/费用')
        if o.side not in ('buy','sell'):
            raise ValueError('未知成交方向')
        s = states.get(code)
        if o.side == 'buy':
            if s is None:
                s = dict(code=code,entry_date=o.date,quantity=0.,peak_quantity=0.,cost_value=0.,
                    bought_quantity=0.,sold_quantity=0.,buy_value=0.,sell_value=0.,sold_cost=0.,
                    buy_commission=0.,allocated_buy_commission=0.,sell_commission=0.,
                    buy_count=0,sell_count=0,risk_sell_count=0,policy_sell_count=0,
                    risk_sell_value=0.,policy_sell_value=0.)
                states[code] = s
            s['quantity'] += size
            s['peak_quantity'] = max(s['peak_quantity'],s['quantity'])
            s['cost_value'] += size*price
            s['bought_quantity'] += size
            s['buy_value'] += size*price
            s['buy_commission'] += float(o.commission)
            s['buy_count'] += 1
        else:
            if s is None or size > s['quantity']+1e-8:
                raise ValueError(f'无持仓卖出或超卖: {code} {o.date}')
            fraction = min(1.,size/s['quantity'])
            cost = s['cost_value']*fraction
            s['allocated_buy_commission'] += (s['buy_commission']-s['allocated_buy_commission'])*fraction
            s['cost_value'] -= cost
            s['sold_cost'] += cost
            s['quantity'] -= size
            s['sold_quantity'] += size
            s['sell_value'] += size*price
            s['sell_commission'] += float(o.commission)
            s['sell_count'] += 1
            s['risk_sell_count'] += int(o.risk_size > 1e-10)
            s['policy_sell_count'] += int(o.policy_size < -1e-10)
            s['risk_sell_value'] += float(o.risk_size)*price
            s['policy_sell_value'] += max(0.,-float(o.policy_size))*price
            # 数量与价值同时接近机器精度才作清仓；禁止用经济性小尾仓冒充长期持有。
            if abs(s['quantity']) <= 1e-8 and abs(s['quantity']*price) <= 1e-4:
                s['close_dust_value'] = s['quantity']*price
                s['quantity'] = 0.
                reason = ('risk_and_policy' if o.risk_size>1e-10 and o.policy_size<-1e-10
                          else 'risk' if o.risk_size>1e-10 else 'policy')
                finish(s,o.date,price,'closed',reason)
                del states[code]
    for code,s in states.items():
        finish(s,final_date,float(panel.close[final_i,mapping[code]]),'open','open')
    return pd.DataFrame(rows)


def cycle_stats(cycles):
    closed = cycles[cycles.status.eq('closed')]
    opened = cycles[cycles.status.eq('open')]
    return dict(total=len(cycles),closed=len(closed),open=len(opened),
        early_full_exits=int(closed.early_full_exit.sum()),
        minimum_closed_days=int(closed.holding_calendar_days.min()) if len(closed) else None,
        median_closed_days=float(closed.holding_calendar_days.median()) if len(closed) else None,
        immature_open_cycles=int((~opened.minimum_month_met).sum()),
        realized_net_pnl=float(cycles.realized_net_pnl.sum()),
        unrealized_net_pnl=float(cycles.unrealized_net_pnl.sum()),
        total_net_pnl=float(cycles.net_pnl.sum()))


def yearly_records(ledger,orders,initial_cash):
    ledger=ledger.copy(); ledger['date']=pd.to_datetime(ledger.date)
    orders=orders.copy(); orders['date']=pd.to_datetime(orders.date)
    rows=[]; opening_nav=float(initial_cash)
    for year,g in ledger.groupby(ledger.date.dt.year,sort=True):
        oo=orders[orders.date.dt.year.eq(year)]
        nav=np.r_[opening_nav,g.nav.to_numpy(float)]
        returns=nav[1:]/nav[:-1]-1
        dd=float((1-nav/np.maximum.accumulate(nav)).max())
        std=float(returns.std()); down=float(np.sqrt(np.mean(np.minimum(returns,0)**2)))
        fees=float(oo.commission.sum()); slip=float((abs(oo.price-oo.reference_price)*oo['size']).sum())
        result=dict(year=int(year),start_date=str(g.date.iloc[0].date()),end_date=str(g.date.iloc[-1].date()),
            start_nav=opening_nav,end_nav=float(g.nav.iloc[-1]),total_return=float(nav[-1]/opening_nav-1),
            max_drawdown=dd,mean_exposure=float(g.exposure.mean()),
            sharpe=float(returns.mean()/std*np.sqrt(252)) if std>1e-12 else None,
            sortino=float(returns.mean()/down*np.sqrt(252)) if down>1e-12 else None,
            cumulative_turnover=float(g.turnover.sum()),commission=fees,slippage_cost=slip,
            order_count=len(oo),buy_count=int(oo.side.eq('buy').sum()),sell_count=int(oo.side.eq('sell').sum()))
        rows.append(result);opening_nav=float(nav[-1])
    return pd.DataFrame(rows)
