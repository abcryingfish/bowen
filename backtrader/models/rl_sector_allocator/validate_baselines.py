"""只依赖已保存的成交记录重建现金和持仓，核对BT导出的逐日账本。"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from .data import write_json


def validate(root=Path('D:/database/sector_rl/baselines_v4')):
    summary=json.loads((root/'summary.json').read_text(encoding='utf-8'))
    checked=0
    for row in summary:
        folder=root/row['execution']/row['baseline']/row['period']
        ledger=pd.read_parquet(folder/'ledger.parquet');orders=pd.read_parquet(folder/'orders.parquet')
        positions=pd.read_parquet(folder/'positions.parquet')
        cash=10_000_000.;qty={};oi=0
        trades=orders.to_dict('records')
        for entry,pos in zip(ledger.to_dict('records'),positions.to_dict('records')):
            # COC成交在下一次BT推进时回报，因此decision快照持仓截至前一次成交。
            while oi<len(trades) and (trades[oi]['date']<entry['date'] if row['execution']=='close' else trades[oi]['date']<=entry['date']):
                o=trades[oi];sign=1 if o['side']=='buy' else -1
                cash-=sign*o['value']+o['commission'];qty[o['code']]=qty.get(o['code'],0)+sign*o['size'];oi+=1
            np.testing.assert_allclose(entry['cash'],cash,rtol=1e-9,atol=1e-6)
            assert min(qty.values(),default=0)>-1e-7
            assert entry['turnover']<=.2+1e-7
            assert abs(sum(pos['weights'])-entry['exposure'])<1e-10
            checked+=1
        assert oi==len(trades)
        if row['baseline']=='cash':assert row['total_return']==0 and row['orders']==0
        if row['baseline']=='hold_initial':assert all(o['phase']=='initial_build' for o in trades)
    result=dict(passed=True,runs=len(summary),daily_rows=checked,ledger_rebuilt_from_executions=True)
    write_json(root/'validation.json',result);print(result)


if __name__=='__main__':validate()
