"""汇总冻结历史复核与可交付验证；统计区间仅作描述，不重新选模型。"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlencode
import numpy as np
import pandas as pd
import mlflow
from .research import ROOT,read
from .data import write_json
from .archive_helpers import TRACKING


def intervals(frame):
    nav=frame.nav.to_numpy(float);base=frame.benchmark_nav.to_numpy(float)
    x=np.diff(np.log(nav))-np.diff(np.log(base));n=len(x)
    rng=np.random.default_rng(20260922);samples=[];block=20
    for _ in range(2000):
        starts=rng.integers(0,n,size=(n+block-1)//block)
        idx=((starts[:,None]+np.arange(block))%n).ravel()[:n]
        samples.append(float(x[idx].mean()*252))
    lo,hi=np.quantile(samples,[.025,.975])
    return dict(annual_excess_log_mean=float(x.mean()*252),lo=float(lo),hi=float(hi),block_days=block,
        method='2000次20日循环块重采样，窗口/选择偏差未校正，历史描述区间')


def run():
    root=ROOT/'review';rows=pd.DataFrame(read(root/'summary.json'));training=read(ROOT/'training_summary.json')
    frozen=read(ROOT/'frozen_selection_2023.json');baseline=read(root/'full90_baseline.json')
    pd.DataFrame([dict(key=x['key'],algorithm=x['algorithm'],mode=x['mode'],seed=x['seed'],cf=x['cf'],
        selected_steps=x['selected_steps'],execution_calibration=x.get('execution_calibration',False),
        selected_2023=x['key']==frozen[x['mode']],**x['validation']) for x in training]).to_csv(
            root/'validation_selection.csv',index=False,encoding='utf-8-sig')
    published_by_key={x['key']:x for x in read(root/'published.json')}
    pd.DataFrame([dict(model=x['key'],model_bundle=x['folder'],
        mlflow_url=f"http://127.0.0.1:5000/#/experiments/{read(ROOT/'mlflow.json')['experiment_id']}/runs/{x['run_id']}",
        frontend_run_tag=published_by_key[x['key']]['run_tag'],
        **{name:str(root/x['key']/'continuous'/filename) for name,filename in (
            ('holding_cycles','sector_holding_cycles.csv'),('yearly_metrics','yearly_metrics.csv'),
            ('daily_ledger','ledger.csv'),('transactions','orders.csv'))}) for x in training]).to_csv(
                root/'delivery_index.csv',index=False,encoding='utf-8-sig')
    (root/'CSV字段说明.md').write_text(
        '# CSV字段说明\n\n'
        '- delivery_index.csv逐模型列出持仓周期、年度指标、每日账本、逐笔交易和MLflow入口。\n'
        '- yearly_metrics、ledger、summary中的收益率、回撤、exposure/仓位和换手率用小数：0.08代表8%。model_comparison的_pct列已乘100，_pp列为百分点差。\n'
        '- summary的2024_2025与2026_01_08是分别从现金重新建仓的独立回测；continuous连续持仓跨年。索引中的yearly_metrics按连续账本切年，不在年初重新选20板块，二者不可混为同一年度结果。\n'
        '- sector_holding_cycles的一行是某板块从首次建仓到完全清仓的一次事件，部分加减仓不另开事件。holding_calendar_days为自然日，holding_trading_days为交易日间隔。\n'
        '- status=closed表示完全清仓；open表示截至valuation_date仍持有，exit_date留空。未满一月的期末未清仓事件不等于提前清仓。\n'
        '- realized_net_pnl为已实现含费盈亏，unrealized_net_pnl为剩余持仓含已发生费用浮盈亏，net_pnl为两者之和；金额单位为模拟账户货币单位。滑点已经包含于成交价。未来平仓费用尚未发生，未预扣。\n'
        '- return_on_cost=net_pnl/累计买入金额，反复加仓时不是年化收益或资金加权收益；不要与组合收益率混用。\n'
        '- 普通减仓与必要风控按policy_size/risk_size区分；初始建仓另列。两类金额以实际成交份额拆分。\n'
        '- close逐日账本是当日决策前快照，成交在下一次BT推进确认；next_open账本含当天开盘成交。前端摘要也保留此时序说明。\n',encoding='utf-8')
    summary=[];details=[]
    for item in training:
        dest=root/item['key']/'continuous';m=read(dest/'metrics.json');audit=read(dest/'audit.json')
        actions=pd.read_parquet(dest/'actions.parquet');actions=actions[actions.phase.eq('policy')]
        positions=pd.read_parquet(dest/'positions.parquet');before={r['date']:np.asarray(r['weights']) for r in positions.to_dict('records')}
        execution_events=[];codes=read(Path(item['folder'])/'feature_schema.json')['codes']
        for day in pd.read_parquet(dest/'ledger.parquet').to_dict('records'):
            suppressed=day.get('budget_cycle_suppressed')
            if isinstance(suppressed,(list,np.ndarray)) and len(suppressed):
                execution_events.append(dict(date=day['date'],suppressed_count=len(suppressed),
                    codes=','.join(codes[int(i)] for i in suppressed),reason='ordinary order toggles at cost/budget threshold; risk sales retained'))
        pd.DataFrame(execution_events,columns=['date','suppressed_count','codes','reason']).to_csv(dest/'execution_repair_events.csv',index=False,encoding='utf-8-sig')
        raw=np.asarray(actions.action.to_list(),float)
        quantities={};small_relative_orders=0;ordinary_orders_with_position=0
        for order in pd.read_parquet(dest/'orders.parquet').to_dict('records'):
            old=quantities.get(order['code'],0.)
            if order['phase']=='policy' and order['risk_size']<=1e-9 and old>1e-8:
                ordinary_orders_with_position+=1
                small_relative_orders+=order['size']<.1*old-1e-8
            quantities[order['code']]=old+(1 if order['side']=='buy' else -1)*order['size']
        delta=np.array([np.abs(np.asarray(r['target'])-before[r['date']]) for r in actions.to_dict('records')])
        action_stats=dict(decisions=len(actions),sector_action_abs_max=float(np.abs(raw[:,:-1]).max()),
            sector_action_abs_mean=float(np.abs(raw[:,:-1]).mean()),exposure_action_abs_mean=float(np.abs(raw[:,-1]).mean()),
            requested_total_change_mean=float(delta.sum(axis=1).mean()),days_requested_any_02pct=int((delta.max(axis=1)>=.002).sum()),
            ordinary_executions=audit['ordinary_orders'],
            ordinary_orders_with_position=ordinary_orders_with_position,
            execution_repair_days=len(execution_events),
            executed_below10pct_of_prior_position=small_relative_orders,
            caveat='动作/目标与实际成交均记录；低于门槛不代表正确判断不交易。')
        write_json(dest/'action_diagnostics.json',action_stats)
        ci=intervals(pd.read_parquet(dest/'ledger.parquet'))
        ledger=pd.read_parquet(dest/'ledger.parquet');initial_date=read(dest/'initial_build.json')['date']
        active=ledger[ledger.date.gt(initial_date)]
        low=active.exposure<.7;high=active.exposure>.9
        write_json(dest/'exposure_compliance.json',dict(after_initial_build_days=len(active),
            below70_days=int(low.sum()),above90_days=int(high.sum()),
            below70_in_risk_mode=int((low&active.risk_mode).sum()),
            below70_normal_mode=int((low&~active.risk_mode).sum()),
            minimum_exposure=float(active.exposure.min()),maximum_exposure=float(active.exposure.max()),
            explanation='实际收盘仓位；初始建仓单列。目标约束不等于市场波动后实际仓位保证，普通不足不自动归类成风险例外。'))
        details.append(dict(key=item['key'],**ci))
        summary.append(dict(key=item['key'],algorithm=item['algorithm'],selected_steps=item['selected_steps'],mode=item['mode'],cf=item['cf'],extension=item.get('execution_calibration',False),seed=item['seed'],selected_2023=item['key']==frozen[item['mode']],
            return_pct=m['total_return']*100,excess_pp=m['excess_total_return']*100,dd_pct=m['max_drawdown']*100,
            exposure_pct=m['mean_exposure']*100,cost_pct=m['total_cost_to_initial']*100,policy_orders=audit['ordinary_orders'],
            dd_improvement_pp=(m['benchmark_max_drawdown']-m['max_drawdown'])*100,
            accepted=m['mean_exposure']>=.7 and m['max_drawdown']<=.3,ci_lo=ci['lo'],ci_hi=ci['hi']))
    write_json(root/'statistical_review.json',details)
    df=pd.DataFrame(summary);df.to_csv(root/'model_comparison.csv',index=False,encoding='utf-8-sig')
    groups=df.groupby(['algorithm','mode','cf','extension']).agg(seeds=('seed','nunique'),models=('key','count'),median_excess_pp=('excess_pp','median'),worst_excess_pp=('excess_pp','min'),
        accepted=('accepted','sum'),median_dd_pct=('dd_pct','median'),median_policy_orders=('policy_orders','median')).reset_index()
    groups.to_csv(root/'seed_groups.csv',index=False,encoding='utf-8-sig')
    pairs=[]
    for ident,g in df[~df.extension].groupby(['algorithm','mode','seed']):
        if len(g)!=2 or set(g.cf)!={False,True}:continue
        a=g[~g.cf].iloc[0];b=g[g.cf].iloc[0]
        pairs.append(dict(algorithm=ident[0],mode=ident[1],seed=int(ident[2]),baseline_steps=int(a.selected_steps),cf_steps=int(b.selected_steps),
            cf_return_delta_pp=float(b.return_pct-a.return_pct),cf_drawdown_improvement_pp=float(a.dd_pct-b.dd_pct),
            cf_exposure_delta_pp=float(b.exposure_pct-a.exposure_pct),cf_cost_delta_pp=float(b.cost_pct-a.cost_pct),
            cf_ordinary_order_delta=int(b.policy_orders-a.policy_orders)))
    pd.DataFrame(pairs).to_csv(root/'paired_counterfactual_comparison.csv',index=False,encoding='utf-8-sig')
    matched_validation=[]
    for source in training:
        if source['cf'] or source.get('execution_calibration'):continue
        counterpart=next((x for x in training if x['cf'] and not x.get('execution_calibration') and
            all(x[k]==source[k] for k in ('algorithm','mode','seed'))),None)
        if counterpart is None:continue
        originals={x['steps']:x['metrics'] for x in read(Path(source['folder'])/'checkpoints.json')}
        for checkpoint in read(Path(counterpart['folder'])/'checkpoints.json'):
            steps=checkpoint['steps'];a=originals[steps];b=checkpoint['metrics']
            matched_validation.append(dict(algorithm=source['algorithm'],mode=source['mode'],seed=source['seed'],steps=steps,
                cf_return_delta_pp=100*(b['total_return']-a['total_return']),
                cf_drawdown_improvement_pp=100*(a['max_drawdown']-b['max_drawdown']),
                cf_exposure_delta_pp=100*(b['mean_exposure']-a['mean_exposure'])))
    pd.DataFrame(matched_validation).to_csv(root/'validation_same_steps_counterfactual.csv',index=False,encoding='utf-8-sig')
    lines=['# RLv11 仓位管理研究结果','',
        '沿用v10的2019–2022训练权重和2023冻结选型；v11只修复执行费用振荡，没有重训或后期重选。2024–2026年8月为冻结历史复核，非盲测。每侧0.5%滑点+0.03%佣金已扣。主基准是完全相同初始20板块等权买入持有。', '',
        '| 模型 | 累计收益% | 超额百分点 | 最大回撤% | 平均仓位% | 普通成交笔数 |',
        '|---|---:|---:|---:|---:|---:|']
    for r in summary:
        label=r['key']+('（2023选定）' if r['selected_2023'] else '')
        lines.append(f"|{label}|{r['return_pct']:.2f}|{r['excess_pp']:.2f}|{r['dd_pct']:.2f}|{r['exposure_pct']:.2f}|{r['policy_orders']}|")
    lines+=['','## 冻结候选验收','']
    for r in summary:
        if not r['selected_2023']:continue
        support=r['accepted'] and r['excess_pp']>0 and r['dd_improvement_pp']>0 and r['ci_lo']>0 and r['policy_orders']>0
        lines.append(f"- {r['key']}：{'支持进一步前向模拟，仍非实盘批准' if support else '尚不足证明稳定提高收益并降低回撤'}。相对基准回撤改善{r['dd_improvement_pp']:.2f}个百分点；年化超额对数收益描述区间[{r['ci_lo']:.4f}, {r['ci_hi']:.4f}]。")
        dest=root/r['key']/'continuous'
        behavior=read(dest/'adjustment_behavior.json').get('ordinary_categories')
        if behavior:
            lines.append(f"  - 普通操作：亏损持仓加仓{behavior['add_while_underwater']['count']}笔，盈利持仓加仓{behavior['add_while_profitable']['count']}笔；盈利持仓减仓{behavior['reduce_while_profitable']['count']}笔，亏损持仓减仓{behavior['reduce_while_underwater']['count']}笔。分类按决策前不含费成本，不能仅凭方向证明操作有效。")
        cycles=pd.read_csv(dest/'sector_holding_cycles.csv');closed=cycles[cycles.status.eq('closed')]
        lines.append(f"  - 持仓事件{len(cycles)}个，已清仓{len(closed)}个，期末未清仓{int(cycles.status.eq('open').sum())}个；不足一日历月完全退出{int(closed.early_full_exit.sum())}个（须单列必要风控）。")
        cfpath=root/r['key']/'continuous'/'counterfactual_review.json'
        if cfpath.exists():
            cf=read(cfpath)
            for h in (5,20,60):
                rr=[x for x in cf['rows'] if x['horizon']==h]
                if rr:lines.append(f"  - {h}日：抽样{len(rr)}次调仓，净对数收益差均值{np.mean([x['adjustment_value'] for x in rr]):.6f}，正值{sum(x['adjustment_value']>0 for x in rr)}/{len(rr)}；抽样覆盖{cf['sampled_events']}/{cf['eligible_events']}，不能视作全部交易结论。")
    lines+=['','## 核对与限制','',
        '- 约束合规不代表学会控制仓位。零普通成交只代表退化为买入持有，应明确标注。',
        '- v11仅在原费用预算64轮不收敛时取消振荡普通单，逐模型execution_repair_events.csv列出发生日期和板块。权重/2023原冻结候选保留，未根据后期结果重选或重新训练。',
        '- 保留全部种子和失败结果；跨零描述区间不支持稳定超额。既往查看和上游概率重构偏差未消除。',
        '- 反事实对照同时提供2023同种子同训练步数差异。后期按各自选定检查点对比，若步数不同，差异包含检查点选择，不能全部归因于奖励本身。',
        '- floor72是额外执行参数校准：仅对2023有正超额、平均仓位68–70%的检查点，将正常目标下限设72%重新验证；没有重训，训练原配置保留在training_execution，不能混算独立种子或当作无分布变化。',
        '- 成交、含费盈亏、现金和持仓均独立重建；年度CSV、每板块从开仓到完全清仓/期末未清仓的事件CSV、网页结果已保存。',
        '- 本表及网页为2024–2026年8月连续回测；年度CSV按连续账户切年。summary中另有分区间重新从现金建仓的对照，与连续持仓的年度结果不同。',
        '- 正常目标70–90%，风险状态可低于70%；建仓阶段和市场变动也会导致实际仓位偏离。30%最大回撤仅为验收目标。',
        '- 相对10%仅为目标变化筛选；预算缩减后实际普通成交可能更小，硬下限为0.2% NAV。action_diagnostics单列实际不足原持仓10%的笔数，不能宣称所有成交满足相对10%。',
        '- v10反事实每512步抽1个成熟20日事件，16384步最多32个；辅助奖励仍稀疏，不能视为全部调仓都有反事实标签。相较v9同时修改开仓执行、动作表达和训练设置，不能单项归因。',
        '- action_diagnostics.json记录确定性动作大小、目标变化和实际成交，检验随机训练交易但确定性推理被门槛过滤的问题。单纯负奖励可能鼓励不交易，不能靠强制成交包装有效性。',
        '- 收盘模式为理想化敏感性；下一开盘模式作为主要参考。不得拿历史复核最好种子替代2023冻结候选。',
        '', '全90板块持有独立基准：']
    for b in baseline:
        if b['period']=='continuous':lines.append(f"- {b['mode']}：收益{100*b['total_return']:.2f}%，回撤{100*b['max_drawdown']:.2f}%，仓位{100*b['mean_exposure']:.2f}%。")
    lines+=['','按2023候选平均仓位冻结目标的初始20板块等权调仓对照（后期实际平均仓位可因漂移/费用/门槛不同）：']
    for b in read(root/'fixed_initial20_baseline.json'):
        if b['period']=='continuous':lines.append(f"- {b['mode']}：目标{100*b['validation_fixed_target']:.2f}%，收益{100*b['total_return']:.2f}%，回撤{100*b['max_drawdown']:.2f}%，实际仓位{100*b['mean_exposure']:.2f}%。")
    report=root/'report.md';report.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    fig,axes=plt.subplots(2,3,figsize=(17,8))
    for i,mode in enumerate(('next_open','close')):
        key=frozen[mode];ledger=pd.read_parquet(root/key/'continuous'/'ledger.parquet');dates=pd.to_datetime(ledger.date)
        for label,values in [('RL',ledger.nav),('same initial20 hold',ledger.benchmark_nav)]:
            axes[i,0].plot(dates,values/values.iloc[0],label=label)
            axes[i,1].plot(dates,100*(values/values.cummax()-1),label=label)
        axes[i,0].set_title(mode+' NAV');axes[i,1].set_title(mode+' drawdown (%)')
        relative=(ledger.nav/ledger.nav.iloc[0])/(ledger.benchmark_nav/ledger.benchmark_nav.iloc[0])-1
        axes[i,2].plot(dates,100*relative,label='relative to initial20 hold')
        axes[i,2].axhline(0,color='grey',linewidth=.8);axes[i,2].set_title(mode+' relative return (%)')
        for ax in axes[i]:
            locator=mdates.AutoDateLocator(minticks=4,maxticks=6)
            ax.xaxis.set_major_locator(locator);ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
            ax.grid(alpha=.2);ax.legend()
    fig.tight_layout();fig.savefig(root/'frozen_candidate_curves.png',dpi=150);plt.close(fig)
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient();parent=read(ROOT/'mlflow.json')
    client.log_artifacts(parent['run_id'],str(root),'review')
    for name in ('test_results.json','normal_floor_protocol.json','protocol.json','restart_verification.json'):
        if not (ROOT/name).exists():continue
        client.log_artifact(parent['run_id'],str(ROOT/name),'protocol')
    for name in ('README.md','INPUT_CONTRACT.md'):
        client.log_artifact(parent['run_id'],str(Path(__file__).with_name(name)),'protocol')
    for item in training:
        dest=root/item['key']/'continuous'
        for name in ('action_diagnostics.json','exposure_compliance.json','execution_repair_events.csv'):
            client.log_artifact(item['run_id'],str(dest/name),'historical_review/continuous')
    verify_delivery(training,parent,report)
    client.set_tag(parent['run_id'],'research_phase','complete')
    client.set_tag(parent['run_id'],'delivery_status','verified')
    client.log_artifact(parent['run_id'],str(ROOT/'delivery_verified.json'),'delivery')
    print(report,flush=True)


def fetch(url):
    with urlopen(url,timeout=30) as response:return response.read()


def verify_delivery(training,parent,report):
    remote=fetch('http://127.0.0.1:5000/get-artifact?'+urlencode(dict(path='review/report.md',run_uuid=parent['run_id'])))
    assert remote==report.read_bytes()
    published=read(ROOT/'review'/'published.json');verified=[]
    for row in published:
        item=json.loads(fetch('http://127.0.0.1:8000/api/backtest/history/detail?'+urlencode(dict(run_tag=row['run_tag']))))['item']
        assert item['summary']['板块持仓周期'] and len(item['summary']['年度回测指标'])==3
        verified.append(row['run_tag'])
    script="""
import sys,json,numpy as np,mlflow
mlflow.set_tracking_uri(sys.argv[2])
rows=json.load(open(sys.argv[1],encoding='utf-8'))
for row in rows:
 model=mlflow.pyfunc.load_model(row['model_uri'])
 inputs=dict(observation=np.zeros((2,5155),np.float32),hidden=np.zeros((2,1,64),np.float32),cell=np.zeros((2,1,64),np.float32),episode_start=np.ones(2,bool))
 for step in range(2):
  inputs['episode_start']=np.array([step==0,True])
  result=model.predict(inputs)
  for i in range(2):
   single=model.predict({k:v[i:i+1] for k,v in inputs.items()})
   for k in result:np.testing.assert_allclose(result[k][i:i+1],single[k],atol=1e-6,rtol=1e-5)
  inputs.update(hidden=result['hidden'],cell=result['cell'])
 print(row['key'], 'independent load verified',flush=True)
"""
    with tempfile.TemporaryDirectory(prefix='rlv9_delivery_') as tmp:
        subprocess.run([sys.executable,'-c',script,str(ROOT/'training_summary.json'),TRACKING],cwd=tmp,check=True)
    write_json(ROOT/'delivery_verified.json',dict(mlflow_report_bytes_equal=True,frontend_verified=verified,independent_model_loads=len(training)))


if __name__=='__main__':run()
