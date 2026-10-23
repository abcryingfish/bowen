"""逐笔执行审计与交易行为诊断；只读原账本，不更改冻结策略。"""
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import html
import numpy as np
import pandas as pd
from .config import Config
from .data import DEST,sha,write_json
from .environment import Panel,plan_orders,action_weights

ROOT=Path('D:/database/sector_rl')
OUT=ROOT/'trade_review_v5'


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def discover():
    """全部v5模型检查点、旧权重迁移、同执行基线；不混入旧环境的账本。"""
    runs=[]
    for row in read(ROOT/'evaluation_v5/summary.json'):
        model=f"{row['kind']}_{row['name']}_{row['execution']}"
        runs.append(dict(key=f"{model}_{row['period']}",model=model,kind=row['kind'],period=row['period'],
            selected_checkpoint=True,selected_seed=row.get('selected_on_2022',False),
            folder=Path(row['folder']),config=Config(execution=row['execution'])))
    for model in read(ROOT/'evaluation_v5/frozen_selection.json'):
        other=8192 if model['steps']==4096 else 4096
        key=f"retrained_v5_{model['algorithm']}_seed{model['seed']}_{model['execution']}"
        runs.append(dict(key=f'{key}_2022_{other}',model=key,kind='retrained_v5',period='2022',
            selected_checkpoint=False,selected_seed=model['selected_on_2022'],
            folder=Path(model['folder'])/f'validation_{other}',config=Config(execution=model['execution'])))
    assert len({r['key'] for r in runs})==len(runs)
    return runs


def review(folder,panel,cfg):
    folder=Path(folder)
    ledger=pd.read_parquet(folder/'ledger.parquet').to_dict('records')
    positions=pd.read_parquet(folder/'positions.parquet').to_dict('records')
    actions=pd.read_parquet(folder/'actions.parquet').to_dict('records')
    orders=pd.read_parquet(folder/'orders.parquet').to_dict('records')
    issues=[];trades=[];days=[]
    def check(ok,kind,date='',code='',detail=''):
        if not bool(ok):issues.append(dict(check=kind,date=str(date),code=str(code),detail=str(detail)))
    def same(a,b,atol=1e-6):return np.allclose(a,b,rtol=1e-8,atol=atol,equal_nan=False)
    dates={str(d):i for i,d in enumerate(panel.dates)};codes={str(c):i for i,c in enumerate(panel.codes)}
    before={r['date']:r for r in positions};accounts={r['date']:r for r in ledger}
    decision={r['date']:r for r in actions}
    check(len(before)==len(positions)==len(ledger),'unique_daily_snapshot')
    check(len(decision)==len(actions),'unique_decision')
    check([r['date'] for r in ledger]==[r['date'] for r in positions],'position_ledger_alignment')
    check([r['date'] for r in ledger]==sorted(accounts),'chronological_ledger')
    check([r['date'] for r in actions]==[r['date'] for r in ledger[:-1]],'one_action_each_nonterminal_day')
    check([r['date'] for r in orders]==sorted(r['date'] for r in orders),'chronological_orders')
    duplicates=Counter((r['date'],r['code']) for r in orders)
    check(all(v==1 for v in duplicates.values()),'duplicate_or_same_day_roundtrip',detail={k:v for k,v in duplicates.items() if v>1})
    grouped={}
    for number,order in enumerate(orders):
        grouped.setdefault(order['decision_date'],[]).append((number,order))
        check(order['decision_date'] in decision,'order_without_decision',order['date'],order['code'])
    # 独立依实际成交更新现金、数量、平均成本、已实现盈亏，再逐日核对BT快照。
    qty=np.zeros(panel.n);cost=np.zeros(panel.n);cash=cfg.initial_cash;oi=0;realized=0.;commissions=0.
    for account,position in zip(ledger,positions):
        date=account['date'];gi=dates[date];gross=0.
        while oi<len(orders) and (orders[oi]['date']<date if cfg.execution=='close' else orders[oi]['date']<=date):
            row=orders[oi];oi+=1
            if row['code'] not in codes or row['date'] not in dates:
                check(False,'unknown_code_or_date',row['date'],row['code']);continue
            j=codes[row['code']];buy=row['side']=='buy';sign=1 if buy else -1
            check(row['side'] in ('buy','sell'),'valid_side',row['date'],row['code'])
            check(all(np.isfinite(row[k]) for k in ('size','price','value','commission','pnl')) and min(row['size'],row['price'],row['value'])>0,
                'positive_finite_trade',row['date'],row['code'])
            check(same(row['value'],row['size']*row['price']),'notional_equals_quantity_price',row['date'],row['code'])
            check(same(row['commission'],row['value']*cfg.commission),'commission',row['date'],row['code'])
            expected_pnl=0. if buy else row['size']*(row['price']-cost[j])
            check(same(row['pnl'],expected_pnl),'realized_pnl',row['date'],row['code'],f"stored={row['pnl']} rebuilt={expected_pnl}")
            if buy:cost[j]=(qty[j]*cost[j]+row['size']*row['price'])/(qty[j]+row['size'])
            else:check(row['size']<=qty[j]+1e-7,'no_oversell',row['date'],row['code'])
            qty[j]+=sign*row['size']
            if abs(qty[j])<1e-9:cost[j]=0.
            cash-=sign*row['value']+row['commission'];realized+=expected_pnl;commissions+=row['commission'];gross+=row['value']
            check(cash>=-1e-5 and qty.min()>=-1e-7,'intraday_cash_and_holdings_nonnegative',row['date'],row['code'])
        nav=cash+float(np.dot(qty,panel.close[gi]));weights=qty*panel.close[gi]/nav
        check(same(account['nav'],nav),'daily_nav',date)
        check(same(account['cash'],cash),'daily_cash',date)
        check(same(position['quantities'],qty),'daily_quantities',date)
        # 小数份额可能留下1e-18份残量；BT保留其历史成本。对无经济仓位比较单价会误报。
        material=qty>1e-8
        check(same(np.asarray(position['cost'])[material],cost[material]),'daily_cost_basis',date)
        check(same(np.asarray(position['cost'])*qty,cost*qty),'total_cost_basis_value',date)
        check(same(position['weights'],weights),'daily_weights',date)
        check(same(account['exposure'],weights.sum()),'daily_exposure',date)
        check(same(account['total_commission'],commissions),'cumulative_commission',date)
        # 用平均成本和已实现损益对NAV做第二条独立闭合校验。
        check(same(nav,cfg.initial_cash+realized+np.dot(qty,panel.close[gi]-cost)-commissions),'pnl_nav_identity',date)
        if gross:check(same(account['turnover'],gross/account['pretrade_nav']),'reported_turnover',date)
        else:check(abs(account['turnover'])<1e-9,'zero_turnover_without_orders',date)
    check(oi==len(orders),'all_orders_applied')
    # 每个决策（含无成交）核对原始动作、目标、规则过滤和下一交易日的真实成交。
    previous_by_code={}
    for action in actions:
        date=action['date'];gi=dates[date];fill_gi=gi if cfg.execution=='close' else gi+1
        snapshot=before[date];account=accounts[date]
        q=np.asarray(snapshot['quantities'],float);c=np.asarray(snapshot['cost'],float);cash=float(account['cash'])
        prices=panel.close[fill_gi] if cfg.execution=='close' else panel.open[fill_gi]
        prev=panel.close[fill_gi-1];pre_nav=cash+float(np.dot(q,prices));current=q*prices/pre_nav
        dec_current=np.asarray(snapshot['weights'],float);target=action['target'];phase=action['phase']
        actual=grouped.get(date,[]);valid=panel.valid[gi]&panel.trade[fill_gi]
        phase_cfg=replace(cfg,deadband=0.,relative_deadband=0.) if phase=='initial_build' else cfg
        move=prices/prev-1;return1=panel.close[gi]/panel.close[gi-1]-1
        floating=np.where(q>1e-10,panel.close[gi]/np.maximum(c,1e-12)-1,np.nan)
        signed=np.zeros(panel.n)
        for _,o in actual:signed[codes[o['code']]]+=(1 if o['side']=='buy' else -1)*o['size']
        if target is None:
            check(not actual,'hold_without_orders',date);continue
        target=np.asarray(target,float);delta=target-current;dec_delta=target-dec_current
        check(target.shape==(panel.n,) and np.isfinite(target).all(),'target_shape_finite',date)
        check(target.min()>=-1e-10 and target.max()<=cfg.max_weight+1e-9 and target.sum()<=cfg.max_exposure+1e-9,'target_risk_bounds',date)
        raw=action['action']
        if raw is not None:
            raw=np.asarray(raw,float)
            check(raw.shape==(panel.n+1,) and np.isfinite(raw).all(),'raw_action_valid',date)
            # 独立校验箱约束投影最优条件，不调用action_weights作为断言依据。
            lo=np.minimum(np.maximum(dec_current-cfg.max_sector_step,0),cfg.max_weight)*panel.valid[gi]
            hi=np.minimum(dec_current+cfg.max_sector_step,cfg.max_weight)*panel.valid[gi]
            if lo.sum()>cfg.max_exposure:lo*=cfg.max_exposure/lo.sum()
            a=np.clip(raw,-1,1);desired=np.clip(dec_current.sum()+a[-1]*cfg.max_exposure_step,0,cfg.max_exposure)
            desired=np.clip(desired,lo.sum(),hi.sum());proposal=np.clip(dec_current+a[:-1]*cfg.max_sector_step,lo,hi)
            check((target>=lo-1e-8).all() and (target<=hi+1e-8).all() and abs(target.sum()-desired)<1e-8,'action_target_constraints',date)
            interior=(target>lo+1e-7)&(target<hi-1e-7);shift=proposal-target
            if interior.any():
                tau=float(np.mean(shift[interior]))
                check(same(target,np.clip(proposal-tau,lo,hi),atol=1e-7),'action_projection_optimality',date)
        expected,plan=plan_orders(q,prices,prev,valid,target,cash,phase_cfg)
        check(same(signed,expected,atol=1e-7),'execution_matches_saved_target',date,
            f'max_qty_error={float(np.max(abs(signed-expected)))}')
        # 同一市场与持仓、零RL动作的反事实，只用于诊断风险/隔夜再平衡，不衡量未来收益。
        zero_target=action_weights(np.zeros(panel.n+1),panel.valid[gi],cfg,dec_current)
        zero_sizes,_=plan_orders(q,prices,prev,valid,zero_target,cash,cfg)
        gross=sum(o['value'] for _,o in actual);fees=sum(o['commission'] for _,o in actual)
        check(gross/pre_nav<=cfg.turnover_limit+1e-8,'independent_daily_turnover_cap',date)
        post_cash=cash-sum((1 if o['side']=='buy' else -1)*o['value']+o['commission'] for _,o in actual)
        post_q=q+signed;post_nav=post_cash+float(np.dot(post_q,prices));post_weight=post_q*prices/post_nav
        check(post_cash>=-1e-5 and post_q.min()>=-1e-7,'post_batch_nonnegative',date)
        cap_active=current.sum()<=cfg.max_exposure+1e-9
        if cap_active:check(post_weight.sum()<=cfg.max_exposure+1e-8,'no_active_total_exposure_breach',date)
        for j in np.flatnonzero(signed>1e-9):check(post_weight[j]<=cfg.max_weight+1e-8,'no_buy_over_sector_cap',date,panel.codes[j])
        risk_amount=np.asarray(plan['risk_reference_by_sector'])
        risk=risk_amount>1e-10
        fs=1-(1-cfg.slippage)*(1-cfg.commission)
        post_risk_nav=pre_nav-fs*risk_amount.sum()
        post_risk=(q*prices-risk_amount)/post_risk_nav
        policy_delta=target-post_risk
        dead=abs(policy_delta)<np.maximum(phase_cfg.deadband,phase_cfg.relative_deadband*np.maximum(post_risk,target))-1e-14
        exp_delta=target.sum()-current.sum();exp_trade=np.zeros(panel.n,bool)
        if not plan['risk_unresolved']:
            check(post_weight.max()<=cfg.max_weight+1e-8,'all_sector_caps_after_cost',date)
        # 不调用风险规划器：只由账户推导全组合超限最低必要卖出。
        minimum_total=max(0.,(q.dot(prices)-cfg.max_exposure*pre_nav)/(1-cfg.max_exposure*fs))
        if current.max()<cfg.max_weight-1e-3 and minimum_total>0 and minimum_total*(1-cfg.slippage)<cfg.turnover_limit*pre_nav:
            check(same(risk_amount.sum(),minimum_total,atol=1e-5),'no_excess_global_risk_sale',date)
        target_sides=np.sign(delta)
        blocked=(~valid)|((delta>0)&(move>cfg.move_limit+1e-12))|((delta<0)&(move<-cfg.move_limit-1e-12))
        policy_day=phase=='policy'
        info=dict(date=date,fill_date=str(panel.dates[fill_gi]),phase=phase,orders=len(actual),gross=gross,
            requested_exposure_change=float(target.sum()-dec_current.sum()),execution_exposure_change=float(exp_delta),
            realized_exposure_change=float(post_weight.sum()-current.sum()),
            max_sector_delta=float(abs(dec_delta).max()),deadband_filtered=int((dead&~risk&~exp_trade).sum()),
            blocked_candidates=int((blocked&(abs(delta)>1e-9)).sum()),
            pre_exposure=float(current.sum()),post_exposure=float(post_weight.sum()),
            active_day=bool(actual),all_small=bool((abs(delta)<cfg.deadband).all()),
            zero_action_orders=int((abs(zero_sizes)>1e-10).sum()),
            actual_matches_zero_action=bool(same(signed,zero_sizes,atol=1e-7)),
            unfilled_all_deadband=bool(not actual and (dead|blocked).all()),
            turnover=gross/pre_nav,post_max_weight=float(post_weight.max()))
        days.append(info)
        for order_id,o in actual:
            j=codes[o['code']];sign=1 if o['side']=='buy' else -1
            start_issue=len(issues)
            check(o['date']==str(panel.dates[fill_gi]),'decision_fill_timing',o['date'],o['code'])
            check(o['phase']==phase,'phase_matches_action',o['date'],o['code'])
            check(valid[j],'tradable_and_features_known',o['date'],o['code'])
            check(same(o['reference_price'],prices[j]),'reference_matches_original_market',o['date'],o['code'])
            check(same(o['price'],prices[j]*(1+sign*cfg.slippage)),'fill_matches_market_and_slippage',o['date'],o['code'])
            check(not (sign>0 and move[j]>cfg.move_limit+1e-12) and not(sign<0 and move[j]<-cfg.move_limit-1e-12),
                'directional_move_limit',o['date'],o['code'])
            check(same(sign*o['size'],o['policy_size']-o['risk_size']),'risk_policy_sum',o['date'],o['code'])
            if abs(o['policy_size'])>1e-8:
                check(o['policy_size']*policy_delta[j]>-1e-9,'policy_moves_toward_target',o['date'],o['code'])
                check(not dead[j],'ordinary_deadband',o['date'],o['code'])
            if o['risk_size']<=1e-10 and phase!='initial_build':
                check(o['value']>=cfg.deadband*pre_nav-1e-5,'ordinary_minimum_notional',o['date'],o['code'])
            reason='initial_build' if phase=='initial_build' else 'risk_and_policy' if risk[j] and abs(o['policy_size'])>1e-8 else 'risk_reduction' if risk[j] else 'sector_adjustment'
            prior=previous_by_code.get(o['code']);reversal_gap=None
            if prior and prior['side']!=o['side'] and prior['phase']!='initial_build' and phase!='initial_build':
                reversal_gap=fill_gi-dates[prior['date']]
            previous_by_code[o['code']]=o
            friction=o['commission']+abs(o['price']-prices[j])*o['size']
            flags=[]
            if phase!='initial_build':
                if risk[j]:flags.append('risk_layer_trade')
                if o['value']/pre_nav<.0001:flags.append('tiny_below_1bp_NAV')
                if reversal_gap is not None and reversal_gap<=5:flags.append('reverse_within_5_sessions')
                if dec_delta[j]*sign<-1e-8:flags.append('opposite_decision_direction_after_gap')
                if abs(sign*o['size']-zero_sizes[j])<=1e-7:flags.append('also_executes_with_zero_RL_action')
            trades.append(dict(order_id=order_id,**o,reason=reason,flags=';'.join(flags),
                pretrade_nav=pre_nav,decision_weight=float(dec_current[j]),execution_weight=float(current[j]),
                target_weight=float(target[j]),post_batch_weight=float(post_weight[j]),
                decision_total_exposure=float(dec_current.sum()),target_total_exposure=float(target.sum()),
                decision_return_1=float(return1[j]),decision_pnl=float(floating[j]) if np.isfinite(floating[j]) else None,
                execution_move=float(move[j]),notional_NAV=o['value']/pre_nav,friction=friction,
                zero_action_signed_size=float(zero_sizes[j]),reverse_gap=reversal_gap,
                trade_checks_passed=len(issues)==start_issue))
    trades.sort(key=lambda r:r['order_id'])
    df=pd.DataFrame(trades);day=pd.DataFrame(days)
    policy=df[df.phase.eq('policy')] if len(df) else df
    policy_days=day[day.phase.eq('policy')] if len(day) else day
    def count(mask):return int(mask.sum())
    def share_buy(field,positive):
        if not len(policy):return None
        b=policy[policy.side.eq('buy')];valid=b[field].notna();b=b[valid]
        return float(b.loc[b[field]>0 if positive else b[field]<0,'value'].sum()/b.value.sum()) if len(b) and b.value.sum() else None
    stats=dict(orders=len(orders),initial_orders=sum(r['phase']=='initial_build' for r in orders),policy_orders=len(policy),
        days=len(ledger),policy_days=len(policy_days),active_policy_days=int(policy_days.active_day.sum()) if len(policy_days) else 0,
        issue_count=len(issues),checks_passed=not issues,
        buy_policy_orders=count(policy.side.eq('buy')) if len(policy) else 0,sell_policy_orders=count(policy.side.eq('sell')) if len(policy) else 0,
        policy_gross=float(policy.value.sum()) if len(policy) else 0.,policy_cost=float(policy.friction.sum()) if len(policy) else 0.,
        reasons=dict(Counter(policy.reason)) if len(policy) else {},
        tiny_policy_orders=count(policy.notional_NAV<.0001) if len(policy) else 0,
        reverse_5d=count(policy.reverse_gap.le(5)) if len(policy) else 0,
        reverse_5d_friction=float(policy.loc[policy.reverse_gap.le(5),'friction'].sum()) if len(policy) else 0.,
        risk_sell_count=count(policy.risk_size.gt(1e-10)) if len(policy) else 0,
        ordinary_sell_count=count(policy.policy_size.lt(-1e-10)) if len(policy) else 0,
        identical_zero_action_orders=sum('also_executes_with_zero_RL_action' in r['flags'] for r in trades),
        opposite_after_gap=sum('opposite_decision_direction_after_gap' in r['flags'] for r in trades),
        buy_on_down_notional_share=share_buy('decision_return_1',False),buy_underwater_notional_share=share_buy('decision_pnl',False),
        sell_profitable_notional_share=float(policy.loc[policy.side.eq('sell')&policy.decision_pnl.gt(0),'value'].sum()/policy.loc[policy.side.eq('sell'),'value'].sum()) if len(policy) and policy.side.eq('sell').any() else None,
        ordinary_sell_profitable_share=float((-policy.loc[policy.policy_size.lt(-1e-10)&policy.decision_pnl.gt(0),'policy_size']*policy.loc[policy.policy_size.lt(-1e-10)&policy.decision_pnl.gt(0),'price']).sum()/(-policy.loc[policy.policy_size.lt(-1e-10),'policy_size']*policy.loc[policy.policy_size.lt(-1e-10),'price']).sum()) if len(policy) and policy.policy_size.lt(-1e-10).any() else None,
        no_trade_days_all_small=int((~policy_days.active_day & policy_days.all_small).sum()) if len(policy_days) else 0,
        mean_exposure=float(np.mean([r['exposure'] for r in ledger])),max_exposure=float(max(r['exposure'] for r in ledger)),
        max_sector_weight=float(max(max(r['weights']) for r in positions)),
        days_exposure_above_cap=sum(r['exposure']>cfg.max_exposure+1e-8 for r in ledger),
        days_exposure_below_80=sum(r['exposure']<.8 for r in ledger),
        max_daily_turnover=max(r['turnover'] for r in ledger),
        min_policy_trade=float(policy.value.min()) if len(policy) else None,
        max_policy_trade=float(policy.value.max()) if len(policy) else None,
        policy_below_1_currency=count(policy.value<1) if len(policy) else 0,
        tiny_notional_share=float(policy.loc[policy.notional_NAV<.0001,'value'].sum()/policy.value.sum()) if len(policy) else None,
        risk_sell_notional=float((policy.risk_size*policy.price).sum()) if len(policy) else 0.,
        floating_dust_snapshots=sum(bool(((np.abs(np.array(r['quantities']))<1e-8)&(np.array(r['quantities'])!=0)).any()) for r in positions))
    return stats,trades,days,issues


def render_run(path,key,stats,trades,issues):
    # 嵌入数据，不依赖服务器；浏览器逐页展示，搜索只筛选本运行全部成交。
    payload=json.dumps(trades,ensure_ascii=False,allow_nan=False,default=str).replace('<','\\u003c')
    title=html.escape(key)
    text='''<!doctype html><html lang="zh"><meta charset="utf-8"><title>逐笔交易审计</title>
<style>body{font:14px system-ui;margin:24px;background:#fafafa}input{padding:8px;width:400px}table{border-collapse:collapse;background:white;font-size:12px}td,th{padding:7px;border:1px solid #ddd;white-space:nowrap}th{position:sticky;top:0;background:#eef2f6}button{margin:10px;padding:7px}h1{font-size:20px}.scroll{overflow:auto;max-height:78vh}</style>
<h1>TITLE</h1><p>核对摘要 SUMMARY</p><p>搜索代码、日期、buy/sell、reason或flags。initial_build=初始建仓；risk_reduction=风险约束卖出；risk_and_policy=必要风控和普通调仓共同卖出。标记是诊断提示，不等同执行错误。</p>
<input id="q" placeholder="搜索全部成交，例如881101 或 risk_reduction"><button id="prev">上一页</button><button id="next">下一页</button><span id="status"></span><div class="scroll"><table><thead id="head"></thead><tbody id="body"></tbody></table></div>
<script>const rows=PAYLOAD;const cols=['order_id','decision_date','date','code','side','phase','value','price','size','commission','pnl','decision_return_1','decision_pnl','decision_weight','target_weight','post_batch_weight','reason','flags','trade_checks_passed'];
const names=['序号','决策日','成交日','板块','方向','阶段','成交额','成交价','份额','手续费','已实现毛盈亏','决策日涨跌','决策时浮盈亏','决策仓位','目标仓位','成交批次后仓位','执行原因','行为提示','单笔检查'];let page=0,filtered=rows;
function render(){document.getElementById('head').replaceChildren();const tr=document.createElement('tr');names.forEach(n=>{const th=document.createElement('th');th.textContent=n;tr.append(th)});document.getElementById('head').append(tr);const body=document.getElementById('body');body.replaceChildren();filtered.slice(page*100,(page+1)*100).forEach(r=>{const tr=document.createElement('tr');cols.forEach(k=>{const td=document.createElement('td');const v=r[k];td.textContent=v===null?'—':typeof v==='number'?(k.includes('weight')||k.includes('return_')||k==='decision_pnl'?(v*100).toFixed(4)+'%':k==='order_id'?v:v.toFixed(4)):String(v);tr.append(td)});body.append(tr)});document.getElementById('status').textContent=`共${filtered.length}笔，第${page+1}/${Math.max(1,Math.ceil(filtered.length/100))}页`;}
document.getElementById('q').oninput=e=>{let s=e.target.value.toLowerCase();filtered=rows.filter(r=>JSON.stringify(r).toLowerCase().includes(s));page=0;render()};document.getElementById('prev').onclick=()=>{page=Math.max(0,page-1);render()};document.getElementById('next').onclick=()=>{page=Math.min(Math.max(0,Math.ceil(filtered.length/100)-1),page+1);render()};render();</script></html>'''
    text=text.replace('TITLE',title).replace('SUMMARY',html.escape(f"全部{stats['orders']}笔；建仓后{stats['policy_orders']}笔；执行问题{len(issues)}项")).replace('PAYLOAD',payload)
    path.write_text(text,encoding='utf-8')


def run():
    OUT.mkdir(parents=True,exist_ok=True);runs=discover();panel=Panel(DEST);summary=[];all_issues=[]
    for r in runs:
        folder=OUT/r['key'];folder.mkdir(exist_ok=True)
        stats,trades,days,issues=review(r['folder'],panel,r['config'])
        meta={k:v for k,v in r.items() if k not in ('config','folder')}
        row={**meta,'execution':r['config'].execution,'source':str(r['folder']),**stats};summary.append(row)
        pd.DataFrame(trades).to_parquet(folder/'trades.parquet',index=False)
        pd.DataFrame(days).to_parquet(folder/'decisions.parquet',index=False)
        write_json(folder/'summary.json',row);write_json(folder/'issues.json',issues)
        write_json(folder/'source_hashes.json',{p.name:sha(p) for p in r['folder'].glob('*.parquet')})
        render_run(folder/'trades.html',r['key'],stats,trades,issues)
        all_issues.extend(dict(run=r['key'],**i) for i in issues)
        print(dict(run=r['key'],orders=stats['orders'],policy_orders=stats['policy_orders'],issues=len(issues)),flush=True)
    write_json(OUT/'summary.json',summary);write_json(OUT/'issues.json',all_issues)
    pd.DataFrame(summary).to_parquet(OUT/'summary.parquet',index=False)
    write_json(OUT/'scope.json',dict(runs=len(runs),orders=sum(r['orders'] for r in summary),days=sum(r['days'] for r in summary),
        source_dataset=str(DEST),panel_sha256=sha(DEST/'panel.npz'),issue_count=len(all_issues),
        note='审计v5全部模型检查点、旧权重迁移、后期复核和同执行基线；续训/接口另行验收。不包含未保存逐笔日志的随机训练episode。不同回放可重复同一交易，不是独立市场样本。'))
    print(dict(done=True,runs=len(runs),orders=sum(r['orders'] for r in summary),issues=len(all_issues)),flush=True)


if __name__=='__main__':run()
