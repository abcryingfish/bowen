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
    summary=[];details=[]
    for item in training:
        dest=root/item['key']/'continuous';m=read(dest/'metrics.json');audit=read(dest/'audit.json')
        actions=pd.read_parquet(dest/'actions.parquet');actions=actions[actions.phase.eq('policy')]
        positions=pd.read_parquet(dest/'positions.parquet');before={r['date']:np.asarray(r['weights']) for r in positions.to_dict('records')}
        raw=np.asarray(actions.action.to_list(),float)
        delta=np.array([np.abs(np.asarray(r['target'])-before[r['date']]) for r in actions.to_dict('records')])
        action_stats=dict(decisions=len(actions),sector_action_abs_max=float(np.abs(raw[:,:-1]).max()),
            sector_action_abs_mean=float(np.abs(raw[:,:-1]).mean()),exposure_action_abs_mean=float(np.abs(raw[:,-1]).mean()),
            requested_total_change_mean=float(delta.sum(axis=1).mean()),days_requested_any_02pct=int((delta.max(axis=1)>=.002).sum()),
            ordinary_executions=audit['ordinary_orders'],
            caveat='动作/目标与实际成交均记录；低于门槛不代表正确判断不交易。')
        write_json(dest/'action_diagnostics.json',action_stats)
        ci=intervals(pd.read_parquet(dest/'ledger.parquet'))
        details.append(dict(key=item['key'],**ci))
        summary.append(dict(key=item['key'],mode=item['mode'],cf=item['cf'],extension=item.get('extension',False),seed=item['seed'],selected_2023=item['key']==frozen[item['mode']],
            return_pct=m['total_return']*100,excess_pp=m['excess_total_return']*100,dd_pct=m['max_drawdown']*100,
            exposure_pct=m['mean_exposure']*100,cost_pct=m['total_cost_to_initial']*100,policy_orders=audit['ordinary_orders'],
            dd_improvement_pp=(m['benchmark_max_drawdown']-m['max_drawdown'])*100,
            accepted=m['mean_exposure']>=.7 and m['max_drawdown']<=.3,ci_lo=ci['lo'],ci_hi=ci['hi']))
    write_json(root/'statistical_review.json',details)
    df=pd.DataFrame(summary);df.to_csv(root/'model_comparison.csv',index=False,encoding='utf-8-sig')
    groups=df.groupby(['mode','cf','extension']).agg(seeds=('seed','count'),median_excess_pp=('excess_pp','median'),worst_excess_pp=('excess_pp','min'),
        accepted=('accepted','sum'),median_dd_pct=('dd_pct','median'),median_policy_orders=('policy_orders','median')).reset_index()
    groups.to_csv(root/'seed_groups.csv',index=False,encoding='utf-8-sig')
    lines=['# RLv9 仓位管理研究结果','',
        '2019–2022训练，2023选择；2024–2026年8月为冻结历史复核，非盲测。每侧0.5%滑点+0.03%佣金已扣。主基准是完全相同初始20板块等权买入持有。', '',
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
        cfpath=root/r['key']/'continuous'/'counterfactual_review.json'
        if cfpath.exists():
            cf=read(cfpath)
            for h in (5,20,60):
                rr=[x for x in cf['rows'] if x['horizon']==h]
                if rr:lines.append(f"  - {h}日：抽样{len(rr)}次调仓，净对数收益差均值{np.mean([x['adjustment_value'] for x in rr]):.6f}，正值{sum(x['adjustment_value']>0 for x in rr)}/{len(rr)}；抽样覆盖{cf['sampled_events']}/{cf['eligible_events']}，不能视作全部交易结论。")
    lines+=['','## 核对与限制','',
        '- 约束合规不代表学会控制仓位。零普通成交只代表退化为买入持有，应明确标注。',
        '- 保留全部种子和失败结果；跨零描述区间不支持稳定超额。既往查看和上游概率重构偏差未消除。',
        '- 成交、含费盈亏、现金和持仓均独立重建；年度CSV、每板块从开仓到完全清仓/期末未清仓的事件CSV、网页结果已保存。',
        '- 正常目标70–90%，风险状态可低于70%；建仓阶段和市场变动也会导致实际仓位偏离。30%最大回撤仅为验收目标。',
        '- 主实验反事实每512步抽1个成熟20日事件，8192步最多16个。扩展实验32768步每轮最多4个、降低学习率并增强探索、缩小免罚阈值；属于额外探索，不是单独归因于反事实奖励的严格对照。',
        '- action_diagnostics.json记录确定性动作大小、目标变化和实际成交，检验随机训练交易但确定性推理被门槛过滤的问题。单纯负奖励可能鼓励不交易，不能靠强制成交包装有效性。',
        '- 收盘模式为理想化敏感性；下一开盘模式作为主要参考。不得拿历史复核最好种子替代2023冻结候选。',
        '', '全90板块持有独立基准：']
    for b in baseline:
        if b['period']=='continuous':lines.append(f"- {b['mode']}：收益{100*b['total_return']:.2f}%，回撤{100*b['max_drawdown']:.2f}%，仓位{100*b['mean_exposure']:.2f}%。")
    report=root/'report.md';report.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(2,2,figsize=(13,8))
    for i,mode in enumerate(('next_open','close')):
        key=frozen[mode];ledger=pd.read_parquet(root/key/'continuous'/'ledger.parquet');dates=pd.to_datetime(ledger.date)
        for label,values in [('RL',ledger.nav),('same initial20 hold',ledger.benchmark_nav)]:
            axes[i,0].plot(dates,values/values.iloc[0],label=label)
            axes[i,1].plot(dates,100*(values/values.cummax()-1),label=label)
        axes[i,0].set_title(mode+' NAV');axes[i,1].set_title(mode+' drawdown (%)')
        for ax in axes[i]:ax.grid(alpha=.2);ax.legend()
    fig.tight_layout();fig.savefig(root/'frozen_candidate_curves.png',dpi=150);plt.close(fig)
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient();parent=read(ROOT/'mlflow.json')
    client.log_artifacts(parent['run_id'],str(root),'review')
    verify_delivery(training,parent,report)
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
