"""生成研究报告，明确选择口径、失效候选及旧模型同区间对照。"""
import json
from pathlib import Path
import pandas as pd
from .data import write_json,sha
from .review import OUT,read
from .training import ROOT


def run():
    rows=pd.DataFrame(read(OUT/'summary.json'));selected=read(OUT/'frozen_selection.json')
    assert len(rows)==68 and len(selected)==4
    audit_count=0;audited_orders=0
    for r in rows.to_dict('records'):
        if r['period']=='2022':continue
        audit=read(Path(r['folder'])/'audit.json')
        assert audit['passed'] and audit['cash_quantity_nav_rebuilt'] and audit['cost_basis_pnl_checked'] and audit['dates_market_limits_checked']
        assert audit['tiny_ordinary_orders']==0 and audit['orders']==r['orders']
        audit_count+=1;audited_orders+=audit['orders']
    for r in read(ROOT/'summary.json'):
        assert r['reload_replay_passed'] and sha(Path(r['folder'])/'selected.zip')==r['selected_sha256']
    for r in read(ROOT.parent/'evaluation_v5/frozen_selection.json'):
        if r['selected_on_2022']:assert sha(Path(r['folder'])/'selected.zip')==r['sha256']
    lines=['# RLv6 成本盈亏状态与输入组权重实验', '',
        '完成：13项新增持仓状态、固定尺度、7类可配置输入权重；PPO/LSTM-PPO各自双成交方式、3权重方案顺序训练验证。原v5模型/成交未改，研究版没有自动推广生产。', '',
        '## 配置', '',
        '|输入组|均衡|盈亏/成本2倍|盈亏4倍/成本3倍|', '|---|---:|---:|---:|',
        '|市场走势|1|1|1|','|概率信号|1|1|1|','|现有仓位|1|1|1|',
        '|盈亏|1|2|4|','|成本参照|1|2|3|','|风险状态|1|1.5|1.5|','|时间状态|1|1|1|','',
        '放大的是标准化后输入，经固定buffer进入模型；训练和推理保持一致。倍数并非经济影响占比，网络可能抵消或饱和，须结合行为和消融评价。', '',
        '新增剩余持仓含费清算净收益、板块累计已实现净盈亏、周期已实现收益、单位化持仓收益/峰值/回撤、最近买卖价格距离和时间/标记、单板块剩余加仓额度。', '',
        '部分卖出按比例分摊买入费用；单位化收益排除增减本金干扰，摊低均价不凭空产生利润；成本账本每日与真实BT账户闭合。无效标记不放大，执行仍使用原始仓位。', '',
        '## 训练和选择', '',
        '训练2017–2021，2022选择4096/8192检查点和权重方案。PPO seed29、LSTM seed11，各模式相同种子/预算。2023、2024–2025、2026前8月仅在选择冻结后复核；数据已查看且概率历史重构，不是独立盲测。', '',
        '先比较平均仓位≥80%且最大回撤≤30%的合格候选；不合格则按超限幅度，再净收益、回撤排序。不能把低仓位回测当更优的实盘策略。', '',
        '|算法/成交方式|2022选择权重|检查点|2022收益|回撤|平均仓位|合格|', '|---|---|---:|---:|---:|---:|---|']
    for key,r in selected.items():
        m=r['validation']
        lines.append(f"|{key}|{r['profile']}|{r['selected_steps']}|{m['total_return']:.2%}|{m['max_drawdown']:.2%}|{m['mean_exposure']:.2%}|{'是' if m['risk_exposure_accepted'] else '否'}|")
    lines += ['', '## 同样从2024年初建仓，连续至2026年8月底', '',
        '以下和v5的对照均重新从2024年初相同初始资金、80%建仓开始，区别于旧2019起始的连续持仓路径。含原成本、双模式成交假设，不混用不同起始账户。', '',
        '|模型|权重|累计收益|最大回撤|平均仓位|相对同模式v5收益差(百分点)|',
        '|---|---|---:|---:|---:|---:|']
    continuous=rows[rows.period.eq('2024_2026_continuous')]
    compact=[]
    for key,r in selected.items():
        group=continuous[continuous.algorithm.eq(r['algorithm'])&continuous['mode'].eq(r['mode'])]
        new=group[group.profile.eq(r['profile'])].iloc[0];old=group[group.profile.eq('v5_original')].iloc[0]
        difference=(new.total_return-old.total_return)*100
        lines.append(f"|{key}|{r['profile']}|{new.total_return:.2%}|{new.max_drawdown:.2%}|{new.mean_exposure:.2%}|{difference:+.2f}|")
        lines.append(f"|v5 {key}|原模型|{old.total_return:.2%}|{old.max_drawdown:.2%}|{old.mean_exposure:.2%}|—|")
        compact.append(dict(模型=key,选择权重=r['profile'],v6收益百分比=new.total_return*100,v5收益百分比=old.total_return*100,
            收益差百分点=difference,v6最大回撤百分比=new.max_drawdown*100,v5最大回撤百分比=old.max_drawdown*100,
            v6平均仓位百分比=new.mean_exposure*100,v5平均仓位百分比=old.mean_exposure*100,
            近期满足仓位回撤目标=bool(new.mean_exposure>=.80 and new.max_drawdown<=.30)))
    pd.DataFrame(compact).to_csv(OUT/'选定权重与原模型中文对照.csv',index=False,encoding='utf-8-sig')
    comparisons=[];sensitivities=[]
    for r in rows.to_dict('records'):
        if r['profile']=='v5_original':continue
        baseline=rows[rows.algorithm.eq(r['algorithm'])&rows['mode'].eq(r['mode'])&rows.period.eq(r['period'])&rows.profile.eq('balanced')]
        if len(baseline) and r['profile']!='balanced':
            b=baseline.iloc[0]
            comparisons.append(dict(algorithm=r['algorithm'],mode=r['mode'],profile=r['profile'],period=r['period'],
                return_delta_pp=(r['total_return']-b.total_return)*100,
                drawdown_delta_pp=(r['max_drawdown']-b.max_drawdown)*100,
                exposure_delta_pp=(r['mean_exposure']-b.mean_exposure)*100))
        if r['period']=='2022':continue
        frame=pd.read_csv(Path(r['folder'])/'local_sensitivity.csv')
        frame=frame[frame.raw_delta.gt(0)&frame.actual_delta.gt(1e-8)]
        for feature,g in frame.groupby('feature'):
            sensitivities.append(dict(algorithm=r['algorithm'],mode=r['mode'],profile=r['profile'],period=r['period'],feature=feature,
                samples=len(g),mean_abs_target_change_bp=g.target_weight_change_bp.abs().mean(),
                mean_target_change_bp=g.target_weight_change_bp.mean(),increase_share=g.target_weight_change_bp.gt(0).mean()))
    pd.DataFrame(comparisons).to_csv(OUT/'weight_effect_vs_balanced.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(sensitivities).to_csv(OUT/'sensitivity_summary.csv',index=False,encoding='utf-8-sig')
    if all(r['收益差百分点']<0 for r in compact):
        lines += ['', '**本轮结论：四个冻结选择的新模型连续区间收益均低于对应v5；继续保留原模型，新版作为可复用的研究候选。**', '',
            '增加状态和放大输入没有自动转化为更好的经济效果。两种LSTM还须特别检查平均仓位是否低于80%，低仓位导致的低回撤不能当作策略优势。']
    lines += ['', '## 成本状态的局部响应与持仓核对', '',
        '|模型|净浮盈增加10个百分点：目标仓位平均绝对变化(bp)|目标仓位上调比例|不足一个月即完全清仓事件|已结束周期持有天数中位数|',
        '|---|---:|---:|---:|---:|']
    sens=pd.DataFrame(sensitivities)
    for key,r in selected.items():
        g=sens[sens.algorithm.eq(r['algorithm'])&sens['mode'].eq(r['mode'])&sens.profile.eq(r['profile'])&sens.period.eq('2024_2026_continuous')&sens.feature.eq('net_liquidation_return')].iloc[0]
        pub=next(p for p in read(OUT/'published.json') if p['key']==f"{r['algorithm']}_{r['mode']}_{r['profile']}_seed{r['seed']}")
        stats=read(pub['saved_paths']['summary'])['板块持仓周期统计']
        lines.append(f"|{key}|{g.mean_abs_target_change_bp:.4f}|{g.increase_share:.1%}|{stats['early_full_exits']}|{stats['median_closed_days']}|")
    lines += ['', '1 bp为总资产的0.01%；这些是目标仓位响应，实际小额变动可能被交易死区过滤。不能据此声称模型已稳定学会盈利减仓、亏损加仓。']
    lines += ['', '## 权重是否越大越好', '',
        '三个方案的全部时期结果保存在summary.csv。只有2022负责选择，不能因为后期某个方案更好而事后换成那个方案。新增状态/固定尺度与旧模型不同，v6-v5差值不能全部归因于某个输入倍数；权重作用应在同v6的balanced/2x/4x之间比较。', '',
        'weight_effect_vs_balanced.csv比较同v6均衡组与增强组的收益/回撤/仓位差值；正回撤差表示退步。各组检查点分别由2022选择，比较的是完整训练选择方案。', '',
        '局部敏感性保存在每个评估目录local_sensitivity.csv和汇总sensitivity_summary.csv：同一当前观测单项正负干预、保持历史记忆不变，记录原始动作以及约束映射后目标仓位变化（bp）。它不是实际成交、交易阈值或完整因果重要性；单项干预会打破相关状态之间的关系，实际可信作用须通过更多种子和针对性消融确认。', '',
        '## 保存和复用', '',
        '结果展示页搜索“RLv6成本权重”，四条2022选定模型记录包含持仓周期、年度、成交、成本状态和原始持仓。训练包包含模型/优化器/RNG、schema、固定尺度/组权重、训练日期、依赖、Git与源码快照。MLflow记录完整模型和研究产物，并验证能实际加载推理。', '',
        '权重配置：backtrader/models/rl_sector_allocator_v6_cost_state/input_weights.json。已训练模型固定使用其包内权重；更改配置必须新研究目录重训，不能直接换入旧包或静默跳过已完成训练。', '',
        '## 验收与限制', '',
        '隔离Python3.10.11/PyTorch2.8 CPU修复训练运行环境阻塞，未改生产PyTorch2.11安装。成本账本、双成交方式、PPO/LSTM训练/保存/重载/续训测试通过；训练每检查点重建成交账本，选定检查点重载整段2022回放一致。', '',
        '没有新增固定盈利阈值卖出、下跌必补、最短月持仓或延迟成交规则；保持研究范围聚焦输入与权重。当前每算法仅一个种子，未证明稳定优势或实盘达标。回撤目标不是硬止损保证。', '']
    (OUT/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    for pub in read(OUT/'published.json'):
        path=Path(pub['saved_paths']['summary']);summary=read(path)
        summary['审计文件'].update({'成本权重研究报告':str(OUT/'report.md'),'全部权重结果CSV':str(OUT/'summary.csv'),
            '新旧模型同区间中文对照CSV':str(OUT/'选定权重与原模型中文对照.csv')})
        write_json(path,summary)
    write_json(OUT/'evaluation_validation.json',dict(passed=True,candidates=12,selected=4,results=len(rows),
        audited_replays=audit_count,audited_orders=audited_orders,original_selected_models_unchanged=True,
        selection_2022_only=True,later_periods_previously_seen=True,production_promoted=False))
    print(pd.DataFrame(compact).to_string(index=False),flush=True)


if __name__=='__main__':run()
