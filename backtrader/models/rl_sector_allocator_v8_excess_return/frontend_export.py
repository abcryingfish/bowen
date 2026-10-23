"""复制现有结果文件契约，独立导出RL账本；不调用旧策略/交易规则。"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from .data import write_json


def export(folder,panel,config,run_tag,summary,benchmark_folder):
    folder=Path(folder);ledger=pd.read_parquet(folder/'ledger.parquet')
    positions=pd.read_parquet(folder/'positions.parquet');orders=pd.read_parquet(folder/'orders.parquet')
    base=Path('D:/database');records=base/'total_record';trades=base/'bs_dialy'
    records.mkdir(parents=True,exist_ok=True);trades.mkdir(parents=True,exist_ok=True)
    position_path=trades/f'position_log_{run_tag}.parquet';order_path=trades/f'order_log_{run_tag}.parquet'
    summary_path=records/f'summary_{run_tag}.json'
    if any(p.exists() for p in (position_path,order_path,summary_path)):raise ValueError('run_tag已存在，不能覆盖')
    from .holding_records import sector_cycles,cycle_stats,yearly_records
    cycles=sector_cycles(orders,panel,ledger.date.iloc[-1])
    np.testing.assert_allclose(cycles.net_pnl.sum(),ledger.nav.iloc[-1]-config.initial_cash,rtol=1e-9,atol=1e-4)
    yearly=yearly_records(ledger,orders,config.initial_cash)
    np.testing.assert_allclose(np.prod(1+yearly.total_return),ledger.nav.iloc[-1]/config.initial_cash,rtol=1e-10)
    cycles_path=folder/'sector_holding_cycles.csv';yearly_path=folder/'yearly_metrics_reviewed.csv'
    cycles.to_csv(cycles_path,index=False,encoding='utf-8-sig')
    yearly.to_csv(yearly_path,index=False,encoding='utf-8-sig')
    # 未卖出的持仓没有平均卖价；pandas会将None转成NaN，JSON须显式写null。
    summary['板块持仓周期']=cycles.astype(object).where(cycles.notna(),None).to_dict('records')
    summary['板块持仓周期统计']=cycle_stats(cycles)
    summary['年度回测指标']=yearly.astype(object).where(yearly.notna(),None).to_dict('records')
    summary['持仓统计口径']='首次建仓至完全清仓；部分减仓不结束事件；一个月按下月同日。未平仓盈亏包含已实现部分和期末浮盈，未来卖出成本未扣。'
    summary['快照时序']='close账本是当日决策前快照，成交于本日收盘、在下一推进确认；next_open账本含本日开盘成交。'
    summary['审计文件']={**summary.get('审计文件',{}),'板块持仓周期CSV':str(cycles_path),'年度指标CSV':str(yearly_path),
        '逐日账户账本':str(folder/'ledger.parquet'),'模型动作及目标仓位':str(folder/'actions.parquet'),
        '原始成交':str(folder/'orders.parquet'),'原始逐日持仓':str(folder/'positions.parquet')}
    json.dumps(summary,ensure_ascii=False,allow_nan=False)  # 先验收摘要，避免写完大文件才发现非法JSON。
    snapshots=[]
    for row,(_,position) in zip(ledger.to_dict('records'),positions.iterrows()):
        gi=int(np.searchsorted(panel.dates,row['date']))
        for j,code in enumerate(panel.codes):
            qty=float(position['quantities'][j]);cost=float(position['cost'][j]);price=float(panel.close[gi,j])
            value=qty*price;pnl=qty*(price-cost)
            snapshots.append(dict(date=row['date'],code=str(code),position_size=qty,position_price=cost,close=price,
                market_value=value,unrealized_pnl=pnl,cash_value=row['cash'],portfolio_value=row['nav'],
                positions_value=row['nav']-row['cash'],cost_basis=qty*cost,
                unrealized_return_pct=price/cost-1 if qty>0 and cost>0 else None,
                weight_pct=value/row['nav'],daily_pnl=None,daily_pnl_pct=None,contribution_pct=pnl/row['nav'],run_tag=run_tag))
    pd.DataFrame(snapshots).to_parquet(position_path,index=False,compression='zstd')
    quantities=np.zeros(panel.n);cash=config.initial_cash;mapping={str(c):i for i,c in enumerate(panel.codes)}
    exported=[];decisions={r['date']:r for r in pd.read_parquet(folder/'actions.parquet').to_dict('records')}
    navs=dict(zip(ledger.date,ledger.nav))
    for row in orders.to_dict('records'):
        j=mapping[row['code']];sign=1 if row['side']=='buy' else -1
        quantities[j]+=sign*row['size'];cash-=sign*row['value']+row['commission']
        gi=int(np.searchsorted(panel.dates,row['date']));prices=panel.open[gi] if config.execution=='next_open' else panel.close[gi]
        decision=decisions.get(row['decision_date']);target=decision.get('target') if decision else None
        exported.append(dict(date=row['date'],code=row['code'],signal='RL_'+row['phase'],status='Completed',side=row['side'].upper(),
            created_size=row['size']*sign,executed_size=row['size']*sign,executed_price=row['price'],executed_value=row['value'],
            commission=row['commission'],target_value=float(target[j]*navs[row['decision_date']]) if target is not None else None,
            position_after=quantities[j],cash_after=cash,portfolio_value_after=cash+float(np.dot(quantities,prices))))
    columns=['date','code','signal','status','side','created_size','executed_size','executed_price','executed_value',
        'commission','target_value','position_after','cash_after','portfolio_value_after']
    pd.DataFrame(exported,columns=columns).to_parquet(order_path,index=False,compression='zstd')
    benchmark=pd.read_parquet(Path(benchmark_folder)/'ledger.parquet') if benchmark_folder is not None else None
    curves=[]
    series=[('000000.YKRS','portfolio_curve',ledger.nav/config.initial_cash),
            ('0000000.YKRS','cash_ratio_curve',ledger.cash/ledger.nav)]
    if benchmark is not None:series.append(('000001.YKRS','buy_hold_curve',benchmark.nav/config.initial_cash))
    for code,kind,values in series:
        dates=ledger.date if code!='000001.YKRS' else benchmark.date
        frame=pd.DataFrame(dict(time=pd.to_datetime(dates),close=values))
        frame['htsc_code']=code;frame['security_id']=code.split('.')[0];frame['frequency']='daily'
        for field in ('open','high','low'):frame[field]=frame.close
        frame['num_trades']=0.;frame['volume']=0.
        frame['value']=values if kind=='cash_ratio_curve' else values*config.initial_cash
        frame['security_type']=kind;frame['exchange']='YKRS';curves.append(frame)
    combined=pd.concat(curves,ignore_index=True);curve_root=base/'stock_portfolio_data_daily'/f'run_tag={run_tag}'
    paths=[]
    for (year,month),frame in combined.groupby([combined.time.dt.year,combined.time.dt.month]):
        path=curve_root/f'year={year}'/f'month={month:02}'/'merged.parquet';path.parent.mkdir(parents=True,exist_ok=True)
        frame.sort_values(['htsc_code','time']).to_parquet(path,index=False,compression='zstd');paths.append(str(path))
    # 摘要最后发布，前端不会列出只写到一半的运行。
    write_json(summary_path,summary)
    return dict(position_log=str(position_path),order_log=str(order_path),summary=str(summary_path),holding_cycles=str(cycles_path),yearly_metrics=str(yearly_path)),dict(
        portfolio_curve_code='000000.YKRS',cash_curve_code='0000000.YKRS',buy_hold_curve_code='000001.YKRS' if benchmark is not None else None,
        stock_base_path=str(curve_root.parent),partition_paths=paths)
