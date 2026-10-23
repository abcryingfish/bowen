#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtrader 原生成交/持仓与既有动态融资账本交叉核对；独立离线研究入口。"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import backtrader as bt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
LABELS = {'full': '全仓', 'fixed76': '固定目标76%', 'linear': '原始线性',
          'smooth20': '20日平滑线性', 'sine': '原始正弦', 'sine20': '20日平滑正弦'}


class FinancingBroker(bt.brokers.BackBroker):
    """原生股票 broker + 显式融资负债。绝不改写撮合、手续费或持仓估值函数。"""
    params = (('annual_interest', .04),)

    def start(self):
        super().start()
        self.debt = self.interest_due = self.interest_total = self.interest_paid_total = 0.
        self.day_interest = self.day_paid = self.day_draw = self.day_repay = 0.

    def begin_day(self, day, previous_day):
        elapsed = (day - previous_day).days
        if elapsed <= 0:
            raise ValueError('日期间隔必须为正')
        self.day_interest = self.debt * self.p.annual_interest * elapsed / 365.
        self.interest_due += self.day_interest
        self.interest_total += self.day_interest
        self.day_paid = self.day_draw = self.day_repay = 0.

    def settle_month(self, day, previous_day):
        if day.to_period('M') != previous_day.to_period('M'):
            self.day_paid = self.interest_due
            self.cash -= self.day_paid
            self.interest_paid_total += self.day_paid
            self.interest_due = 0.

    def fund_order(self, required_cash):
        # 银行借款同时增加 broker 现金和显式负债，不是外部本金注入。
        # 1分钱只防止原生成交对浮点负现金的拒单，成交后立即自动归还。
        need = max(required_cash, 0.) - self.cash
        if need > 0:
            amount = need + .01
            self.cash += amount
            self.debt += amount
            self.day_draw += amount

    def next(self):
        super().next()  # Backtrader 原生订单检查、撮合、佣金和持仓记账
        repay = min(max(self.cash, 0.), self.debt)
        self.cash -= repay
        self.debt -= repay
        self.day_repay += repay
        self._get_value()  # 还款后刷新原生资产估值；债务由 net_equity 另扣

    def net_equity(self):
        return self.getvalue() - self.debt - self.interest_due


class BasketFeed(bt.feeds.PandasData):
    lines = ('target',)
    params = (('target', 'target'),)


def make_feed_frame(frame, key):
    if frame.empty or frame.time.duplicated().any() or not frame.time.is_monotonic_increasing:
        raise ValueError('输入为空、重复或未排序')
    returns = frame[['overnight_return', 'intraday_return']].to_numpy(float)
    if not np.isfinite(returns).all() or (returns <= -1).any():
        raise ValueError('无效市场收益')
    targets = frame[key].to_numpy(float)
    if not np.isfinite(targets).all() or ((targets < .5) | (targets > 1.)).any():
        raise ValueError('目标仓位必须在50%至100%之间')
    # 将冻结的两个收益段还原成一条合成证券价格，绝不读取旧账户收益。
    previous_close = 1000.
    rows = []
    for row in frame.itertuples(index=False):
        opening = previous_close * (1 + row.overnight_return)
        closing = opening * (1 + row.intraday_return)
        rows.append(dict(time=row.time, open=opening, close=closing,
            high=max(opening, closing), low=min(opening, closing), volume=1e12,
            openinterest=0., target=float(getattr(row, key))))
        previous_close = closing
    return pd.DataFrame(rows).set_index('time')


class EPFinancingStrategy(bt.Strategy):
    params = (('initial_equity', 1e7), ('drift_threshold', .02), ('previous_days', None))

    def __init__(self):
        self.last_target = None
        self.records, self.executions = [], []
        self.pending = None
        self.fee_total = 0.
        self.previous_equity = self.p.initial_equity
        self.prepared_date = None

    def prenext_open(self):
        self.next_open()

    def nextstart_open(self):
        self.next_open()

    def next_open(self):
        day = pd.Timestamp(self.data.datetime.date(0))
        if day == self.prepared_date:
            raise RuntimeError('同日重复开盘')
        self.prepared_date = day
        if self.pending is not None:
            raise RuntimeError('上一订单未完成')
        broker = self.broker
        previous_day = self.p.previous_days[day]
        broker.begin_day(day, previous_day)
        opening = float(self.data.open[0])
        stock_open = self.position.size * opening
        equity_open = stock_open + broker.getcash() - broker.debt - broker.interest_due
        if equity_open <= 0:
            raise ValueError('开盘净资产非正，终止回测')
        target = float(self.data.target[0])  # 输入已滞后一日，禁止再次 shift
        changed = self.last_target is None or abs(target-self.last_target) > 1e-8
        drift = abs(stock_open/(2*equity_open)-target) >= max(self.p.drift_threshold, 1e-10)
        breach = broker.debt+broker.interest_due-max(broker.getcash(), 0.) > equity_open+1e-7
        broker.settle_month(day, previous_day)
        self.today = dict(time=day, target=target, equity_open=equity_open,
            target_changed=int(changed), drift_trigger=int(drift), credit_breach_before=int(breach),
            opening_price=opening, closing_price=float('nan'), stock_before_trade=stock_open,
            previous_equity=self.previous_equity, trade_reason='', trade_value=0., fee=0.,
            order_ref=0, order_completed=False)
        if changed or drift or breach:
            # 只求目标订单金额；买卖后现金、股票数量、手续费均由 BT broker 计算。
            exposure = 2*target
            gap = exposure*equity_open-stock_open
            commission = broker.getcommissioninfo(self.data).p.commission
            delta = gap/(1+exposure*commission if gap >= 0 else 1-exposure*commission)
            self.today['trade_reason'] = ('initial' if self.last_target is None else 'target_change' if changed
                else 'credit_reduction' if breach else 'position_drift')
            self.last_target = target
            size = abs(delta)/opening  # 合成篮子允许小数份额，无A股整手/个股限制
            if size > 0:
                planned_fee = broker.getcommissioninfo(self.data).getcommission(size, opening)
                broker.fund_order(delta+planned_fee if delta > 0 else 0.)
                self.pending = self.buy(size=size) if delta > 0 else self.sell(size=size)
                self.pending.addinfo(reason=self.today['trade_reason'])
                self.today['order_ref'] = self.pending.ref
        broker.fund_order(0.)  # 月度付息且无股票订单时仍处理现金缺口

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return
        if order.status != order.Completed:
            raise RuntimeError(f'Backtrader订单未成交: {order.ref} {order.getstatusname()}')
        day = pd.Timestamp(bt.num2date(order.executed.dt).date())
        if day != self.today['time']:
            raise RuntimeError('订单未在指定开盘执行')
        if not np.isclose(order.executed.price, self.today['opening_price'], rtol=0, atol=1e-9):
            raise RuntimeError('成交价不等于当天开盘价')
        executed_value = order.executed.size*order.executed.price
        self.today.update(trade_value=executed_value, fee=order.executed.comm, order_completed=True)
        self.executions.append(dict(time=day, order_ref=order.ref, status=order.getstatusname(),
            size=order.executed.size, price=order.executed.price, signed_value=executed_value,
            commission=order.executed.comm, reason=order.info.reason))
        self.pending = None

    def next(self):
        if self.prepared_date != pd.Timestamp(self.data.datetime.date(0)) or self.pending is not None:
            raise RuntimeError('开盘初始化或订单成交缺失')
        broker = self.broker
        opening, closing = self.today['opening_price'], float(self.data.close[0])
        stock_open, stock_close = self.position.size*opening, self.position.size*closing
        equity_after = stock_open+broker.getcash()-broker.debt-broker.interest_due
        equity = broker.net_equity()  # 使用 BT 持仓和原生资产估值，不按收益率直接递推净值
        if equity <= 0:
            raise ValueError('收盘净资产非正，终止回测')
        tolerance = max(self.p.initial_equity, equity_after)*1e-9
        if broker.debt+broker.interest_due > equity_after+tolerance:
            raise RuntimeError('开盘成交后融资超过净资产')
        if not np.isclose(equity, stock_close+broker.getcash()-broker.debt-broker.interest_due, atol=1e-7):
            raise RuntimeError('BT估值与资产负债不一致')
        fee, value = self.today['fee'], self.today['trade_value']
        traded = int(abs(value) > tolerance)
        self.fee_total += fee
        self.today.update(closing_price=closing, shares=self.position.size, stock=stock_close,
            stock_after_open_trade=stock_open, cash=broker.getcash(), debt=broker.debt,
            accrued_interest=broker.interest_due, interest=broker.day_interest,
            interest_paid=broker.day_paid, interest_total=broker.interest_total,
            interest_paid_total=broker.interest_paid_total, fee_total=self.fee_total,
            equity_after_trade=equity_after, equity=equity, nav=equity/self.p.initial_equity,
            daily_return=equity/self.previous_equity-1, position=stock_open/(2*equity_after),
            equity_exposure=stock_open/equity_after, broker_gross_assets=broker.getvalue(),
            traded=traded, trade_reason=self.today['trade_reason'] if traded else '')
        self.records.append(self.today.copy())
        self.previous_equity = equity


def run_backtrader(frame, key, initial_equity=1e7, annual_interest=.04, cost=.001, drift_threshold=.02):
    if initial_equity <= 0 or annual_interest < 0 or not 0 <= cost < .5 or drift_threshold < 0:
        raise ValueError('无效回测参数')
    feed_frame = make_feed_frame(frame, key)
    cerebro = bt.Cerebro(cheat_on_open=True, stdstats=False)
    broker = FinancingBroker(annual_interest=annual_interest)
    broker.setcash(initial_equity)
    broker.setcommission(commission=cost, stocklike=True, leverage=1.)
    broker.set_coo(True)
    cerebro.setbroker(broker)
    cerebro.adddata(BasketFeed(dataname=feed_frame))
    cerebro.addstrategy(EPFinancingStrategy, initial_equity=initial_equity,
        drift_threshold=drift_threshold, previous_days=dict(zip(frame.time, frame.previous_day)))
    strategy = cerebro.run(runonce=False, preload=True)[0]
    curve, orders = pd.DataFrame(strategy.records), pd.DataFrame(strategy.executions)
    if len(curve) != len(frame):
        raise RuntimeError('Backtrader日期数量不匹配')
    return curve, orders


def curve_metrics(curve, baseline, initial_equity=1e7):
    nav = curve.equity.to_numpy()/initial_equity
    years = (curve.time.iloc[-1]-baseline).days/365.25
    return dict(cumulative_return=float(nav[-1]-1), annualized_return=float(nav[-1]**(1/years)-1),
        max_drawdown=float(np.min(nav/np.maximum.accumulate(np.r_[1., nav])[1:]-1)),
        trades=int(curve.traded.sum()), average_equity_exposure=float(curve.equity_exposure.mean()),
        final_equity=float(curve.equity.iloc[-1]), total_interest=float(curve.interest.sum()),
        total_fees=float(curve.fee.sum()))


def render(output, old, current, summary, comparison, cost=.001, annual_interest=.04):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    fig = make_subplots(rows=3, cols=2, subplot_titles=list(LABELS.values()), vertical_spacing=.09)
    static, axes = plt.subplots(3, 2, figsize=(15, 11))
    for i, (key, label) in enumerate(LABELS.items()):
        a, b = old[old.strategy.eq(key)], current[current.strategy.eq(key)]
        for data, name, color, dash in [(a, '原计算', '#64748b', 'solid'), (b, 'Backtrader', '#e87916', 'dash')]:
            fig.add_trace(go.Scatter(x=data.time, y=data.nav-1, name=name, legendgroup=name,
                showlegend=i==0, line=dict(color=color, dash=dash),
                hovertemplate='%{x|%Y-%m-%d}<br>%{y:.6%}<extra>'+name+'</extra>'),row=i//2+1,col=i%2+1)
            axes.flat[i].plot(data.time, data.nav-1, color=color, ls='--' if dash=='dash' else '-', label=name, lw=1.2)
        axes.flat[i].set_title(label)
        axes.flat[i].yaxis.set_major_formatter(PercentFormatter(1))
        axes.flat[i].grid(alpha=.2)
        axes.flat[i].legend()
    static.suptitle('同输入、同融资规则：原计算与 Backtrader 累计收益对照\n合成市场篮子，非逐只股票实盘成交模拟', fontsize=14)
    static.tight_layout(rect=(0, 0, 1, .94))
    static.savefig(output/'Backtrader收益对照.png',dpi=160)
    plt.close(static)
    fig.update_layout(title='原计算与 Backtrader：六方案累计收益曲线', height=1100, template='plotly_white')
    fig.update_yaxes(tickformat='.0%')
    table = summary[['label','cumulative_return','annualized_return','max_drawdown','trades','average_equity_exposure','final_equity']].copy()
    for col in ['cumulative_return','annualized_return','max_drawdown','average_equity_exposure']:
        table[col] = table[col].map(lambda x:f'{x:.6%}')
    table.final_equity = table.final_equity.map(lambda x:f'{x:,.6f}')
    table = table.rename(columns=dict(label='策略',cumulative_return='累计收益',annualized_return='年化收益',
        max_drawdown='最大回撤',trades='成交次数',average_equity_exposure='平均实际仓位',final_equity='期末自有净资产/元'))
    html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Backtrader对照</title><style>body{font:15px Microsoft YaHei,sans-serif;margin:28px}table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:8px}p{line-height:1.8}</style><h1>Backtrader动态融资交叉验证</h1>'
    html += '<p>市场收益和滞后一日仓位使用同一冻结输入。合成证券价格由隔夜和日内收益还原；Backtrader 1.9.78.123 的原生 broker 执行开盘市价单、记录小数份额、扣手续费和按收盘价估值。借款及ACT/365利息用独立负债扩展，原生资产减负债得到自有净资产；没有调用旧模拟函数。</p>'
    html += f'<p>初始自有资金1000万元，融资额度随净资产1:1变化，年利率{annual_interest:.1%}，单边费用{cost:.2%}，滑点0。沿用目标变化、2个百分点归一化仓位漂移及额度超限再平衡。平均实际仓位=开盘调仓后股票市值/自有净资产，因此约100%至200%。首日开盘建仓、月初结息；未强制期末平仓。</p>'
    html += '<p>这是引擎交叉核验，仍使用有停牌、复权起点、退市和样本筛选缺陷的原收益代理；未模拟个股成交、底层篮子重构成本或实际券商强平。两引擎一致不表示数据与假设已被独立证实。</p>'
    compact = comparison[['label','max_abs_equity_difference','final_equity_difference',
        'different_trade_days','different_trade_reasons','completed_bt_orders']].copy()
    compact = compact.rename(columns=dict(label='策略',max_abs_equity_difference='逐日净资产最大差额/元',
        final_equity_difference='期末净资产差额/元',different_trade_days='成交标记不同的天数',
        different_trade_reasons='调仓原因不同的天数',completed_bt_orders='BT实际完成订单数'))
    html += table.to_html(index=False)+'<h2>逐日差异</h2>'+compact.to_html(index=False)
    html += fig.to_html(full_html=False,include_plotlyjs=True)+'</html>'
    (output/'Backtrader收益对照.html').write_text(html,encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-file',type=Path,default=ROOT/'outputs/market_ep_margin_inputs_20260923/融资场景共同输入.parquet')
    parser.add_argument('--reference-dir',type=Path,default=ROOT/'outputs/market_ep_dynamic_financing_4pct_20260923')
    parser.add_argument('--output-dir',type=Path,default=ROOT/'outputs/market_ep_backtrader_compare_20260923')
    parser.add_argument('--cost',type=float,default=.001,help='单边手续费比例，例如0.0003代表0.03%')
    parser.add_argument('--interest-rate',type=float,default=.04)
    args = parser.parse_args()
    reference_meta = json.loads((args.reference_dir/'融资口径.json').read_text(encoding='utf-8'))
    if not np.isclose(reference_meta['cost'],args.cost) or not np.isclose(reference_meta['annual_interest'],args.interest_rate):
        raise ValueError('参照账本费率或利率不同，请先生成同参数的参照结果')
    frame = pd.read_parquet(args.input_file)
    previous = pd.read_parquet(args.reference_dir/'融资逐日账户.parquet')
    summaries, comparisons, curves, all_orders, daily_differences = [], [], [], [], []
    for key, label in LABELS.items():
        curve, orders = run_backtrader(frame,key,cost=args.cost,annual_interest=args.interest_rate)
        old = previous[previous.strategy.eq(key)].reset_index(drop=True)
        if not curve.time.equals(old.time):
            raise ValueError('旧账本与BT日期不一致')
        metric = curve_metrics(curve,frame.previous_day.iloc[0])
        old_metric = curve_metrics(old,frame.previous_day.iloc[0])
        summaries.append(dict(strategy=key,label=label,**metric))
        comparison = dict(strategy=key,label=label)
        for col in ['equity','stock','cash','debt','accrued_interest','interest','fee','trade_value','equity_exposure']:
            comparison['max_abs_'+col+'_difference'] = float((curve[col]-old[col]).abs().max())
        difference = pd.DataFrame(dict(time=curve.time, strategy=key))
        for col in ['equity','stock','cash','debt','accrued_interest','interest','fee','trade_value','equity_exposure','traded']:
            difference[col+'_difference'] = curve[col]-old[col]
        difference['old_trade_reason'], difference['bt_trade_reason'] = old.trade_reason, curve.trade_reason
        daily_differences.append(difference)
        comparison['different_trade_days'] = int((curve.traded!=old.traded).sum())
        comparison['different_trade_reasons'] = int((curve.trade_reason!=old.trade_reason).sum())
        comparison['completed_bt_orders'] = len(orders)
        for col, value in metric.items():
            comparison[col+'_difference'] = value-old_metric[col]
        comparisons.append(comparison)
        curves.append(curve.assign(strategy=key))
        all_orders.append(orders.assign(strategy=key))
        print(label, json.dumps(metric,ensure_ascii=False), flush=True)
    args.output_dir.mkdir(parents=True,exist_ok=True)
    daily, orders = pd.concat(curves,ignore_index=True), pd.concat(all_orders,ignore_index=True)
    summary, comparison = pd.DataFrame(summaries), pd.DataFrame(comparisons)
    daily.to_parquet(args.output_dir/'Backtrader逐日账户.parquet',index=False)
    orders.to_parquet(args.output_dir/'Backtrader原生成交.parquet',index=False)
    pd.concat(daily_differences,ignore_index=True).to_parquet(args.output_dir/'两引擎逐日差异.parquet',index=False)
    summary.to_json(args.output_dir/'Backtrader汇总.json',orient='records',force_ascii=False,indent=2,double_precision=15)
    comparison.to_json(args.output_dir/'两引擎逐项差异.json',orient='records',force_ascii=False,indent=2,double_precision=15)
    meta = dict(backtrader_version=bt.__version__,backtrader_module=bt.__file__,
        cost=args.cost,annual_interest=args.interest_rate,slippage=0.,
        input_file=str(args.input_file.resolve()),input_sha256=hashlib.sha256(args.input_file.read_bytes()).hexdigest(),
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        reference_ledger_sha256=hashlib.sha256((args.reference_dir/'融资逐日账户.parquet').read_bytes()).hexdigest(),
        trading_days=len(frame),account_rows=len(daily),completed_orders=len(orders),
        execution='native BackBroker market orders with cheat_on_open; only prelagged signals and current open used for sizing',
        debt='explicit principal and unpaid ACT/365 interest; broker gross value minus liabilities',
        cash_rounding_buffer='Borrow at most 0.01 yuan extra before native execution to avoid floating-point negative cash; repay immediately on the same day, no extra overnight debt or interest.',
        average_position='mean(open stock market value / post-fee own net equity)',
        limitations='Same incomplete synthetic market basket; not individual-stock execution or actual broker liquidation.')
    (args.output_dir/'运行口径.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    render(args.output_dir,previous,daily,summary,comparison,cost=args.cost,annual_interest=args.interest_rate)
    print(comparison.to_string(index=False))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
