"""逐模型验收已有长区间记录，并发布到现有回测历史。不会训练或改变交易。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import numpy as np
import pandas as pd
from .config import Config
from .data import sha,write_json
from .environment import Panel
from .checks import validate_replay
from .trade_review import review
from .holding_records import sector_cycles,cycle_stats,yearly_records
from .frontend_export import export

ROOT=Path('D:/database/sector_rl/long_range_2019_2026_08_v5')
DATASET=Path('D:/database/sector_rl/881_v5_eval_2026_08')


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def run_one(name):
    manifest=read(ROOT/'run_manifest.json')
    item=next(r for r in manifest['models'] if r['model']==name)
    source=Path(item['folder']);out=ROOT/'holding_review'/name;out.mkdir(parents=True,exist_ok=True)
    if (out/'published.json').exists():
        print(json.dumps(read(out/'published.json'),ensure_ascii=False),flush=True);return
    cfg=Config(execution=item['execution']);panel=Panel(DATASET)
    frozen=read(ROOT.parent/'evaluation_v5/frozen_selection.json')
    model=next(m for m in frozen if m['algorithm']==item['algorithm'] and m['execution']==item['execution'] and m['seed']==item['seed'])
    model_path=Path(model['folder'])/'selected.zip'
    assert sha(model_path)==model['sha256']
    for filename in ('feature_schema.json','normalization.json'):
        assert sha(DATASET/filename)==sha(Path(model['folder'])/filename)
    print(f'{name}: 开始独立现金/数量/NAV/成本与成交日期审计',flush=True)
    basic=validate_replay(source,panel,cfg)
    print(f'{name}: 账本通过，逐笔检查动作、过滤、风控与零动作对照',flush=True)
    stats,trades,days,issues=review(source,panel,cfg)
    write_json(out/'execution_audit.json',dict(basic=basic,stats=stats,issues=issues))
    if issues:raise AssertionError(f'执行审计未通过，详见 {out}')
    pd.DataFrame(trades).to_csv(out/'trade_audit.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(days).to_csv(out/'decision_audit.csv',index=False,encoding='utf-8-sig')
    ledger=pd.read_parquet(source/'ledger.parquet');orders=pd.read_parquet(source/'orders.parquet')
    cycles=sector_cycles(orders,panel,ledger.date.iloc[-1]);cs=cycle_stats(cycles)
    np.testing.assert_allclose(cs['total_net_pnl'],ledger.nav.iloc[-1]-cfg.initial_cash,rtol=1e-9,atol=1e-4)
    for fn in ('ledger','orders','actions'):
        pd.read_parquet(source/f'{fn}.parquet').to_csv(out/f'{fn}.csv',index=False,encoding='utf-8-sig')
    # 仓位记录里区分经济性小尾仓与机器浮点残量；一元并非清仓定义。
    positions=pd.read_parquet(source/'positions.parquet');weights=np.stack(positions.weights)
    values=weights*ledger.nav.to_numpy()[:,None]
    tiny_positions=(values>1e-4)&(values<100.)
    td=pd.DataFrame(trades);sell=td.side.eq('sell')&td.phase.eq('policy')
    risk_notional=float((td.loc[sell,'risk_size']*td.loc[sell,'price']).sum())
    policy_notional=float((-td.loc[sell,'policy_size'].clip(upper=0)*td.loc[sell,'price']).sum())
    buy=td.side.eq('buy')&td.phase.eq('policy')
    policy_days=pd.read_parquet(source/'actions.parquet').query("phase == 'policy'")
    exposure_actions=np.array([a[-1] for a in policy_days.action])
    behavior=dict(risk_sale_notional=risk_notional,ordinary_sale_notional=policy_notional,
        risk_share_of_sale_notional=risk_notional/(risk_notional+policy_notional),
        small_order_below_100=int((orders.value<100).sum()),
        small_order_value_share=float(orders.loc[orders.value<100,'value'].sum()/orders.value.sum()),
        material_tiny_position_days=int(tiny_positions.any(axis=1).sum()),
        mean_held_sectors=float((values>1e-4).sum(axis=1).mean()),
        negative_exposure_actions=int((exposure_actions<0).sum()),decisions=len(policy_days),
        mean_exposure_action=float(exposure_actions.mean()),**cs)
    write_json(out/'holding_behavior.json',behavior)
    metrics=read(source/'metrics.json')
    name_label=f"RL持仓核验 {item['algorithm'].upper()} {item['execution']} seed{item['seed']} 2019-2026.08"
    config=dict(adopt_model='rl_sector_allocator_v5',run_name=name_label,
        algorithm=item['algorithm'],execution=cfg.to_dict(),seed=item['seed'],codes=list(map(str,panel.codes)),
        start_date=item['start'],end_date=item['end'],model_sha256=sha(model_path),dataset=str(DATASET),
        model_path=str(model_path),source_folder=str(source),data_sha256=sha(DATASET/'panel.npz'),
        minimum_hold_enforced=False,holding_audit_months=1,selected_steps=item['selected_steps'],
        historical_reconstruction=True,evaluation_eligible=False)
    summary={**metrics,'回测名称':name_label,'回测开始日期':item['start'],'回测结束日期':item['end'],
        '回测结束日期是否包含':True,'初始资金':cfg.initial_cash,'策略最终总资产（扣手续费）':metrics['final_nav'],
        '最大回撤 (%)':metrics['max_drawdown']*100,'累计收益率（扣手续费）':metrics['total_return']*100,
        '年化收益率 (%)':metrics['annual_return']*100,'夏普比率':metrics['sharpe'],'索提诺比率':metrics['sortino'],
        '卡玛比率':metrics['calmar'],'平均仓位 (%)':100*metrics['mean_exposure'],
        '总交易次数':metrics['orders'],'总手续费':metrics['commission'],'滑点成本':metrics['slippage_cost'],
        '回测标的':list(map(str,panel.codes)),'回测配置':config,'执行审计问题数':len(issues),
        '未满一个月完整清仓次数':cs['early_full_exits'],'已结束板块周期数':cs['closed'],'未结束板块周期数':cs['open'],
        '风控占卖出金额 (%)':100*behavior['risk_share_of_sale_notional'],
        '普通减仓中盈利持仓金额 (%)':100*stats['ordinary_sell_profitable_share'],
        '策略买入中下跌板块金额 (%)':100*stats['buy_on_down_notional_share'],
        '策略买入中浮亏持仓金额 (%)':100*stats['buy_underwater_notional_share'],
        '小于100元成交笔数':behavior['small_order_below_100'],
        '审计文件':{'逐笔核验CSV':str(out/'trade_audit.csv'),'逐日决策核验CSV':str(out/'decision_audit.csv'),
            '逐日账户CSV':str(out/'ledger.csv'),'逐笔成交CSV':str(out/'orders.csv'),'模型动作CSV':str(out/'actions.csv'),
            '逐日持仓CSV':str(source/'daily_holdings.csv'),'执行审计JSON':str(out/'execution_audit.json')},
        '研究提示':'原v5权重与成交未改。2019–2021属于训练期回放；2022参与选模；2023–2025已查看。历史重构概率；close同收盘成交是理想化假设。长区间回撤超过30%，不能称为已满足风控目标。'}
    # 原页面的期末持仓汇总也补齐，避免打开后误显示“未记录”。
    last=positions.iloc[-1];gi=int(np.searchsorted(panel.dates,ledger.date.iloc[-1]));nav=float(ledger.nav.iloc[-1])
    summary['期末持仓股票表现']=[]
    for j,code in enumerate(panel.codes):
        qty=float(last.quantities[j]);cost=float(last.cost[j]);price=float(panel.close[gi,j])
        if qty*price<=1e-4:continue
        summary['期末持仓股票表现'].append(dict(code=str(code),position_size=qty,close=price,
            market_value=qty*price,unrealized_pnl=qty*(price-cost),unrealized_return_pct=100*(price/cost-1) if cost else None,
            weight_pct=100*qty*price/nav,contribution_pct=100*qty*(price-cost)/cfg.initial_cash))
    summary['已平仓股票表现']=[dict(code=r.code,realized_return_pct=100*r.return_on_cost,
        contribution_pct=100*r.net_pnl/cfg.initial_cash,realized_pnl=r.net_pnl,trade_count=r.sell_count,
        first_entry_date=r.entry_date,last_exit_date=r.exit_date) for r in cycles[cycles.status.eq('closed')].itertuples()]
    run_tag=datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_RL_AUDIT_'+name
    saved,curve=export(source,panel,cfg,run_tag,summary,None)
    published=dict(model=name,run_tag=run_tag,saved_paths=saved,curve_info=curve,audit=basic,stats=stats,behavior=behavior)
    write_json(out/'published.json',published)
    print(json.dumps(dict(model=name,run_tag=run_tag,execution_issues=len(issues),cycles=cs,behavior=behavior),ensure_ascii=False),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--model',required=True)
    run_one(parser.parse_args().model)
