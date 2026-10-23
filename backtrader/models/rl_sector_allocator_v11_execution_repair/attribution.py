"""用决策时已知的价格/成本分类加减仓；不把事后收益作为训练输入。"""
import numpy as np


def adjustment_behavior(panel,orders,positions):
    before={p['date']:p for p in positions};code_index={str(c):i for i,c in enumerate(panel.codes)}
    labels=('initial_build','new_position','add_while_down','add_while_up','add_while_underwater',
        'add_while_profitable','reduce_while_underwater','reduce_while_profitable','other')
    result={name:dict(count=0,notional=0.,commission=0.) for name in labels}
    ordinary={name:dict(count=0,notional=0.,commission=0.) for name in labels}
    risk={name:dict(count=0,notional=0.,commission=0.) for name in labels}
    for order in orders:
        date=order['decision_date'];i=code_index[order['code']]
        if order.get('phase')=='initial_build':categories=['initial_build']
        else:
            if date not in before:raise ValueError(f'缺少决策前持仓快照: {date}')
            state=before[date];gi=int(np.searchsorted(panel.dates,date))
            if gi>=len(panel.dates) or panel.dates[gi]!=date:raise ValueError('成交决策日期不在面板中')
            held=state['quantities'][i]>1e-10;cost=state['cost'][i]
            pnl=panel.close[gi,i]/cost-1 if held and cost>0 else None
            change=panel.close[gi,i]/panel.close[gi-1,i]-1 if gi>0 else None
            categories=[]
            if order['side']=='buy':
                if not held:categories.append('new_position')
                else:
                    if change is not None and change!=0:categories.append('add_while_down' if change<0 else 'add_while_up')
                    if pnl is not None and pnl!=0:categories.append('add_while_underwater' if pnl<0 else 'add_while_profitable')
            elif held and pnl is not None and pnl!=0:
                categories.append('reduce_while_underwater' if pnl<0 else 'reduce_while_profitable')
            if not categories:categories=['other']
        for category in categories:
            row=result[category];row['count']+=1;row['notional']+=order['value'];row['commission']+=order['commission']
            if order.get('phase')=='policy':
                for bucket,quantity in ((ordinary,abs(order.get('policy_size',0.))),(risk,order.get('risk_size',0.))):
                    if quantity<=1e-10:continue
                    fraction=quantity/order['size'];split=bucket[category]
                    split['count']+=1;split['notional']+=order['value']*fraction;split['commission']+=order['commission']*fraction
    return dict(categories=result,ordinary_categories=ordinary,risk_categories=risk,overlapping_categories=True,
        note='下跌/上涨按决策日收盘相对昨收；盈利/亏损按决策前成交价成本（不含手续费）。普通与必要风控按实际份额拆分，风控减仓不应归功于RL择时。标签可重叠，不能把各类金额相加为总换手。')


def versus_hold(strategy,hold):
    """同初始建仓和同区间比较的百分点差，不宣称是严格因果分解。"""
    return dict(excess_total_return=strategy['total_return']-hold['total_return'],
        drawdown_reduction=hold['max_drawdown']-strategy['max_drawdown'],
        incremental_cost_to_initial=strategy['total_cost_to_initial']-hold['total_cost_to_initial'],
        exposure_difference=strategy['mean_exposure']-hold['mean_exposure'])
