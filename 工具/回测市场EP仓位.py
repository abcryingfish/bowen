#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""整体法 E/P 仓位研究：次日开盘执行，独立研究代理，不是实盘成交回测。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

LABELS = {
    'full': '全仓基准', 'fixed76': '固定目标76%', 'linear': '原始E/P线性',
    'smooth20': '20日平滑线性', 'smooth60': '60日平滑线性',
    'convex': '原始E/P平方曲线', 'sine': '原始E/P正弦曲线',
    'sine20': '20日平滑正弦',
}


def grid_position(ep: pd.Series, power: float = 1.0) -> pd.Series:
    x = ((ep - 0.04) / 0.04).clip(0, 1)
    # 仓位50/52/.../100%；半格向上，浮点误差不改变边界。
    return (np.floor((0.50 + 0.50 * x ** power) / 0.02 + 0.5 + 1e-10) * 0.02).round(2)


def make_targets(ep: pd.Series) -> pd.DataFrame:
    targets = pd.DataFrame(index=ep.index)
    targets['full'], targets['fixed76'] = 1.0, 0.76
    targets['linear'] = grid_position(ep)
    for window in (20, 60):
        target = grid_position(ep.rolling(window, min_periods=window).mean())
        # 保留用户对原始E/P的硬边界，平滑仅用于区间内部。
        target = target.mask(ep <= 0.04, 0.50).mask(ep >= 0.08, 1.0)
        targets[f'smooth{window}'] = target.mask(ep.isna())
    targets['convex'] = grid_position(ep, power=2)
    x = ((ep - 0.04) / 0.04).clip(0, 1)
    sine_position = 0.50 + 0.50 * np.sin(np.pi * x / 2)
    targets['sine'] = (np.floor(sine_position / 0.02 + 0.5 + 1e-10) * 0.02).round(2)
    ep20 = ep.rolling(20, min_periods=20).mean()
    x20 = ((ep20 - 0.04) / 0.04).clip(0, 1)
    sine20_position = 0.50 + 0.50 * np.sin(np.pi * x20 / 2)
    target20 = (np.floor(sine20_position / 0.02 + 0.5 + 1e-10) * 0.02).round(2)
    targets['sine20'] = target20.mask(ep <= 0.04, 0.50).mask(ep >= 0.08, 1.0).mask(ep.isna())
    return targets


def load_market_returns(turnover_dir: Path, adjustment_dir: Path) -> pd.DataFrame:
    """只采用连续交易日且两日复权因子齐备的样本；缺失不补1。"""
    with duckdb.connect(config={'threads': 4}) as con:
        for name, directory in [('t_source', turnover_dir), ('a_source', adjustment_dir)]:
            con.read_parquet(str(directory / 'year=*/month=*/merged.parquet'),
                             union_by_name=True, hive_partitioning=True).create_view(name)
            if con.execute(f'SELECT count(*)-count(DISTINCT (htsc_code, CAST(time AS DATE))) FROM {name}').fetchone()[0]:
                raise ValueError(f'{name} 存在重复主键')
        return con.execute(r"""
            WITH t AS (
                SELECT CAST(time AS DATE) AS time, htsc_code, open, close,
                       total_market_val AS cap
                FROM t_source
                WHERE regexp_full_match(htsc_code, '((60|68)[0-9]{4}\.SH|(00|30)[0-9]{4}\.SZ)')
            ), calendar AS (
                SELECT time, lag(time) OVER (ORDER BY time) AS previous_day
                FROM (SELECT DISTINCT time FROM t)
            ), prices AS (
                SELECT t.*, a.adj_factor,
                    lag(t.time) OVER w AS previous_stock_day,
                    lag(t.close) OVER w AS previous_close,
                    lag(t.cap) OVER w AS previous_cap,
                    lag(a.adj_factor) OVER w AS previous_adj
                FROM t LEFT JOIN a_source a ON t.htsc_code=a.htsc_code AND t.time=CAST(a.time AS DATE)
                WINDOW w AS (PARTITION BY t.htsc_code ORDER BY t.time)
            ), selected AS (
                SELECT p.*, calendar.previous_day,
                    previous_stock_day = calendar.previous_day
                    AND isfinite(open) AND open > 0 AND isfinite(close) AND close > 0
                    AND isfinite(previous_close) AND previous_close > 0
                    AND isfinite(adj_factor) AND adj_factor > 0
                    AND isfinite(previous_adj) AND previous_adj > 0
                    AND isfinite(previous_cap) AND previous_cap > 0 AS valid
                FROM prices p JOIN calendar USING(time)
            ), totals AS (
                SELECT time, sum(cap) FILTER (WHERE isfinite(cap) AND cap > 0) AS total_cap
                FROM t GROUP BY time
            ), aggregate AS (
                SELECT s.time, s.previous_day, count(*) FILTER(WHERE valid) AS return_stocks,
                    sum(previous_cap) FILTER(WHERE valid) AS eligible_previous_cap,
                    sum(previous_cap * open * adj_factor / (previous_close * previous_adj))
                        FILTER(WHERE valid) AS open_value,
                    sum(previous_cap * close * adj_factor / (previous_close * previous_adj))
                        FILTER(WHERE valid) AS close_value
                FROM selected s GROUP BY s.time, s.previous_day
            )
            SELECT g.time, g.previous_day, return_stocks,
                   eligible_previous_cap / total_cap AS return_cap_coverage,
                   open_value / eligible_previous_cap - 1 AS overnight_return,
                   close_value / open_value - 1 AS intraday_return,
                   close_value / eligible_previous_cap - 1 AS market_return
            FROM aggregate g LEFT JOIN totals ON g.previous_day=totals.time ORDER BY g.time
        """).fetchdf()


def trade_to_target(stock: float, cash: float, target: float, cost: float) -> tuple[float, float, float, float]:
    """含费用的目标仓位精确解；确保100%仓位建仓也不会借入现金。"""
    nav = stock + cash
    gap = target * nav - stock
    delta = gap / (1 + target * cost if gap >= 0 else 1 - target * cost)
    fee = abs(delta) * cost
    stock, cash = stock + delta, cash - delta - fee
    if cash < -1e-10 or stock < -1e-10:
        raise ValueError('交易后资产或现金为负')
    return stock, max(0., cash), abs(delta) / nav, fee


def simulate(frame: pd.DataFrame, target: pd.Series, cost: float = .001, cash_rate: float = 0.) -> pd.DataFrame:
    """target 已按交易日shift(1)；旧持仓先承受隔夜收益，新目标开盘交易。"""
    cash, stock, last_target, previous_nav = 1., 0., None, 1.
    records = []
    for row, desired in zip(frame.itertuples(), target):
        if not np.isfinite(desired):
            raise ValueError('执行目标缺失，不静默填充')
        stock *= 1 + row.overnight_return
        days = (row.time - row.previous_day).days
        cash *= (1 + cash_rate) ** (days / 365.25)
        open_nav = stock + cash
        drift_position = stock / open_nav
        changed = last_target is None or abs(desired - last_target) > 1e-8
        # 固定76%对照允许2个百分点漂移；估值策略仅目标网格变化才交易。
        if target.name == 'fixed76' and abs(drift_position - desired) >= .02 - 1e-10:
            changed = True
        turnover, fee = 0., 0.
        if changed:
            stock, cash, turnover, fee = trade_to_target(stock, cash, float(desired), cost)
            last_target = float(desired)
        open_position = stock / (stock + cash)
        stock *= 1 + row.intraday_return
        nav = stock + cash
        records.append((row.time, desired, open_position, stock / nav, nav,
                        nav / previous_nav - 1, turnover, fee, int(changed)))
        previous_nav = nav
    return pd.DataFrame(records, columns=['time', 'target', 'open_position', 'close_position', 'nav',
                                          'return', 'turnover', 'fee', 'traded'])


def metrics(daily: pd.DataFrame, baseline_date: pd.Timestamp) -> dict:
    returns = daily['return'].to_numpy()
    nav = np.cumprod(1 + returns)
    peak = np.maximum.accumulate(np.r_[1., nav])[1:]
    years = (daily.time.iloc[-1] - baseline_date).days / 365.25
    cagr = nav[-1] ** (1 / years) - 1
    maxdd = np.min(nav / peak - 1)
    volatility = np.std(returns, ddof=1) * np.sqrt(252)
    return dict(start=str(daily.time.iloc[0].date()), end=str(daily.time.iloc[-1].date()),
                cumulative_return=float(nav[-1] - 1), annualized_return=float(cagr),
                max_drawdown=float(maxdd), volatility=float(volatility),
                sharpe=float(np.mean(returns) * 252 / volatility) if volatility > 0 else 0.,
                calmar=float(cagr / -maxdd) if maxdd < 0 else 0.,
                avg_position=float(daily.open_position.mean()),
                trades=int(daily.traded.sum()), turnover=float(daily.turnover.sum()))


def write_report(frame: pd.DataFrame, curves: dict, summary: pd.DataFrame, periods: pd.DataFrame,
                 sensitivity: pd.DataFrame, robustness: pd.DataFrame, output: Path, metadata: dict) -> None:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    colors = dict(full='#64748b', fixed76='#9333ea', linear='#2563eb', smooth20='#d97706', smooth60='#059669', convex='#db2777', sine='#dc2626', sine20='#0891b2')
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=.09,
                        row_heights=[.5, .28, .22], subplot_titles=['累计收益率：含仓位交易成本', '目标仓位：2%网格', '市场收益样本的市值覆盖率'])
    static, axes = plt.subplots(3, 1, figsize=(14, 10), sharex=True,
                                gridspec_kw={'height_ratios': [2, 1, .65]})
    for key, curve in curves.items():
        if key not in ['full', 'fixed76', 'linear', 'smooth20', 'sine', 'sine20']:
            continue
        times = [frame.previous_day.iloc[0], *curve.time.tolist()]
        returns = [0., *((curve.nav-1)*100).tolist()]
        trades = int(curve.traded.sum())
        trade_label = f'{LABELS[key]}（交易{trades:,}次，含建仓）'
        fig.add_trace(go.Scatter(x=times, y=returns, name=trade_label, line={'color': colors[key]}), row=1, col=1)
        axes[0].plot(times, returns, label=trade_label, color=colors[key], linewidth=1.2)
    for key in ['linear', 'smooth20', 'sine', 'sine20']:
        curve = curves[key]
        fig.add_trace(go.Scatter(x=curve.time, y=curve.target*100, name=LABELS[key]+'仓位', line={'color': colors[key]}), row=2, col=1)
        axes[1].plot(curve.time, curve.target*100, label=LABELS[key], color=colors[key], linewidth=.9)
    fig.add_trace(go.Scatter(x=frame.time, y=frame.return_cap_coverage*100, name='可用收益样本市值覆盖'), row=3, col=1)
    axes[2].plot(frame.time, frame.return_cap_coverage*100, color='#64748b')
    for ax, label in zip(axes, ['累计收益率（%）', '目标仓位（%）', '市值覆盖率（%）']):
        ax.set_ylabel(label)
        ax.grid(alpha=.2)
    axes[0].legend(ncol=2, fontsize=9)
    axes[1].legend(ncol=3, fontsize=9)
    static.suptitle('整体法 E/P 仓位研究：次日开盘执行，现金收益0%，单边成本10bp\n沪深样本代理；历史退市股未完整覆盖；非真实可交易全A指数', fontsize=13)
    static.tight_layout(rect=(0, 0, 1, .94))
    static.savefig(output/'市场EP仓位回测.png', dpi=150)
    plt.close(static)
    fig.update_layout(title='整体法 E/P 仓位研究（修正版）', template='plotly_white', height=1000,
                      hovermode='x unified', legend={'orientation': 'h', 'y': -.08}, margin={'b': 130})
    warning = '<p>沪深样本代理研究，现金收益0%，单边仓位成本10bp；不含底层股票重构成本、退市股完整历史。次日开盘执行，缺失复权不补1。2012—2018与后续分段仅为历史稳定性观察，不是预注册样本外验证。</p>'
    html = '<!doctype html><meta charset="utf-8"><title>E/P仓位研究</title><style>body{font:16px Microsoft YaHei,sans-serif;margin:32px}table{border-collapse:collapse;font-size:13px}td,th{padding:7px;border:1px solid #ccc}</style>'
    html += '<h1>整体法 E/P 仓位研究</h1>'+warning
    trade_rows = []
    for key in ['full', 'fixed76', 'linear', 'smooth20', 'sine', 'sine20']:
        curve = curves[key]
        count = int(curve.traded.sum())
        initial = int(curve.traded.iloc[0])
        trade_rows.append({'方案': LABELS[key], '交易次数（含首次建仓）': count,
                           '首次建仓': initial, '后续调仓次数': count-initial})
    html += '<h2>交易次数</h2><p>一次买入或卖出股票篮子的仓位调整计为一次；首次建仓单列。不是个股订单笔数，也不是买卖往返轮数，未强制期末清仓。</p>'
    html += pd.DataFrame(trade_rows).to_html(index=False)
    html += '<p>正弦方案：x=clip((当天E/P−4%)/4%,0,1)，目标仓位=50%+50%×sin(πx/2)，再按2个百分点舍入。使用当天E/P，不做20日平滑。正弦中间仓位高于线性，需结合平均仓位、回撤与分段结果判断收益变化。</p>'
    html += '<p>20日平滑正弦：先对E/P取过去20个交易日简单均值（含当天），再代入正弦公式并取整；不是对正弦仓位取20日均值。当天原始E/P≤4%或≥8%仍强制目标50%或100%，次日开盘执行。</p>'
    html += '<p>连续目标=50%+50%×clip((E/P−4%)/4%,0,1)，四舍五入到2%网格。平滑方案仅平滑区间内部，原始E/P≤4%/≥8%仍强制目标50%/100%。目标不变时不交易，实际仓位会随行情自然漂移；2%约束指目标变化，不保证每笔成交金额≥净值2%。</p>'
    html += fig.to_html(full_html=False, include_plotlyjs=True)
    for title, table in [('完整区间', summary), ('分段结果', periods), ('成本与现金收益敏感性', sensitivity),
                         ('上证指数、深证成指价格收益对照（不含分红）', robustness)]:
        display = table.drop(columns=['label'], errors='ignore').copy()
        display['strategy'] = display.strategy.map(LABELS)
        for column in ['cumulative_return', 'annualized_return', 'max_drawdown', 'volatility', 'avg_position', 'cost', 'cash_rate']:
            if column in display:
                display[column] = display[column].map(lambda x: f'{x:.2%}')
        display = display.rename(columns=dict(strategy='方案', start='起点', end='终点',
            cumulative_return='累计收益', annualized_return='年化收益', max_drawdown='最大回撤',
            volatility='年化波动', sharpe='夏普', calmar='卡玛', avg_position='平均仓位',
            trades='成交次数含建仓', turnover='累计换手倍数', period='区间', cost='单边成本',
            cash_rate='现金年收益', index_code='指数代码'))
        html += '<h2>'+title+'</h2>'+display.to_html(index=False, float_format=lambda x: f'{x:.3f}')
    (output/'市场EP仓位回测.html').write_text(html, encoding='utf-8')
    (output/'口径与核验.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')


def index_robustness(frame: pd.DataFrame, targets: pd.DataFrame, index_dir: Path) -> pd.DataFrame:
    results = []
    with duckdb.connect() as con:
        con.read_parquet(str(index_dir/'year=*/month=*/merged.parquet'), union_by_name=True).create_view('i')
        for code in ['000001.SH', '399001.SZ']:
            prices = con.execute('''SELECT time, lag(time) OVER w AS previous_day,
                open / lag(close) OVER w - 1 AS overnight_return, close / open - 1 AS intraday_return
                FROM i WHERE htsc_code=? WINDOW w AS (ORDER BY time) ORDER BY time''', [code]).fetchdf()
            prices = frame[['time']].merge(prices, on='time', how='left', validate='one_to_one')
            if prices.isna().any().any():
                raise ValueError(f'基准{code}数据缺失')
            for key in LABELS:
                curve = simulate(prices, targets[key])
                results.append(dict(index_code=code, strategy=key, **metrics(curve, prices.previous_day.iloc[0])))
    return pd.DataFrame(results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ep-file', type=Path, default=Path('outputs/market_earnings_yield_20260923/market_pe_daily.parquet'))
    parser.add_argument('--turnover-dir', type=Path, default=Path('D:/database/qmt_turnover_data'))
    parser.add_argument('--adjustment-dir', type=Path, default=Path('D:/database/stock_adj_daily/adj_factor_daily'))
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--index-dir', type=Path, default=Path('D:/database/index_data_daily'))
    parser.add_argument('--start-date', default='2012-01-01')
    parser.add_argument('--market-file', type=Path, help='可选：读取已核验的市场收益快照，保证映射对比使用相同底仓收益')
    args = parser.parse_args()
    ep = pd.read_parquet(args.ep_file)
    market = (pd.read_parquet(args.market_file) if args.market_file else
              load_market_returns(args.turnover_dir, args.adjustment_dir))
    for item in [ep, market]:
        item['time'] = pd.to_datetime(item.time).dt.normalize()
    market['previous_day'] = pd.to_datetime(market.previous_day)
    # 保留完整收益交易日，防止漏失估值日让shift跨过一日。
    # 先在完整E/P日历形成滞后信号，快照始于2012时也保留首日所需的2011信号。
    ep = ep.sort_values('time').reset_index(drop=True)
    raw_targets = make_targets(ep.earnings_yield_including_losses)
    lagged_targets = raw_targets.shift(1).assign(time=ep.time)
    frame = market.drop(columns=['earnings_yield_including_losses'], errors='ignore').merge(
        ep[['time', 'earnings_yield_including_losses']], on='time', how='left', validate='one_to_one')
    if not frame.time.is_monotonic_increasing or frame.time.duplicated().any():
        raise ValueError('市场快照日期未排序或重复')
    prior_ep_day = ep.time.shift(1)
    prior_dates = frame[['time','previous_day']].merge(pd.DataFrame(dict(time=ep.time, prior_ep_day=prior_ep_day)), on='time', how='left')
    relevant = prior_dates.time >= pd.Timestamp(args.start_date)
    if not (prior_dates.loc[relevant,'previous_day'] == prior_dates.loc[relevant,'prior_ep_day']).all():
        raise ValueError('E/P日历与市场交易日不一致')
    targets = frame[['time']].merge(lagged_targets, on='time', how='left', validate='one_to_one').drop(columns='time')
    selected = frame.time >= pd.Timestamp(args.start_date)
    frame, targets = frame.loc[selected].reset_index(drop=True), targets.loc[selected].reset_index(drop=True)
    if targets.isna().any().any() or not np.isfinite(frame[['market_return', 'overnight_return', 'intraday_return']]).all().all():
        raise ValueError('回测区间信号或收益缺失')
    if (frame[['overnight_return', 'intraday_return']] <= -1).any().any():
        raise ValueError('异常非正价格收益')
    np.testing.assert_allclose((1+frame.overnight_return)*(1+frame.intraday_return)-1, frame.market_return, atol=1e-12)
    curves = {key: simulate(frame, targets[key]) for key in LABELS}
    summary = pd.DataFrame([dict(strategy=key, label=LABELS[key], **metrics(curve, frame.previous_day.iloc[0])) for key, curve in curves.items()])
    periods = []
    for begin, end in [('2012-01-01', '2018-12-31'), ('2019-01-01', '2022-12-31'), ('2023-01-01', '2099-12-31')]:
        for key, curve in curves.items():
            mask = (curve.time >= begin) & (curve.time <= end)
            periods.append(dict(period=begin[:4]+'—'+str(curve.loc[mask].time.iloc[-1].year), strategy=key,
                                **metrics(curve.loc[mask], frame.loc[mask, 'previous_day'].iloc[0])))
    periods = pd.DataFrame(periods)
    sensitivity = []
    for cost, cash in [(0., 0.), (.003, 0.), (.001, .02)]:
        for key in LABELS:
            curve = simulate(frame, targets[key], cost=cost, cash_rate=cash)
            sensitivity.append(dict(strategy=key, cost=cost, cash_rate=cash, **metrics(curve, frame.previous_day.iloc[0])))
    sensitivity = pd.DataFrame(sensitivity)
    robustness = index_robustness(frame, targets, args.index_dir)
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(output/'市场代理收益与EP.parquet', index=False)
    pd.concat([curve.assign(strategy=key) for key, curve in curves.items()], ignore_index=True).to_parquet(output/'市场EP仓位逐日回测.parquet', index=False)
    summary.to_json(output/'回测汇总.json', orient='records', force_ascii=False, indent=2)
    periods.to_json(output/'分段结果.json', orient='records', force_ascii=False, indent=2)
    sensitivity.to_json(output/'成本与现金敏感性.json', orient='records', force_ascii=False, indent=2)
    robustness.to_json(output/'指数对照.json', orient='records', force_ascii=False, indent=2)
    annual = []
    for key, curve in curves.items():
        for year, group in curve.groupby(curve.time.dt.year):
            annual.append(dict(year=int(year), strategy=key, total_return=float((1+group['return']).prod()-1)))
    pd.DataFrame(annual).to_json(output/'逐年收益.json', orient='records', force_ascii=False, indent=2)
    metadata = dict(method_version='v2_next_open', start=str(frame.time.iloc[0].date()), end=str(frame.time.iloc[-1].date()),
        ep_source=str(args.ep_file), market_source=str(args.turnover_dir), adjustment_source=str(args.adjustment_dir),
        market_coverage_min=float(frame.return_cap_coverage.min()), market_coverage_mean=float(frame.return_cap_coverage.mean()),
        latest_ep=float(frame.earnings_yield_including_losses.iloc[-1]),
        next_target=raw_targets.loc[ep.time == frame.time.iloc[-1]].iloc[-1].to_dict(),
        market_snapshot=str(args.market_file) if args.market_file else None,
        sine_formula='round_to_2pct(0.50 + 0.50*sin(pi/2*clip((EP-0.04)/0.04,0,1)))',
        sine20_formula='SMA20(EP) enters sine formula; raw EP<=4% -> 50%, raw EP>=8% -> 100%; round to 2pct, next open',
        notes=[
            'E/P含负利润；4%以下50%、8%以上100%，2个百分点目标网格；边界含等号。',
            '当天收盘E/P，次日开盘执行；旧持仓承受隔夜收益，新持仓仅获得开盘后的收益。',
            '股票/现金账户随价格漂移，目标不变不调仓；目标变化2个百分点不等于每笔金额2%。',
            '固定76%是预设中间仓位对照，仓位漂移达2个百分点时再平衡。',
            '初始现金1，所有策略支付初始建仓成本；单边10bp，现金收益0；未计底层股票篮子重构成本和交易限制。',
            '收益代理按上日总市值加权；要求连续交易日行情、两日复权因子齐备；缺失剔除并重归一，禁止补1。',
            '收益样本随数据可得性变化、有幸存者及可用性选择偏差，停牌及退市不完整，不是可交易全A指数。',
            'E/P使用既有财报版本，未审计历史修订财报；信号与收益样本不完全一致。',
            '分段分析为历史诊断，并非真正样本外；不依据最高收益宣布最优。',
            '旧的v1目录为排错中间结果，不使用：隔夜时点、缺失复权、仓位漂移成本口径均由此版替代。'])
    write_report(frame, curves, summary, periods, sensitivity, robustness, output, metadata)
    print(summary.to_string(index=False))
    print(periods[['period','strategy','annualized_return','max_drawdown']].to_string(index=False))
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    print(robustness[['index_code','strategy','annualized_return','max_drawdown']].to_string(index=False))


if __name__ == '__main__':
    main()
