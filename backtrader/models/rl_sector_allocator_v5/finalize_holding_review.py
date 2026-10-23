"""汇总已逐个完成的核验，不再运行模型、不重新选模。"""
import json
from pathlib import Path
import pandas as pd
from .data import sha,write_json
from .holding_review import ROOT,read


def run():
    names=['ppo_close_seed29','ppo_next_open_seed29','lstm_ppo_close_seed11','lstm_ppo_next_open_seed11']
    notes=[
        '有盈利减仓行为，但总敞口动作仅67/1854日为负，长期接近上限。54964笔风控卖出不能算作主动择时；无短周期完整清仓，仍未达到30%回撤目标。',
        '四者中负总敞口动作较多（447/1854日），但平均仓位仍为93.28%。有4次9至13日完整清仓；浮亏时买入金额仅18.69%，不能宣称已经学会跌加涨减。',
        '完整清仓最短31日，周期符合期望。普通减仓中77.02%金额来自盈利持仓，但浮亏时买入仅32.23%，且回撤30.88%；未证明LSTM产生稳定仓位控制优势。',
        '完整清仓最短54日，周期符合期望。1854次决策仅13次负总敞口动作，主要维持高仓位；全期回撤32.81%，主动降低风险的证据最弱。']
    lines=['# 四个RL模型逐笔交易与板块持仓核验','',
        '结果页 http://127.0.0.1:8086/结果展示/index.html 搜索“RL持仓核验”。每个模型一条独立记录，展开后可筛选持仓周期并下载CSV。',
        '连续回测2019-01-01至2026-08-31，实际首个交易日2019-01-02。账户仅首次建仓，年度不重置；模型与原始成交未改。',
        '2019–2021属于训练段回放，2022参与选模，2023–2025已经查看；概率为历史重构。全期收益不能视为独立样本外成绩。',
        '', '## 执行与周期', '',
        '|模型|成交笔数|完整周期|未完周期|未满月清仓|最短完整周期(日)|平均仓位|最大回撤|',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    records=[];all_cycles=[];files={};details=[]
    for name,note in zip(names,notes):
        p=ROOT/'holding_review'/name/'published.json';r=read(p);s=r['stats'];b=r['behavior']
        summary_path=Path(r['saved_paths']['summary']);summary=read(summary_path)
        summary['仓位控制行为判断']=note;write_json(summary_path,summary)
        metrics=read(ROOT/'runs'/name/'metrics.json')
        lines.append(f"|{name}|{s['orders']}|{b['closed']}|{b['open']}|{b['early_full_exits']}|{b['minimum_closed_days']}|{100*metrics['mean_exposure']:.2f}%|{100*metrics['max_drawdown']:.2f}%|")
        records.append(dict(model=name,run_tag=r['run_tag'],orders=s['orders'],execution_issues=s['issue_count'],
            **{k:b[k] for k in ['closed','open','early_full_exits','minimum_closed_days','risk_share_of_sale_notional','negative_exposure_actions','decisions']},
            total_return=metrics['total_return'],max_drawdown=metrics['max_drawdown'],mean_exposure=metrics['mean_exposure'],
            buy_down_share=s['buy_on_down_notional_share'],buy_underwater_share=s['buy_underwater_notional_share'],
            ordinary_sell_profitable_share=s['ordinary_sell_profitable_share'],small_orders_under_100=b['small_order_below_100'],
            conclusion=note))
        details += [f'### {name}', '', note, '',
            f"- 低于100元成交 {b['small_order_below_100']} 笔；占总成交金额 {100*b['small_order_value_share']:.2f}%。",
            f"- 风控卖出占卖出金额 {100*b['risk_share_of_sale_notional']:.2f}%；5个交易日内反向成交 {s['reverse_5d']} 笔。反向交易只标记，不能自动判定无效。",
            f"- 下跌日买入金额占比 {100*s['buy_on_down_notional_share']:.2f}%，浮亏时买入金额占比 {100*s['buy_underwater_notional_share']:.2f}%，普通卖出中盈利持仓金额占比 {100*s['ordinary_sell_profitable_share']:.2f}%。这些是描述性比例，不是因果能力证明。",'']
        cycles=pd.read_csv(r['saved_paths']['holding_cycles']);cycles.insert(0,'model',name);all_cycles.append(cycles)
        for path in [summary_path,*list((ROOT/'runs'/name).glob('*.parquet')),*list((ROOT/'holding_review'/name).glob('*.csv'))]:
            files[str(path)]=sha(path)
    lines+=['','172227笔成交、7436个回放日全部逐笔/逐日核验通过，执行问题0。',
        '核验范围：无持仓卖出、现金/份额非负、真实成交日期、0.5%不利滑点、0.03%手续费、9.8%方向限制、动作到目标仓位、风控/普通卖单拆分、最低普通成交额、每日现金/NAV/成本/盈亏恒等式。',
        '执行正确不等于贴近理想仓位控制。允许小数份额且无最低手续费的模型中，大量必要风控小单在数学上合法，但在95%上限附近频繁触发；不能将这些成交归功于RL。',
        '', '## 是否学会仓位控制','',
        '当前证据支持“有调仓和盈利减仓行为”，不支持“已经稳定学会借信号低吸高抛并将回撤控制在30%内”。4个模型平均仓位约93%，全期回撤全部超过30%。',
        '大部分板块周期持续多年，部分个别小尾仓持续存在；持仓时间长不等于期间承担了持续、有效的资本配置。记录保持真实数量，不靠人为留尾仓制造达标。','']+details
    early=pd.concat(all_cycles);early=early[early.early_full_exit]
    lines+=['## 未满月的完整清仓','',early[['model','code','entry_date','exit_date','holding_calendar_days','net_pnl']].to_markdown(index=False),'',
        '一个月按开仓日加一个自然月，不用固定30日代替；期末未清仓周期属于未结束观察，不当作完成周期。部分减仓不结束周期。',
        '', '## 保存与统计修复','',
        '- 原始订单、逐日BT持仓、账户账本、动作、逐笔审计和逐日决策审计都已保存；页面“保存文件”列出路径。',
        '- `sector_holding_cycles_all_models.csv` 是板块事件口径；旧 `holding_cycles_all_models.csv` 是FIFO匹配片段，不能用来判断开仓至清仓一个月。',
        '- 修复未平仓市值重复计入、部分减仓误当清仓、跨年首日收益漏计和逐日持仓起始天数为空的问题。每个模型的事件净盈亏合计与最终NAV闭合；年度回报连乘与全期回报一致。',
        '- 早期重复/错误导出与未验收v6试运行摘要已移至 `prior_export_debug`，原始实验数据保留。未修改生产规则、未重训、未采用强留尾仓方案。',
        '', '## 后续研究建议（本轮不执行）','',
        '先定义有经济意义的最低保留仓位和风险清仓例外，再把满月目标纳入训练环境/奖励与观察状态，而不是仅在执行后截断清仓。',
        '增加与信号、浮盈亏、回撤变化对应的动作分层分析，以及同执行、同仓位约束基线对照；需要消融实验才能判断概率、账户状态各自是否被有效利用。',
        '总仓位80%以上是实盘条件；应检验80–95%区间内主动增减仓，避免长期贴95%上限被动触发碎单。奖励调整后重新在2017–2021训练、2022选择，并保留新的时间验证。',
        '', '## 验证状态','',
        '记录、执行和模型加载相关26项测试通过；4模型API历史/详情/个券订单/组合持仓与落盘账本一致。浏览器已验证筛选和UTF-8 CSV下载。',
        '额外全套回归触及既有训练测试，torch反向传播发生Windows原生access violation（2次，含2线程限制）；未宣称训练测试通过，未修改冻结模型。正式重训前需单独排查，日志 `temp/rl_holding_full_tests.log`。']
    (ROOT/'holding_review/report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    pd.DataFrame(records).to_csv(ROOT/'holding_review/model_review_summary.csv',index=False,encoding='utf-8-sig')
    write_json(ROOT/'holding_review/source_hashes.json',files)
    manifest=read(ROOT/'run_manifest.json');manifest.update(holding_review='holding_review/report.md',
        sector_cycle_definition='flat-to-flat; calendar month; open cycles marked once; actual fill commissions',
        registered_runs={r['model']:r['run_tag'] for r in records},
        yearly_return_definition='previous year end NAV to current year end NAV; no yearly reset')
    if 'sector_holding_cycles_all_models.csv' not in manifest['files']:manifest['files'].append('sector_holding_cycles_all_models.csv')
    write_json(ROOT/'run_manifest.json',manifest)
    print(dict(models=len(records),orders=sum(r['orders'] for r in records),errors=sum(r['execution_issues'] for r in records),report=str(ROOT/'holding_review/report.md')),flush=True)


if __name__=='__main__':run()
