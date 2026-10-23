"""保存动作解释、已有成本输入与后续特征建议，不修改模型。"""
from pathlib import Path
import pandas as pd
from .decision_explanation_review import OUT
from .adjustment_effect_review import ROOT,MODELS,read,write
from .finalize_adjustment_effect_review import NAMES


def run():
    checks=[];tables=[];sensitivities=[]
    for model in MODELS:
        check=read(OUT/model/'verification.json')
        assert check['maximum_action_error']<=2e-5
        checks.append(check)
        tables.append(pd.read_csv(OUT/model/'condition_rates.csv'))
        probes=pd.read_csv(OUT/model/'local_sensitivity.csv')
        for (feature,direction),g in probes.groupby(['feature','direction']):
            sensitivities.append(dict(model=model,feature=feature,direction=int(direction),samples=len(g),
                mean_target_change_bp=g.own_target_change_bp.mean(),
                mean_absolute_target_change_bp=g.own_target_change_bp.abs().mean(),
                maximum_absolute_target_change_bp=g.own_target_change_bp.abs().max(),
                increase_share=g.own_target_change_bp.gt(0).mean(),decrease_share=g.own_target_change_bp.lt(0).mean()))
    conditions=pd.concat(tables,ignore_index=True)
    conditions.to_csv(OUT/'condition_rates_all_models.csv',index=False,encoding='utf-8-sig')
    sensitivity=pd.DataFrame(sensitivities)
    sensitivity.to_csv(OUT/'sensitivity_summary.csv',index=False,encoding='utf-8-sig')
    lines=['# RLv5在什么情况下加减仓，以及成本输入是否缺失', '',
        '结论：持仓浮盈亏百分比已经输入，BT持仓均价已间接参与。当前不存在按盈利/亏损阈值强制调仓的旧规则；神经网络先提议仓位，再经总仓位投影和执行过滤。抽样显示现有模型对当前持仓盈亏的局部响应很弱，不能把新增一列原始持仓成本等同于解决问题。', '',
        '## 确定的计算流程', '',
        '1. 90板块的市场收益/波动/相对强弱、三周期波谷看涨/波峰看跌及变化，加上仓位、浮盈亏、持仓时长、上次交易距离、上次调仓幅度，以及账户收益/回撤/现金等，输入PPO；LSTM-PPO另带历史记忆。',
        '2. 每板块动作范围[-1,1]，局部提议约为当前仓位+动作×2个百分点；总敞口动作按最多5个百分点提出总仓位变化。',
        '3. 提议共同投影到总仓位95%、单板块10%及有效性/单次变化约束。板块原始动作是正数，并不保证投影后目标一定高于当前仓位。',
        '4. 成交时重估现仓，先执行最小必要风险减仓。普通目标高于风控后的当前仓位才候选买入，低于才候选卖出。',
        '5. 普通调仓差额须达到max(净值0.01%, 当前/目标板块仓位较大值的5%)，且最终成交额至少净值0.01%。现金、单日总买卖20%换手及成本预算仍会缩小或取消订单。',
        '6. 涨幅超过9.8%禁买可卖，跌幅超过9.8%禁卖可买。close使用当日收盘参考价；next_open用次日开盘相对前收判断。',
        '7. 股价涨跌导致总仓位超过95%或单板块超过10%，会触发必要风险减仓，无须模型看跌。30%回撤目标并非每日硬止损；80%为累计平均仓位奖励/评估目标，不是每日硬下限。', '',
        '例如仓位5%→目标5.1%，差0.1个百分点小于约0.255个百分点门槛，一般不成交；5%→5.5%才达到门槛，仍须经过现金/风险/换手过滤。次日开盘价格变化可能使昨晚小幅降目标、次日却需要买入恢复目标，不能仅按昨晚仓位差解释实际成交。', '',
        '## 成本和盈亏已经如何进入', '',
        '- 板块动态输入floating_pnl = 当前收盘/BT平均持仓成本 - 1；不是完全缺少盈亏或成本信息。',
        '- BT平均成本使用实际买入成交价，已经含买入滑点。该单项浮盈亏未完整计入买入手续费和潜在卖出费用。',
        '- 账户包含已实现/未实现盈亏与回撤；板块层面没有完整的逐板块累计已实现净盈亏、最高浮盈回吐或上次加减仓参考价。',
        '- 初始80%建仓、最大95%等执行约束与模型学习倾向应分开；不能把风控成交解释为成本/盈利信号触发。', '',
        '## 真实行为：PPO次日开盘，2024年以后', '',
        '分母为具有有效、至少净值0.01%持仓的板块×决策日，包含不交易。仅普通买卖，不含初始建仓和强制风控。以下是关联比例，不是模型内部阈值。', '',
        '|当时状态|样本机会|加仓概率|减仓概率|',
        '|---|---:|---:|---:|']
    desired=['全部有效持仓','20日跌至少5%','20日涨至少5%','持仓浮亏至少10%','持仓浮盈至少20%',
        '20日看涨比看跌高至少5个百分点','20日看跌比看涨高至少5个百分点','账户回撤至少20%','账户回撤低于5%']
    frame=conditions[conditions.model.eq('ppo_next_open_seed29')&conditions.period.eq('recent')].set_index('condition')
    for name in desired:
        row=frame.loc[name]
        lines.append(f'|{name}|{int(row.opportunities)}|{row.buy_rate:.2%}|{row.sell_rate:.2%}|')
    lines += ['', '同一板块可能在亏损状态加仓，也可能减仓；看涨概率高也不必然买入。模型同时接收90个板块与账户状态，且成交受到投影和隔夜价格影响。', '',
        '## 对冻结模型的局部检查', '',
        f'四模型共{sum(c["predictions_verified"] for c in checks)}次真实决策的输入从账本恢复，推理输出与原保存动作一致；最大误差{max(c["maximum_action_error"] for c in checks):.2g}。', '',
        '每个模型抽取2024年后的65个日期，每日从权重至少0.5%的持仓中固定随机抽3个板块，共195个日期×板块案例，覆盖52–55个板块。保留原LSTM历史状态，只改当前一个板块：三周期看涨或看跌概率±5个百分点（同步更新概率变化列），或当前浮盈亏±10个百分点。浮盈亏干预按隐含成本改变同步调整账户已实现/未实现分配，保持两者总和不变；它是状态敏感性，不是重新构造一段真实成本历史。', '',
        '|模型|盈利率提高10个百分点后：目标仓位平均绝对变化(bp)|盈利增加时减仓方向占比|看涨概率提高5个百分点：目标仓位平均绝对变化(bp)|',
        '|---|---:|---:|---:|']
    for model in MODELS:
        g=sensitivity[sensitivity.model.eq(model)&sensitivity.direction.eq(1)].set_index('feature')
        pnl,bull=g.loc['floating_pnl'],g.loc['bull_current']
        lines.append(f'|{NAMES[model]}|{pnl.mean_absolute_target_change_bp:.6f}|{pnl.decrease_share:.1%}|{bull.mean_absolute_target_change_bp:.6f}|')
    lines += ['', '1bp仓位=0.01个百分点。以5%现仓为例，普通调仓门槛约25bp。局部盈亏/概率变化造成的目标变化通常远低于此门槛，且方向不稳定。这里只能判断这些采样状态的单日局部响应；不能断言整个历史记忆无用、所有状态下不看信号，也不能把该表当全局因果特征重要性。', '',
        '## 建议下一版补充的状态（尚未实现或重训）', '',
        '1. 剩余持仓的净浮盈亏：按含分摊买入手续费的剩余成本，与预计扣卖出滑点/手续费后的清算净值比较。买入滑点已经在成本中，不重复扣。',
        '2. 板块持仓期间的价格回撤、最高净浮盈及回吐：区分刚开始盈利、趋势延续与利润明显回落；加减仓导致成本基准变化时须重新定义可比口径。',
        '3. 板块累计已实现净盈亏与当前未实现净盈亏分开：减仓兑现的利润不能丢失，也不能与剩余仓位浮盈重复计算。',
        '4. 距最近一次加仓/减仓成交参考价的相对距离、对应时间间隔。现有last_delta_weight仅提供上一笔仓位变化，没有完整价格参照。',
        '5. 可加仓额度、可减仓额度以及回撤预算，帮助模型理解仓位约束；继续用相对比例，避免直接输入绝对金额或绝对均价。', '',
        '先检验现有盈亏输入的缩放、训练充分性和策略响应，再比较新增状态的消融效果。当前已有盈亏百分比，单独重复添加“价格/成本-1”不会增加信息。固定“赚20%卖、亏10%买”属于新增规则策略，不等同RL学会仓位控制，也可能重现卖早/越跌越买的问题。', '',
        '各模型actual_examples.csv保存真实交易案例；condition_rates_all_models.csv保存所有分组；local_sensitivity.csv保存每次干预目标变化。未修改模型、核心执行或原始回测。', '']
    (OUT/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    for model in MODELS:
        info=read(ROOT/'holding_review'/model/'published.json')
        path=Path(info['saved_paths']['summary']);summary=read(path)
        summary.setdefault('审计文件',{}).update({'加减仓决策与成本输入说明':str(OUT/'report.md'),
            '加减仓条件统计CSV':str(OUT/model/'condition_rates.csv'),
            '冻结模型局部敏感性CSV':str(OUT/model/'local_sensitivity.csv'),
            '加减仓真实案例CSV':str(OUT/model/'actual_examples.csv')})
        temporary=path.with_suffix('.decision_review.tmp');write(temporary,summary);temporary.replace(path)
    write(OUT/'verification.json',dict(models=len(checks),predictions_verified=sum(c['predictions_verified'] for c in checks),
        maximum_action_error=max(c['maximum_action_error'] for c in checks),models_unchanged=True,per_model=checks))
    print(str(OUT/'report.md'))


if __name__=='__main__':run()
