"""汇总已完成的逐模型评价，核验后附加到原回测记录，不覆盖策略指标。"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from .adjustment_effect_review import ROOT, OUT, MODELS, read, write, sha

NAMES = dict(zip(MODELS, ['PPO 收盘 seed29', 'PPO 次日开盘 seed29',
                         'LSTM-PPO 收盘 seed11', 'LSTM-PPO 次日开盘 seed11']))


def run():
    summaries, checks = [], []
    for model in MODELS:
        folder = OUT / model
        check = read(folder / 'verification.json')
        assert check['checks_passed']
        for path, digest in check['source_hashes'].items():
            assert sha(path) == digest
        e = pd.read_parquet(folder / 'event_effects.parquet')
        b = pd.read_parquet(folder / 'batch_counterfactual.parquet')
        assert not e.duplicated(['order_id','horizon']).any()
        complete = e[e.complete]
        direct = complete.policy_size * complete.future_price - complete.policy_size * complete.fill_price - complete.allocated_commission
        np.testing.assert_allclose(direct, complete.benefit_currency, atol=1e-6)
        assert complete.horizon_date.le('2026-08-31').all()
        # Independent event-to-batch conservation: both decompositions must yield same terminal cash/mark gain.
        grouped = complete.groupby(['date','horizon'])[['reference_capital','benefit_currency']].sum()
        for batch in b[b.complete & b.variant.eq('all_policy')].itertuples():
            group = grouped.loc[(batch.date,batch.horizon)]
            implied_nav = group.reference_capital / batch.gross_nav
            np.testing.assert_allclose(batch.benefit_nav*implied_nav, group.benefit_currency, atol=1e-5)
        assert (OUT / model / 'event_effects.csv').read_bytes().startswith(b'\xef\xbb\xbf')
        summaries.append(pd.read_parquet(folder / 'summary.parquet'))
        checks.append(check)
    table = pd.concat(summaries, ignore_index=True)
    table.to_csv(OUT / 'summary_all_models.csv', index=False, encoding='utf-8-sig')
    report = ['# RLv5：仓位调整扣费后是否有效', '',
        '**结论：加仓有正收益，但尚未显示优于同时间买入等权板块；主动减仓经常错过后续上涨。整批调仓未证明稳定改善收益和回撤。不能把上一轮的行为匹配当作经济效果已经成立。**', '',
        '主观察区间为2024年初至2026年8月底；全期与逐年结果保存在CSV。先后完成PPO收盘、PPO次日开盘、LSTM收盘、LSTM次日开盘，各自核验后再进行下一模型。', '',
        '## 怎么比较', '',
        '- 只评价原有普通调仓，排除初始建仓与强制风控。保留策略、模型和原始成交不变。',
        '- 加仓：与当时保留现金比较；减仓：与当时继续持有同样份额比较。资金按原成交前净值归一，避免后期账户较大主导统计。',
        '- 实际单边0.5%滑点和0.03%手续费已经扣除。滑点在成交价中，不再重复扣。期末双方统一按市值估值，不虚构必须清仓；额外再扣一边成本的压力情形单独保留。',
        '- 成交后5/20/60个交易日估值。次日开盘模式从实际开盘成交计时，并包含当天收盘路径。不足完整观察期保留为删失样本，不缩短期限，也不使用2026年8月底之后的行情。',
        '- 整批比较：从同样完成必要风控后的账户出发，执行一次当日普通买卖或跳过这批买卖，然后双方持仓冻结直到观察期末。局部最大回撤包括成交费用造成的净值损失。',
        '- 按连续交易日整块重采样2000次，块长至少20日且不短于观察期，同日板块一起抽样。少于20个活跃日期不报区间。区间是探索性证据，未做多重比较校正。', '',
        '## 20日结果：加仓与减仓分开看', '',
        '数值为相对“不做这笔交易”的净效果，占对应调仓参考金额的比例，不是整账户收益率。负的减仓效果表示卖出比继续持有少赚或多亏。', '',
        '|模型|加仓笔数|加仓净效果|加仓相对同日等权板块|减仓笔数|减仓净效果|',
        '|---|---:|---:|---:|---:|---:|']
    recent = table[table.period.eq('recent')]
    zh_rows = []
    for model in MODELS:
        for horizon in (5,20,60):
            g = recent[recent.model.eq(model) & recent.horizon.eq(horizon)].set_index('group')
            add, sell, batch, only_sell = [g.loc[k] for k in ('add_existing','reduce','batch_all_policy','batch_sells_only')]
            zh_rows.append({'模型':NAMES[model], '观察交易日数':horizon, '已有持仓加仓笔数':int(add.events),
                '加仓净效果_调仓金额百分比':add.mean_net_effect*100,
                '加仓净效果95区间下界_百分比':add.ci_low*100, '加仓净效果95区间上界_百分比':add.ci_high*100,
                '加仓相对同期等权板块_百分点':add.market_relative_effect*100,
                '减仓笔数':int(sell.events), '减仓净效果_调仓金额百分比':sell.mean_net_effect*100,
                '整批调仓净效果_买卖总额百分比':batch.mean_net_effect*100,
                '整批调仓净效果95区间下界_百分比':batch.ci_low*100,
                '整批调仓净效果95区间上界_百分比':batch.ci_high*100,
                '整批调仓平均账户收益改善_基点':batch.mean_portfolio_effect_bp,
                '整批调仓局部回撤降低_基点':batch.mean_dd_reduction_bp,
                '仅卖出局部回撤降低_基点':only_sell.mean_dd_reduction_bp,
                '仅卖出相对同比例卖出额外回撤降低_基点':only_sell.mean_dd_vs_proportional_bp,
                '加仓观察期内发生反向普通交易占比_百分比':add.reversal_before_horizon_rate*100})
            if horizon == 20:
                report.append(f'|{NAMES[model]}|{int(add.events)}|{add.mean_net_effect:.2%}|{add.market_relative_effect*100:+.2f}个百分点|{int(sell.events)}|{sell.mean_net_effect:.2%}|')
    pd.DataFrame(zh_rows).to_csv(OUT / '模型效果中文汇总.csv', index=False, encoding='utf-8-sig')
    report += ['', '四个模型加仓后20日的平均净收益为正，但相对同时间、同成交模式买入有效881等权板块的选择收益均略负。因此不能仅凭加仓赚钱就认定择时/选板块有效。等权对照是描述性基准，没有行业、波动或风险匹配。', '',
        '## 整批买卖与不调仓：20日', '',
        '|模型|净效果/买卖总参考金额|95%区间|账户局部回撤降低(bp)|相对于同比例卖出的额外回撤降低(bp)|',
        '|---|---:|---:|---:|---:|']
    for model in MODELS:
        g = recent[recent.model.eq(model)&recent.horizon.eq(20)].set_index('group')
        batch, sell = g.loc['batch_all_policy'], g.loc['batch_sells_only']
        report.append(f'|{NAMES[model]}|{batch.mean_net_effect:.2%}|[{batch.ci_low:.2%}, {batch.ci_high:.2%}]|{batch.mean_dd_reduction_bp:+.3f}|{sell.mean_dd_vs_proportional_bp:+.3f}|')
    report += ['', '1bp=账户净值或回撤的0.01个百分点。回撤降低为正才是改善。表内“额外回撤降低”只针对卖出批次：与卖出同样金额、按当时可卖持仓比例减仓比较，费用和初始现金完全相同。不是完整策略回测。', '',
        '整批调仓的20日收益区间四者均跨零。仅卖出确实平均减少局部回撤约0.41–0.62bp，但这主要是降低敞口的作用；与同金额按持仓比例减仓相比，四者的额外回撤改善均为负。不能据此声称RL识别出了更该卖的风险板块。', '',
        '## 5、20、60日与年度稳定性', '',
        '|模型|5日整批净效果|20日整批净效果|60日整批净效果|',
        '|---|---:|---:|---:|']
    for model in MODELS:
        g = recent[recent.model.eq(model)&recent.group.eq('batch_all_policy')].set_index('horizon')
        report.append('|'+NAMES[model]+'|'+'|'.join(f'{g.loc[h,"mean_net_effect"]:.2%}' for h in (5,20,60))+'|')
    report += ['', '以上仍是事件调仓总金额口径，不能把重叠观察期收益相加当作策略收益。2024、2025、2026的20日整批效果也未显示连续显著优势，详细区间见summary_all_models.csv。年度归属按成交年，观察期可延伸到下一年，但绝不越过2026年8月末。', '',
        '## 对下一步研究的含义', '',
        '- 暂时保留PPO次日开盘作为收益/执行基线，但不再把“行为像跌买涨卖”作为仓位控制有效的证据。',
        '- 优先研究减仓：普通减仓常在后续仍上涨时发生，60日机会成本更明显。应结合信号转弱、风险上升与成本门槛；仅因已有盈利就鼓励卖出可能卖早。',
        '- 加仓应与同时间同敞口对照比较，而非仅与现金比较；不要用奖励强迫任何下跌都加仓。',
        '- 后续才考虑重新训练与完整闭环消融回测。本轮只评价原交易，不把未来5/20/60日结果放入当时输入。', '',
        '## 边界与核验', '',
        '这是冻结其他仓位/后续动作的局部事件研究，非完整BT反事实回放；改变一次成交会改变之后的现金、成本和RL观测，完整长期效果需另做闭环对照。观察期内反向成交比例已保存，例如PPO次日开盘20日约40%的加仓事件发生后续反向普通交易，60日约61%，不能把固定持有事件结果等同实际持仓收益。', '',
        '全期含2019–2021训练段，2022参与选模，后续数据已查看且概率为历史重构。2024后继承早期仓位，不是重新初始化的独立样本外评估。收盘成交沿用理想化日频假设。', '',
        f'共检查{sum(c["ordinary_fills"] for c in checks):,}笔普通调仓、{sum(c["event_rows"] for c in checks):,}个期限观察，其中{sum(c["censored_events"] for c in checks)}个不足期限。现金/数量恒等式、单笔与批次效果闭合、时序、删失、源数据哈希和UTF-8 BOM通过。', '',
        '文件：模型效果中文汇总.csv；summary_all_models.csv（全期、近年及逐年）；每模型event_effects.csv（逐笔）和batch_counterfactual.csv（逐批）；protocol.json（口径）；verification.json（自检）。', '']
    (OUT/'report.md').write_text('\n'.join(report),encoding='utf-8')
    # Attach evidence to existing four records. Preserve metrics/trades and back up originals once.
    published = []
    backup = OUT/'history_summary_backups'
    backup.mkdir(exist_ok=True)
    for model in MODELS:
        info=read(ROOT/'holding_review'/model/'published.json')
        path=Path(info['saved_paths']['summary'])
        summary=read(path)
        preserved={k:v for k,v in summary.items() if k not in ['审计文件','仓位调整效果研究']}
        saved=backup/path.name
        if not saved.exists():
            saved.write_bytes(path.read_bytes())
        summary.setdefault('审计文件',{}).update({
            '调仓效果研究报告':str(OUT/'report.md'),
            '调仓效果中文汇总CSV':str(OUT/'模型效果中文汇总.csv'),
            '逐笔调仓后收益评价CSV':str(OUT/model/'event_effects.csv'),
            '逐批调仓对照CSV':str(OUT/model/'batch_counterfactual.csv')})
        summary['仓位调整效果研究']='局部5/20/60日对照已保存；近期20日整批调仓收益区间跨零，未证明稳定改善。详情见保存文件。原策略与回测指标未改。'
        temp=path.with_suffix('.adjustment_effect.tmp')
        write(temp,summary)
        temp.replace(path)
        restored=read(path)
        assert {k:v for k,v in restored.items() if k not in ['审计文件','仓位调整效果研究']}==preserved
        published.append(dict(model=model,run_tag=info['run_tag'],summary=str(path)))
    verification=dict(models=len(checks), ordinary_fills=sum(c['ordinary_fills'] for c in checks),
        event_rows=sum(c['event_rows'] for c in checks), complete_events=sum(c['complete_events'] for c in checks),
        censored_events=sum(c['censored_events'] for c in checks), independent_identity_checks=True,
        source_hashes_unchanged=True, published=published)
    write(OUT/'verification.json',verification)
    print(json.dumps(verification,ensure_ascii=False),flush=True)


if __name__=='__main__':
    run()
