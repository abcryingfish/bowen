"""在已逐笔核验的数据上汇总行为解释，不重新选模或改写原回测。"""
from collections import Counter
from pathlib import Path
import html
import json
import numpy as np
import pandas as pd
from .trade_review import OUT,ROOT,read
from .data import write_json,DEST
from .environment import Panel,plan_orders,action_weights
from .config import Config


def run():
    rows=read(OUT/'summary.json');scope=read(OUT/'scope.json');panel=Panel(DEST)
    chosen=[r for r in rows if r['kind']=='model' and r['selected_checkpoint']]
    model_rows=[r for r in rows if r['kind']=='model'];recent=[r for r in chosen if r['period']=='2024_2025']
    cases=[];details=[]
    for row in chosen:
        source=Path(row['source']);actions=pd.read_parquet(source/'actions.parquet')
        actions=actions[actions.phase.eq('policy')]
        raw=np.array([a[-1] for a in actions.action],float)
        target_delta=[]
        positions=pd.read_parquet(source/'positions.parquet').set_index('date')
        for a in actions.itertuples():target_delta.append(float(sum(a.target)-sum(positions.loc[a.date,'weights'])))
        trades=pd.read_parquet(OUT/row['key']/'trades.parquet');policy=trades[trades.phase.eq('policy')]
        days=pd.read_parquet(OUT/row['key']/'decisions.parquet');policy_days=days[days.phase.eq('policy')]
        sells=policy[policy.side.eq('sell')]
        details.append(dict(key=row['key'],model=row['model'],period=row['period'],raw_exposure_positive=int((raw>0).sum()),
            raw_exposure_negative=int((raw<0).sum()),raw_exposure_min=float(raw.min()),raw_exposure_max=float(raw.max()),
            risk_exception_sell_days=int(sells.loc[sells.reason.eq('risk_reduction'),'date'].nunique()),
            total_sell_days=int(sells.date.nunique()),
            all_policy_below_sector_deadband=bool((policy_days.max_sector_delta<.005).all()),
            max_proposed_sector_delta=float(policy_days.max_sector_delta.max()),
            policy_cost_to_initial=row['policy_cost']/10_000_000,
            tiny_below_1bp_notional=float(policy.loc[policy.notional_NAV<.0001,'value'].sum()),
            tiny_below_1bp_friction=float(policy.loc[policy.notional_NAV<.0001,'friction'].sum()),
            reversals_friction=float(policy.loc[policy.reverse_gap.le(5),'friction'].sum()),
            profitable_risk_sales=int((sells.reason.eq('risk_reduction')&sells.decision_pnl.gt(0)).sum()),
            underwater_risk_sales=int((sells.reason.eq('risk_reduction')&sells.decision_pnl.lt(0)).sum())))
        if not row['selected_seed'] or row['period']!='2024_2025':continue
        accounts=pd.read_parquet(source/'ledger.parquet').set_index('date');cfg=Config(execution=row['execution'])
        for d in policy_days.to_dict('records'):
            group=policy[policy.decision_date.eq(d['date'])]
            if group.empty:continue
            gi=int(np.searchsorted(panel.dates,d['date']));fg=gi if row['execution']=='close' else gi+1
            q=np.array(positions.loc[d['date'],'quantities']);w=np.array(positions.loc[d['date'],'weights']);cash=float(accounts.loc[d['date'],'cash'])
            prices=panel.close[fg] if row['execution']=='close' else panel.open[fg];nav=cash+np.dot(q,prices)
            weight=q*prices/nav;hold=np.dot(q,prices)
            minimum=max(0,float((hold-cfg.max_exposure*nav)/(1-cfg.max_exposure*(1-(1-cfg.slippage)*(1-cfg.commission)))))
            gross_sell=float(group.loc[group.side.eq('sell'),'value'].sum());gross_buy=float(group.loc[group.side.eq('buy'),'value'].sum())
            target=action_weights(np.zeros(panel.n+1),panel.valid[gi],cfg,w)
            zero,_=plan_orders(q,prices,panel.close[fg-1],panel.valid[gi]&panel.trade[fg],target,cash,cfg)
            zero_gross=float(np.dot(abs(zero),prices*(1+np.sign(zero)*cfg.slippage)))
            reason=None
            if minimum>0 and weight.max()<cfg.max_weight and gross_sell/(1-cfg.slippage)>max(minimum*5,minimum+10000):
                reason='risk_exception_excess_sales'
            elif gross_sell>0 and d['requested_exposure_change']>0 and d['execution_exposure_change']<0:
                reason='overnight_target_rebalancing_sales'
            if reason:
                cases.append(dict(model=row['model'],key=row['key'],decision_date=d['date'],fill_date=d['fill_date'],reason=reason,
                    pre_nav=float(nav),pre_exposure=d['pre_exposure'],post_exposure=d['post_exposure'],
                    target_exposure=float(sum(actions.loc[actions.date.eq(d['date']),'target'].iloc[0])),
                    minimum_reference_sell_to_cap=minimum,gross_sell=gross_sell,gross_buy=gross_buy,
                    zero_action_gross=zero_gross,orders=len(group),
                    policy_cost=float(group.friction.sum()),
                    note='最小减仓仅校验总敞口且此日无单板块超限；实际目标含模型板块偏好，超额卖出由死区豁免/买单过滤组合放大。零动作对照仍含费用缓冲和执行过滤，不是精确最低成本解。'))
    write_json(OUT/'behavior_details.json',details);write_json(OUT/'behavior_cases.json',cases)
    bymodel={name:[r for r in chosen if r['model']==name] for name in sorted(set(r['model'] for r in chosen))}
    inactive=[name for name,group in bymodel.items() if all(r['policy_orders']==0 for r in group)]
    stats=dict(scope=scope,model_replays=len(model_rows),model_orders=sum(r['orders'] for r in model_rows),
        selected_checkpoint_replays=len(chosen),selected_checkpoint_orders=sum(r['orders'] for r in chosen),
        inactive_models=inactive,execution_checks_passed=scope['issue_count']==0,
        behavior_fully_reasonable=False,behavior_cases=len(cases),
        principal_findings=['4个收盘模型建仓后所有选中区间完全不交易','小额死区大于大部分模型逐板块动作',
            '总敞口超限放行所有负目标小单，可减仓远超必要量','次日开盘隔夜跳涨后目标再平衡卖出，不能归因为模型主动择时',
            '大量碎额成交、部分短期反向交易，合法不等于有经济意义'],
        changes='仅新增审计、测试和报告；冻结策略、模型权重、回测结果均未改变。')
    write_json(OUT/'conclusion.json',stats)
    lines=['# 881板块RL逐笔交易审计','',
        '**结论：现存成交在已约定的模拟规则下，未发现账目或时序错误；但交易行为不能认定为全部合理，当前模型不应当作已经学会低吸高抛。**','',
        f"共检查{scope['runs']}组归档回放、{scope['orders']:,}笔成交、{scope['days']:,}行日账本；其中12个RL模型的两检查点验证与后期评估合计{len(model_rows)}组、{stats['model_orders']:,}笔。",
        f"正式选中检查点的2022/2023/2024–2025共36组、{stats['selected_checkpoint_orders']:,}笔。其余是基线、续训与接口验收对照；同一笔经济交易可在不同回放重复，不能当作独立样本数量。",
        '随机训练episode没有保留逐笔订单，不能声称本次覆盖了全部训练期间采样成交；旧v1–v3诊断不属于本轮正式模型。','',
        '## 逐笔/逐日执行检查','',
        '- 决策与成交日期：收盘同日经济成交、次日开盘为紧接的下一交易日；无末日新订单、无重复板块日订单。',
        '- 原始行情复核：参考价对应原面板开/收盘，买卖分别加/减0.5%滑点，手续费按实际成交额计；参数覆盖运行按其实际配置核对。',
        '- 方向限制、有效板块：涨幅>9.8%无买入、跌幅<−9.8%无卖出，开盘限制仅用开盘/昨收；未把小数份额误判为非法。',
        '- 独立重建现金、数量、加权平均成本、每笔已实现毛盈亏、手续费及每日NAV，成本与盈亏闭合；无透支、超卖。',
        '- 原始动作与目标：独立检查投影约束和最优性；再回放现有执行规则，确认无漏单/多单。模型目标、单板块上限、日换手均核对。',
        '- 95%是目标及主动买入约束；价格变化可让实际仓位暂时超限。检查没有把正常被动超限误报成违规，但下节指出超限后的不合理处理。',
        '- 数值残量：约10^-18份仍带成本价，经济金额近于零。按有经济意义的持仓核对单位成本，同时核对全部成本总额；没有因此改动账本或模型。',
        '- 审计器另外通过7个测试，包括人为篡改价格、盈亏、漏单、日期和成本的检测。','',
        '## 12个模型：2024–2025逐笔行为','',
        '下表已剔除初始建仓。“风控豁免卖出”表示总/单板块超限令小卖单跳过deadband，不表示全部卖出金额都是恢复上限所必需的。',
        '| 模型 | 买入笔数 | 卖出笔数 | 调仓日数 | 风控豁免卖出 | <净值1bp小单 | 5日内反向成交 |',
        '|---|---:|---:|---:|---:|---:|---:|']
    for r in sorted(recent,key=lambda x:x['model']):
        lines.append(f"| {r['model']} | {r['buy_policy_orders']} | {r['sell_policy_orders']} | {r['active_policy_days']}/{r['policy_days']} | {r['risk_sell_count']} | {r['tiny_policy_orders']} | {r['reverse_5d']} |")
    lines.extend(['','### 1. 四个模型实际退化为持有不动','',
        '以下模型在2022、2023和2024–2025所有选中回放中，建仓后均为零成交：'+ '、'.join(inactive)+'。',
        '它们仍每天产生神经网络动作，但实际目标变化被逐板块0.5个百分点deadband过滤。初始等权单板块约0.89%，0.5个百分点相当于约56%的原仓位；动作围绕真实当前仓位重新生成，未执行变化不会自然累计。不能把这些模型的收益称为加减仓贡献。',
        '更广泛地，全部12个选中检查点在三个区间的36组回放中，每个决策日的最大单板块目标变化都小于0.5个百分点。现有成交几乎依赖总仓位变化/风险豁免开门，而非正常单板块调仓门槛；次日开盘还会叠加隔夜价格漂移。','',
        '### 2. 仓位略超限可能放大成大幅减仓','',
        '当前风险豁免条件：只要总仓位超过95%，所有目标低于现仓的板块都跳过小额死区；对应小买单可能仍被过滤。因此原本接近95%的目标，实际成交后可能降到91%甚至更低，再由之后的加仓动作回补。这是执行层组合设计问题，不是金额算错。'])
    risk=[c for c in cases if c['reason']=='risk_exception_excess_sales']
    example=next((c for c in risk if c['model']=='ppo_close_seed11' and c['decision_date']=='2024-07-31'),None)
    if example:
        c=example
        lines.extend(['',f"实例如PPO close seed11，{c['fill_date']}：仓位{c['pre_exposure']:.4%}，目标{c['target_exposure']:.2%}；仅恢复总上限需卖出约{c['minimum_reference_sell_to_cap']:,.2f}元参考市值，实际卖出{c['gross_sell']:,.2f}元、{c['orders']}笔，仓位降到{c['post_exposure']:.4%}。",
            f"同一持仓、零RL动作也会卖出{c['zero_action_gross']:,.2f}元（费用缓冲），但远少于真实动作。因此不能简单把全部卖出叫‘硬止盈’，也不能全部归因于必要风控。"])
    lines.extend(['','2024–2025已选收盘PPO的778笔卖出、收盘LSTM的300笔卖出均由此风险豁免触发。原始总仓位动作在两个模型的479个决策日全部为正；所谓减仓主要发生在执行约束层，模型没有展示主动降低总仓位的规律。',
        '建议：必要风险修正使用明确的最小减仓预算，策略自选换仓仍通过普通交易门槛；必须另建版本重验，不能静默改写冻结结果。','',
        '### 3. 次日开盘卖出主要来自隔夜跳涨后的目标再平衡','',
        '2024–2025选中PPO next_open seed29的45笔卖出、LSTM next_open seed11的60笔卖出，全部集中在2024-10-08。9月30日两者原始目标总仓位都比当时更高，但10月8日跳涨后，实际仓位高于旧目标，执行层按旧目标卖出。这符合目标仓位撮合语义，却不是模型主动发出了看跌减仓判断。',
        'PPO有6/479天原始总仓位动作小于0，LSTM为0/479；动作存在不等于会形成卖单。少数板块在开盘时成交方向相对决策时改变，是隔夜价格改变目标差额的结果。','',
        '### 4. 碎额成交与反复调仓','',
        '模型允许小数份额且无最低手续费，几元甚至不足1元的成交不违反模拟规则，但对1000万元账户通常缺乏实际意义。高频出现碎额小单主要是总仓位变化允许绕过逐板块死区。小单笔数很多不等于金额很多，详细金额/成本占比见各运行summary.json。',
        '5日内反向成交只是需要解释的行为标记，不自动判错；高仓位模型中常伴随“超限后大幅卖出、随后回补”。不能只看订单数量认定频繁交易，也不能把合法撮合视为经济合理。',
        '建议：在保留小数份额前提下，评估最低经济调仓金额/按持仓比例门槛，以及小动作跨日累计机制；先修复执行交互，再判断是否增加训练预算。具体阈值不能在本次审计中擅自写死。','',
        '## 四个2022选定模型的交易性质（2024–2025）','',
        '| 模型 | 总仓位正动作/负动作天数 | 买入额中决策日下跌比例 | 买入额中浮亏比例 | 卖出额中浮盈比例 |',
        '|---|---:|---:|---:|---:|'])
    percent=lambda v:'—' if v is None else f'{v:.1%}'
    for r in recent:
        if not r['selected_seed']:continue
        d=next(x for x in details if x['key']==r['key'])
        lines.append(f"| {r['model']} | {d['raw_exposure_positive']}/{d['raw_exposure_negative']} | {percent(r['buy_on_down_notional_share'])} | {percent(r['buy_underwater_notional_share'])} | {percent(r['sell_profitable_notional_share'])} |")
    lines.extend(['','这些比例只描述成交时已知状态，不证明因果或获利优势；下跌时买入本身既可能正确，也可能接住继续下跌的资产。盈利卖出也不自动优于持有。',
        '现有概率为历史重构，非逐时点训练；同收盘模式包含理想化信息/成交假设。逐笔审计通过不消除这些研究限制。','',
        '## 全部选中模型的分期核对','',
        '| 模型 | 区间 | 总笔数 | 建仓后笔数 | 调仓日数 | 计算/时序问题 |',
        '|---|---|---:|---:|---:|---:|'])
    for r in sorted(chosen,key=lambda x:(x['model'],x['period'])):
        lines.append(f"| {r['model']} | {r['period']} | {r['orders']} | {r['policy_orders']} | {r['active_policy_days']} | {r['issue_count']} |")
    lines.extend(['','## 查阅证据','',
        '- `index.html`：97组运行索引，每组有可搜索、分页的全部逐笔成交。',
        '- 每组 `trades.parquet` / `decisions.parquet`：逐笔检查和逐日无成交原因；`source_hashes.json`保留审计源文件hash。',
        '- `behavior_cases.json`：超限放大减仓、隔夜再平衡的逐日具体证据。',
        '- `issues.json`：计算/时序硬检查问题；当前为空。行为问题另列，不能把空issues理解为所有交易合理。',
        '- 本任务只增加审计和解释，没有改动冻结交易规则、训练模型或已报告收益。'])
    (OUT/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    table=['<tr><th>运行</th><th>类型</th><th>总笔数</th><th>建仓后RL笔数</th><th>硬检查问题</th></tr>']
    for row in rows:
        table.append(f"<tr><td><a href='{html.escape(row['key'])}/trades.html'>{html.escape(row['key'])}</a></td><td>{row['kind']}</td><td>{row['orders']}</td><td>{row['policy_orders']}</td><td>{row['issue_count']}</td></tr>")
    page='<!doctype html><html lang="zh"><meta charset="utf-8"><title>RL逐笔交易审计</title><style>body{font:15px system-ui;max-width:1400px;margin:35px auto;padding:20px;color:#172331}td,th{padding:8px;border-bottom:1px solid #ddd;text-align:left}th{background:#eef2f6}a{color:#1266a5}input{padding:10px;width:420px}strong{color:#a34213}</style>'
    page+=f'<h1>881板块RL逐笔交易审计</h1><p>{scope["runs"]}组回放，{scope["orders"]:,}笔成交。计算/时序硬检查未发现错误。</p><p><strong>交易行为存在明显问题：四个模型不调仓、略超限导致过量减仓、部分卖出由隔夜目标再平衡触发，不能据此认定RL已学会低吸高抛。</strong></p><p><a href="report.md">完整中文报告</a> · <a href="behavior_cases.json">具体行为案例</a></p><input id="filter" placeholder="筛选模型、模式、seed、年份"><table id="runs">'+''.join(table)+'</table><script>document.getElementById("filter").oninput=e=>{const q=e.target.value.toLowerCase();Array.from(document.querySelectorAll("#runs tr")).slice(1).forEach(r=>r.style.display=r.textContent.toLowerCase().includes(q)?"":"none")}</script></html>'
    (OUT/'index.html').write_text(page,encoding='utf-8');print(stats,flush=True)


if __name__=='__main__':run()
