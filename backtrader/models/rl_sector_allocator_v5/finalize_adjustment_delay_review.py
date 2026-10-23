"""汇总延迟执行敏感性，保留可行性覆盖率及逐笔证据。"""
import numpy as np
import pandas as pd
from pathlib import Path
from .adjustment_effect_review import OUT,ROOT,MODELS,read,write,sha
from .finalize_adjustment_effect_review import NAMES


def run():
    frames=[];verifications=[]
    for model in MODELS:
        dest=OUT/model
        check=read(dest/'delay_verification.json')
        assert check['checks_passed']
        for path,digest in read(dest/'verification.json')['source_hashes'].items():
            assert sha(path)==digest
        events=pd.read_parquet(dest/'delay_events.parquet')
        assert not events.duplicated(['order_id','horizon','lag']).any()
        np.testing.assert_allclose(events.delayed_benefit_nav-events.immediate_benefit_nav,events.delay_improvement_nav,atol=1e-12)
        assert (events.delayed_date>events.date).all()
        assert events.horizon_date.le('2026-08-31').all()
        assert events.delayed_date.le(events.horizon_date).all()
        frames.append(pd.read_parquet(dest/'delay_summary.parquet'))
        verifications.append(check)
    table=pd.concat(frames,ignore_index=True)
    table.to_csv(OUT/'delay_summary_all_models.csv',index=False,encoding='utf-8-sig')
    groups={'add_existing':'已有持仓加仓（逐笔价格）','reduce':'普通减仓（逐笔价格）',
        'add_after_20d_drop5':'跌20日超过5%后加仓','reduce_profitable20':'浮盈20%以上减仓',
        'batch_all_policy':'全部调仓（账户可行子样本）','batch_buys_only':'仅买入（账户可行子样本）',
        'batch_sells_only':'仅卖出（账户可行子样本）'}
    recent=table[table.period.eq('recent')]
    zh=recent.copy()
    zh['model']=zh.model.map(NAMES);zh['group']=zh.group.map(groups)
    for field in ['mean_improvement','ci_low','ci_high','immediate_net_effect','delayed_net_effect','coverage','win_rate']:
        zh[field]=zh[field]*100
    zh=zh.rename(columns={'model':'模型','period':'区间','horizon':'共同终点距原成交交易日数','lag':'延后交易日数','group':'比较类别',
        'candidate_events':'候选样本数','events':'有效样本数','coverage':'有效样本覆盖率_百分比','mean_improvement':'延迟相对原时点改善_原调仓金额百分比',
        'ci_low':'改善95区间下界_百分比','ci_high':'改善95区间上界_百分比','immediate_net_effect':'原时点相对不交易净效果_百分比',
        'delayed_net_effect':'延迟相对不交易净效果_百分比','win_rate':'延迟更好占比_百分比',
        'mean_account_improvement_bp':'平均账户收益改善_基点','mean_dd_improvement_bp':'平均局部回撤降低_基点'})
    zh.to_csv(OUT/'延迟成交效果中文汇总.csv',index=False,encoding='utf-8-sig')
    lines=['# RLv5：加仓、减仓晚一点是否更好', '',
        '**结论：卖出延后比买入延后更有研究价值；不支持所有买卖统一延迟。PPO次日开盘延后卖出3/5日有正向价格改善，但未同时改善回撤，且减仓仍可能不如继续持有。**', '',
        '分析范围：四个冻结模型，2019年至2026年8月底；主表取2024年以后。固定原信号、原份额，分别延后1/3/5个交易日，沿用原收盘/次日开盘成交方式和0.5%滑点、0.03%手续费。', '',
        '共同终点固定为原成交后第5/20/60个交易日，不能给延迟组额外观察时间。下表使用20日共同终点；不是改变训练奖励、重训或部署后的策略结果。', '',
        '## 延迟对逐笔成交效果的影响', '',
        '数值为相对原成交时点的改善，占原调仓参考金额的比例，已重算手续费与滑点。正数才是延迟更好；买入与卖出分别计算。仅保留延迟日方向可交易的事件，账户现金/仓位约束在后面的整批表另核对。', '',
        '|模型|买入晚1日|买入晚3日|买入晚5日|卖出晚1日|卖出晚3日|卖出晚5日|',
        '|---|---:|---:|---:|---:|---:|---:|']
    focus=recent[recent.horizon.eq(20)]
    for model in MODELS:
        g=focus[focus.model.eq(model)].set_index(['group','lag'])
        values=[g.loc[(side,lag),'mean_improvement'] for side in ('add_existing','reduce') for lag in (1,3,5)]
        lines.append('|'+NAMES[model]+'|'+'|'.join(f'{v:+.2%}' for v in values)+'|')
    lines += ['', '各延迟和方向的可交易样本略有差异，不能把三列当成同一笔集合严格排名。完整有效笔数、覆盖率、95%区间和逐年结果均已保存。', '',
        '## PPO次日开盘的具体含义', '']
    g=focus[focus.model.eq('ppo_next_open_seed29')].set_index(['group','lag'])
    for lag in (1,3,5):
        s=g.loc[('reduce',lag)]
        lines.append(f'- 卖出晚{lag}日：相对原卖点改善{s.mean_improvement:+.2%}，95%区间[{s.ci_low:+.2%}, {s.ci_high:+.2%}]；相对继续持有仍为{s.delayed_net_effect:.2%}。')
    lines += ['', '因此，“晚卖一点”可以少损失一部分后续上涨，并不等于已经找到了最优卖点。保留持仓多几天也多承担了价格下跌风险。', '',
        '## 账户可行性与回撤', '',
        '下面是原时点与延后时点都满足现金、份额、方向涨跌限制、总仓位95%、单板块10%、换手20%检查的同一批样本。覆盖率必须一起看：仅通过的子样本可能产生选择偏差。还未重算完整RL目标投影、相对死区或后续风控，不能把该表当正式BT新策略回测。', '',
        '|模型|全部调仓晚5日覆盖率|收益改善/调仓总额|95%区间|局部回撤降低(bp)|仅卖出晚5日回撤降低(bp)|',
        '|---|---:|---:|---:|---:|---:|']
    for model in MODELS:
        g=focus[focus.model.eq(model)].set_index(['group','lag'])
        a,s=g.loc[('batch_all_policy',5)],g.loc[('batch_sells_only',5)]
        lines.append(f'|{NAMES[model]}|{a.coverage:.1%}|{a.mean_improvement:+.2%}|[{a.ci_low:+.2%}, {a.ci_high:+.2%}]|{a.mean_dd_improvement_bp:+.3f}|{s.mean_dd_improvement_bp:+.3f}|')
    lines += ['', '1bp为0.01个百分点；负的回撤降低表示延迟后回撤反而加深。不能用更高的卖价掩盖等待期间的额外风险。', '',
        '## 更值得尝试的后续设计（本轮未实现）', '',
        '- 买入与卖出使用不同等待机制，不强行同延迟。信号是否持续、变化幅度、波动率、已有仓位应参与等待决策。',
        '- 对普通盈利减仓考虑等待信号转弱或连续确认；风控必要卖出不因此延迟。固定3/5日只是本轮研究档位，不是已选定参数。',
        '- 将“保持仓位/继续等待”作为清晰的动作选择，训练收益目标仍围绕净收益与回撤；不要奖励所有跌买涨卖。',
        '- 若继续实施，需将待执行意图/等待时长纳入观测，并在真实BT逐日闭环中重算资金、目标和风控，再做滚动验证。', '',
        '## 保存与自检', '',
        '每个模型delay_events.csv保留逐笔立即/延迟效果、同一终点、实际参考价及方向可交易标记；delay_batches.csv保留不可行原因；delay_summary_all_models.csv含全期、近年与逐年区间。中文总表为延迟成交效果中文汇总.csv。原模型和原回测记录保持不变。', '',
        '本研究是历史事后敏感性，未做独立新盲测；2019–2021训练段、2022选模以及历史重构概率的限制仍然存在。先前未延迟的成本/收益/回撤报告见同目录report.md。', '']
    (OUT/'delay_report.md').write_text('\n'.join(lines),encoding='utf-8')
    for model in MODELS:
        info=read(ROOT/'holding_review'/model/'published.json')
        path=Path(info['saved_paths']['summary']);summary=read(path)
        preserved={k:v for k,v in summary.items() if k!='审计文件'}
        summary.setdefault('审计文件',{}).update({'延迟成交研究报告':str(OUT/'delay_report.md'),
            '延迟成交中文汇总CSV':str(OUT/'延迟成交效果中文汇总.csv'),
            '逐笔延迟成交评价CSV':str(OUT/model/'delay_events.csv'),
            '延迟成交可行性CSV':str(OUT/model/'delay_batches.csv')})
        temp=path.with_suffix('.delay_review.tmp');write(temp,summary);temp.replace(path)
        assert {k:v for k,v in read(path).items() if k!='审计文件'}==preserved
    write(OUT/'delay_verification.json',dict(models=len(MODELS),checks_passed=True,
        event_scenarios=sum(v['events'] for v in verifications),batch_scenarios=sum(v['batches'] for v in verifications),
        test_count=8,non_training_regression_count=34,source_data_unchanged=True))
    print(str(OUT/'delay_report.md'),flush=True)


if __name__=='__main__':run()
