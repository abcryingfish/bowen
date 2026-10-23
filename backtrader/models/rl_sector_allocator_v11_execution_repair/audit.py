"""根据成交逐日重建现金、数量和市值；不依赖策略内部计算。"""
from pathlib import Path
import numpy as np
import pandas as pd


def audit_execution(folder,panel,config):
    folder=Path(folder)
    ledger=pd.read_parquet(folder/'ledger.parquet').to_dict('records')
    orders=pd.read_parquet(folder/'orders.parquet').to_dict('records')
    positions=pd.read_parquet(folder/'positions.parquet').to_dict('records')
    mapping={str(code):i for i,code in enumerate(panel.codes)}
    cash=config.initial_cash;qty=np.zeros(panel.n);oi=0
    for row,position in zip(ledger,positions):
        gross=0.
        while oi<len(orders) and (orders[oi]['date']<row['date'] if config.execution=='close' else orders[oi]['date']<=row['date']):
            order=orders[oi];sign=1 if order['side']=='buy' else -1
            expected_price=order['reference_price']*(1+sign*config.slippage)
            np.testing.assert_allclose(order['price'],expected_price,rtol=1e-10)
            np.testing.assert_allclose(order['commission'],order['value']*config.commission,rtol=1e-10)
            qty[mapping[order['code']]]+=sign*order['size']
            cash-=sign*order['value']+order['commission'];gross+=order['value'];oi+=1
        gi=int(np.searchsorted(panel.dates,row['date']))
        expected_nav=cash+np.dot(qty,panel.close[gi])
        np.testing.assert_allclose(row['cash'],cash,rtol=1e-9,atol=1e-6)
        np.testing.assert_allclose(position['quantities'],qty,rtol=1e-9,atol=1e-7)
        np.testing.assert_allclose(row['nav'],expected_nav,rtol=1e-9)
        assert cash>=-1e-6 and qty.min()>=-1e-7
        assert row['turnover']<=config.turnover_limit+1e-7
        if gross:np.testing.assert_allclose(row['turnover'],gross/row['pretrade_nav'],rtol=1e-9)
        if row.get('pretrade_exposure',float('nan'))<=config.max_exposure+1e-10:
            assert row['projected_exposure']<=config.max_exposure+1e-9
    assert oi==len(orders) and len(ledger)==len(positions)
    return dict(passed=True,days=len(ledger),orders=len(orders),cash_quantity_nav_rebuilt=True)
