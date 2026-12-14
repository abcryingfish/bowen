#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ETF 网页信号离线择时研究；只读生产数据，输出独立研究快照。

文件清单、JSON 输出与日志组织复制自 tenam_drop_research.py 后独立修改。
不注册网页策略，不改生产因子，不写全局缓存。
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import itertools
import math
import hashlib
import json
import time
import urllib.request
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from numba import njit

ROOT = Path(__file__).resolve().parents[2]
DATA = Path('D:/database')
OUTPUT = ROOT / 'outputs/etf_signal_timing_20261105'
ASOF = '2026-11-04'
START = '2021-11-05'
WARMUP = '2020-01-01'
ALIASES = {'A500': '中证A500', '纳指': '纳斯达克100', '纳指100': '纳斯达克100',
           '纳斯达克': '纳斯达克100', '日经': '日经225', '金': '黄金',
           '科创AI': '科创人工智能', '科创创业': '科创创业50', '券商': '证券'}
CHIP_DEPENDENTS = {'total_buy_signal', 'total_buy_signal_adjusted',
                  'total_buy_signal_adjusted_no_concentration', 'super_strong_bottom',
                  'tdx_signal_a', 'tdx_signal_b', 'tdx_strong_bottom',
                  'tdx_super_strong_bottom', 'tdx_five_day_level6',
                  'tdx_five_day_level6_no_concentration'}


def log(message):
    print(time.strftime('%H:%M:%S'), message, flush=True)


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2,
                                   default=str, allow_nan=False), encoding='utf-8')


def source_files(base, start=WARMUP, end=ASOF):
    result = []
    for path in sorted(Path(base).glob('year=*/month=*/merged.parquet')):
        parts = {x.split('=', 1)[0]: x.split('=', 1)[1] for x in path.parts if '=' in x}
        month = parts['year'] + '-' + parts['month']
        if start[:7] <= month <= end[:7]:
            result.append(path)
    return result


def signature(paths):
    h = hashlib.sha256()
    for path in paths:
        stat = path.stat()
        h.update(f'{path.as_posix()}|{stat.st_size}|{stat.st_mtime_ns}\n'.encode('utf-8'))
    return h.hexdigest()


def connect():
    con = duckdb.connect()
    con.execute('SET threads=2')
    con.execute("SET memory_limit='4GB'")
    return con


def prepare(output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'factors').mkdir(exist_ok=True)
    with urllib.request.urlopen('http://127.0.0.1:8000/api/market/factors?interval=1day', timeout=30) as r:
        catalog = json.load(r)
    write_json(output / 'catalog_snapshot.json', catalog)
    con = connect()
    market_files = source_files(DATA / 'ETF_basic_data_daily', '2010-01-01')
    con.execute('CREATE TEMP TABLE market AS SELECT * FROM read_parquet(?)', [[str(x) for x in market_files]])
    pool = con.execute("""
        WITH recent AS (SELECT * FROM market WHERE time BETWEEN DATE '2026-10-08' AND DATE '2026-11-04'),
        liquid AS (SELECT htsc_code,count(*) n,count(DISTINCT time) dates,
          count(*) FILTER(WHERE open>0 AND high>0 AND low>0 AND close>0
            AND isfinite(open) AND isfinite(high) AND isfinite(low) AND isfinite(close)
            AND high>=greatest(open,close,low) AND low<=least(open,close,high)
            AND volume>0 AND value>0 AND isfinite(volume) AND isfinite(value)) valid_n,
          avg(value) adv20,min(value) min20 FROM recent GROUP BY htsc_code),
        history AS (SELECT htsc_code,min(time) first_date,max(time) last_date FROM market GROUP BY htsc_code)
        SELECT l.*,u.name,u.sector_names,h.first_date,h.last_date FROM liquid l
        JOIN history h USING(htsc_code)
        LEFT JOIN read_parquet('D:/database/ETF_sector_members/etf_universe.parquet') u USING(htsc_code)
        WHERE n=20 AND dates=20 AND valid_n=20 AND min20>=100000000
        ORDER BY htsc_code
    """).df()
    assert len(pool) == 245, f'原始候选池发生变化：{len(pool)}'
    pool['name_group'] = pool['name'].str.split('ETF').str[0].map(lambda x: ALIASES.get(x, x))
    old = pool[pool.first_date < pd.Timestamp('2021-11-04')].copy()
    # 先筛满五年，再在组内按最弱日成交额、均额与代码排序，避免新产品挤掉老产品。
    selected = old.sort_values(['min20', 'adv20', 'htsc_code'], ascending=[False, False, True]).drop_duplicates('name_group')
    selected = selected.sort_values('htsc_code').reset_index(drop=True)
    selected['asset_bucket'] = np.where(selected.sector_names.str.contains('ETF股票型'), 'stock',
                               np.where(selected.sector_names.str.contains('ETF跨境型'), 'cross_border', 'other'))
    selected['equity_sample'] = selected.asset_bucket.isin(['stock', 'cross_border'])
    assert len(old) == 114 and len(selected) == 65 and selected.equity_sample.sum() == 49
    pool.to_parquet(output / 'liquid_245.parquet', index=False)
    old.to_parquet(output / 'eligible_114.parquet', index=False)
    selected.to_parquet(output / 'universe_65.parquet', index=False)
    selected = selected[selected.equity_sample].reset_index(drop=True)
    selected.to_parquet(output / 'universe_49.parquet', index=False)
    codes = selected.htsc_code.tolist()
    con.register('chosen', selected[['htsc_code']])
    market = con.execute('SELECT m.* FROM market m JOIN chosen c USING(htsc_code) WHERE time BETWEEN ?::DATE AND ?::DATE ORDER BY time,htsc_code', [WARMUP, ASOF]).df()
    assert not market.duplicated(['htsc_code', 'time']).any()
    market['time'] = pd.to_datetime(market.time).dt.normalize()
    market['vwap_raw'] = market['value'] / market['volume']
    market['vwap_valid'] = (np.isfinite(market.vwap_raw) & (market.volume > 0)
                           & (market.vwap_raw >= market.low * .99)
                           & (market.vwap_raw <= market.high * 1.01))
    # 用户明确要求 ETF 不复权：不读取或应用任何分红/复权事件。
    market.to_parquet(output / 'market_panel.parquet', index=False)
    index_files = source_files(DATA / 'index_data_daily')
    index = con.execute("SELECT time,open,high,low,close,volume,value FROM read_parquet(?) WHERE htsc_code='000001.SH' AND time BETWEEN ?::DATE AND ?::DATE ORDER BY time", [[str(p) for p in index_files], WARMUP, ASOF]).df()
    assert not index.time.duplicated().any() and len(index) > 1500
    index.to_parquet(output / 'sse_index.parquet', index=False)
    calendar = pd.DatetimeIndex(index.time)
    write_json(output / 'axes.json', {'dates': [str(x.date()) for x in calendar], 'codes': codes})
    def wide(field):
        return market.pivot(index='time', columns='htsc_code', values=field).reindex(index=calendar, columns=codes)
    close = wide('close')
    amount = wide('value')
    vwap = wide('vwap_raw').where(wide('vwap_valid').fillna(False).astype(bool))
    np.savez_compressed(output / 'market_arrays.npz', close=close.to_numpy(), vwap=vwap.to_numpy(),
                        volume=wide('volume').to_numpy(), amount=amount.to_numpy())
    write_json(output / 'market_quality.json', {
        'calendar_days': len(calendar), 'raw_rows': len(market),
        'missing_price_cells': int(close.isna().sum().sum()),
        'invalid_vwap_rows': int((~market.vwap_valid).sum()),
        'price_jumps_over_30pct': int((close.pct_change(fill_method=None).abs() > .30).sum().sum()),
    })
    config = {
        'as_of': ASOF, 'research_start': START, 'warmup_start': WARMUP,
        'train': [START, '2023-12-31'], 'validation': ['2024-01-01', '2024-12-31'],
        'holdout': ['2025-01-01', ASOF], 'initial_cash_per_etf': 1000000,
        'commission_one_way': .0003, 'slippage_one_way': .0005,
        'commission_source': 'backtrader/settings.py COMMISSION',
        'slippage_source': '用户确认：单边佣金万三、滑点万五',
        'adjustment': 'none_user_requested',
        'execution': 'T日收盘信号，T+1全天VWAP；买入信号进、卖出信号出；冲突时卖出优先',
        'order_lot': 100, 'max_daily_participation': .01,
        'partial_fill': '未完成目标保留，之后按每日1%成交量上限继续执行；反向信号覆盖目标',
        'event_screen_horizons': [5, 20, 60],
        'continuous_threshold': '各ETF过去252日分位数；阈值shift(1)，至少126个有效历史观测；20%/80%',
        'universe_counts': {'liquid': 245, 'old': 114, 'dedup': 65, 'equity': 49},
        'catalog_count': len(catalog['factors']), 'market_signature': signature(market_files),
        'limitations': ['当前流动性与存续池回溯，存在幸存者/选池偏差，时间留出不等于完全点时无偏',
                       '名称粗去重，不等于按指数或持仓去重',
                       '使用现有网页原始信号；ETF信号来自未复权价格，分红/拆分可能影响信号',
                       '用户指定不复权，收益只含原始价格变化，不计分红现金或拆分调整',
                       '日VWAP为理想执行基准；尚不能验证盘口、逐分钟冲击与保证成交',
                       '每只ETF独立100万元，组合曲线为49个独立账户等初始资金汇总'],
    }
    write_json(output / 'config.json', config)
    log(f'准备完成：网页 {len(catalog["factors"])} 因子，49只ETF，原始价格，上证指数参考已保存')


def audit(output):
    catalog = json.loads((output / 'catalog_snapshot.json').read_text(encoding='utf-8'))
    axes = json.loads((output / 'axes.json').read_text(encoding='utf-8'))
    dates, codes = pd.DatetimeIndex(axes['dates']), axes['codes']
    groups = {}
    for group in catalog['groups']:
        for factor in group.get('children', []):
            groups.setdefault(factor, []).append(group['group_id'])
    con = connect()
    con.register('chosen', pd.DataFrame({'htsc_code': codes}))
    records = []
    for number, factor in enumerate(catalog['factors']):
        memberships = groups.get(factor, [])
        row = {'factor': factor, 'label': catalog['factor_labels'].get(factor, factor),
               'groups': ','.join(memberships), 'status': '', 'reason': '', 'file_id': f'{number:04d}'}
        path = DATA / 'signal_daily' / ('factor=' + factor)
        if 'backup' in factor.lower() or '.bak' in factor.lower():
            row.update(status='excluded', reason='历史备份列，不是当前生产因子')
        elif ('v2_signal_peak_valley' == factor or 'lookback' in factor.lower()
              or (DATA / 'signal_daily_label' / ('factor=' + factor)).exists()):
            row.update(status='excluded', reason='事后/未来确认标签，用户明确排除')
        elif 'sector_peak_valley_model' in memberships:
            row.update(status='excluded', reason='板块专用模型，不是ETF点时预测')
        elif (factor in CHIP_DEPENDENTS or any(x.startswith('chip_') for x in memberships)):
            row.update(status='excluded', reason='个股筹码或其派生组合，不适用于ETF')
        elif any(x.startswith('stock_') or x == 'liquidity' for x in memberships):
            row.update(status='excluded', reason='个股专用基本面/风格/流动性/舆情因子')
        elif not path.is_dir():
            row.update(status='excluded', reason='普通日频库没有该因子实体，可能为展示/派生字段')
        else:
            files = source_files(path)
            try:
                if not files:
                    row.update(status='excluded', reason='研究区间没有分区')
                else:
                    latest_count = con.execute('SELECT count(*) FROM read_parquet(?) f JOIN chosen c USING(htsc_code) WHERE isfinite(try_cast(f.value AS DOUBLE))', [str(files[-1])]).fetchone()[0]
                    if not latest_count:
                        row.update(status='excluded', reason='最新分区没有49只ETF的有效记录')
                    else:
                        cache = output / 'factors' / (row['file_id'] + '.npz')
                        file_signature = signature(files)
                        meta = cache.with_suffix('.json')
                        old_meta = json.loads(meta.read_text(encoding='utf-8')) if meta.exists() else {}
                        if cache.exists() and old_meta.get('signature') == file_signature and old_meta.get('codes') == codes:
                            arr = np.load(cache)['values']
                        else:
                            frame = con.execute('SELECT f.htsc_code,f.time,try_cast(f.value AS DOUBLE) AS "value" FROM read_parquet(?) f JOIN chosen c USING(htsc_code) WHERE time BETWEEN ?::DATE AND ?::DATE', [[str(p) for p in files], WARMUP, ASOF]).df()
                            if frame.duplicated(['htsc_code', 'time']).any():
                                raise ValueError('因子存在重复主键')
                            frame['time'] = pd.to_datetime(frame.time)
                            arr = frame.pivot(index='time', columns='htsc_code', values='value').reindex(index=dates, columns=codes).to_numpy(dtype=float)
                            arr[~np.isfinite(arr)] = np.nan
                            np.savez_compressed(cache, values=arr)
                            write_json(meta, {'signature': file_signature, 'factor': factor, 'files': len(files), 'codes': codes})
                        active = arr[dates >= START]
                        finite = np.isfinite(active)
                        train = arr[(dates >= START) & (dates < '2024-01-01')]
                        val = arr[(dates >= '2024-01-01') & (dates < '2025-01-01')]
                        row.update(coverage=float(finite.mean()), train_coverage=float(np.isfinite(train).mean()),
                                   validation_coverage=float(np.isfinite(val).mean()), codes_with_data=int(finite.any(axis=0).sum()),
                                   minimum=float(np.nanmin(active)) if finite.any() else None,
                                   maximum=float(np.nanmax(active)) if finite.any() else None)
                        if row['train_coverage'] < .8 or row['validation_coverage'] < .8:
                            row.update(status='excluded', reason='训练或验证期覆盖不足80%，不补零/前填')
                        elif np.nanstd(train) < 1e-12:
                            row.update(status='excluded', reason='训练期常量，没有可检验的信号变化')
                        else:
                            row.update(status='ready', reason='ETF覆盖通过，进入因果时点及事件筛查')
            except Exception as exc:
                row.update(status='error', reason=f'{type(exc).__name__}: {exc}')
        records.append(row)
        if number % 25 == 0 or number + 1 == len(catalog['factors']):
            pd.DataFrame(records).to_parquet(output / 'factor_audit.parquet', index=False)
            log(f'因子审计 {number+1}/{len(catalog["factors"])}，可检验 {sum(r["status"]=="ready" for r in records)}')
    pd.DataFrame(records).to_parquet(output / 'factor_audit.parquet', index=False)
    write_json(output / 'factor_audit_summary.json', pd.DataFrame(records).groupby(['status', 'reason']).size().rename('count').reset_index().to_dict('records'))


def load_axes(output):
    axes = json.loads((output / 'axes.json').read_text(encoding='utf-8'))
    return pd.DatetimeIndex(axes['dates']), axes['codes']


def quality_filter(output):
    """用户明确选择：剔除研究期原始日收盘跳变超过30%的ETF。"""
    dates, codes = load_axes(output)
    market = np.load(output / 'market_arrays.npz')
    # 停牌/缺行日不能切断异常识别：比较同一ETF相邻有效原始观测。
    # 只用于剔除异常标的；执行行情仍保留缺失，绝不前填成交报价。
    panel = pd.read_parquet(output / 'market_panel.parquet').sort_values(['htsc_code', 'time'])
    panel['raw_return'] = panel.groupby('htsc_code').close.pct_change(fill_method=None)
    anomalies = panel[(panel.raw_return.abs() > .30) & (panel.time >= START)]
    bad_columns = np.array([code in set(anomalies.htsc_code) for code in codes])
    excluded = []
    universe = pd.read_parquet(output / 'universe_49.parquet').set_index('htsc_code')
    for j in np.flatnonzero(bad_columns):
        rows = anomalies[anomalies.htsc_code == codes[j]]
        excluded.append({'code': codes[j], 'name': universe.loc[codes[j], 'name'],
                         'dates': rows.time.dt.strftime('%Y-%m-%d').tolist(),
                         'raw_returns': rows.raw_return.tolist()})
    if len(codes) == 39 and not excluded:
        log('主样本已是39只，无需重复过滤')
        return
    assert len(codes) == 49 and len(excluded) == 10
    keep = ~bad_columns
    active_codes = [code for j, code in enumerate(codes) if keep[j]]
    write_json(output / 'excluded_price_jumps.json', excluded)
    arrays = {name: market[name][:, keep] for name in market.files}
    market.close()
    np.savez_compressed(output / 'market_arrays.npz', **arrays)
    write_json(output / 'axes.json', {'dates': [str(x.date()) for x in dates], 'codes': active_codes})
    universe.loc[active_codes].reset_index().to_parquet(output / 'universe_39.parquet', index=False)
    for path in (output / 'factors').glob('*.npz'):
        arr = np.load(path)['values']
        assert arr.shape[1] == 49
        np.savez_compressed(path, values=arr[:, keep])
        meta = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
        meta['codes'] = active_codes
        write_json(path.with_suffix('.json'), meta)
    config = json.loads((output / 'config.json').read_text(encoding='utf-8'))
    config['universe_counts']['active_after_user_quality_filter'] = 39
    config['quality_filter'] = '用户选择排除研究期出现绝对日涨跌幅超过30%的10只ETF；不修改其原始价格'
    config['limitations'] = [x.replace('49个独立账户', '39个独立账户') for x in config['limitations']]
    config['limitations'].append('异常价格ETF按完整研究期识别后排除，属于事后数据质量选池；不能称完全点时无偏')
    write_json(output / 'config.json', config)
    log('主回测股票池已更新：49只排除10只，保留39只；未应用任何复权')


def causality(output):
    """截断输入重算：未来K线不能改变已产生的过去因子。"""
    import sys
    zxw = ROOT / 'ZXW因子'
    if str(zxw) not in sys.path:
        sys.path.append(str(zxw))
    panel = pd.read_parquet(output / 'market_panel.parquet')
    sample = panel[(panel.htsc_code == '510300.SH') & (panel.time < '2025-01-01')].sort_values('time')
    frames = {letter: sample.set_index('time')[[field]].rename(columns={field: '510300.SH'})
              for letter, field in [('O', 'open'), ('H', 'high'), ('L', 'low'), ('C', 'close'), ('V', 'volume')]}
    funcs = [
        ('MACD因子', 'build_d_class_factor_bundle'), ('KDJ因子', 'build_kdj_factor_bundle'),
        ('抄底因子', 'build_bottom_fishing_factor_bundle'), ('洪抄底', 'build_bottom_fishing_factor_bundle'),
        ('均线因子', 'build_moving_average_factor_bundle'), ('均线因子', 'build_ma_class_zxw_bundle'),
        ('RSI', 'build_rsi_factor_bundle'), ('OBV因子', 'build_obv_factor_bundle'),
        ('唐奇安下通道', 'build_donchian_lower_channel_factor_bundle'),
        ('动态波动率通道', 'build_dynamic_volatility_channel_factor_bundle'),
        ('新HL占比', 'build_new_hl_ratio_factor_bundle'), ('布林带策略', 'build_boll_strategy_factor_bundle'),
        ('卖出MACD', 'build_macd_sell_factor_bundle'), ('总卖出信号', 'build_total_sell_signal_bundle'),
        ('总卖出信号测试', 'build_total_sell_pair_test_bundle'), ('卖出因子_量能', 'build_sell_factor_volume_bundle'),
        ('放量下跌因子', 'build_volume_drop_factor_bundle'), ('板块动量策略常用因子', 'build_momentum_factor_bundle'),
    ]
    results, covered = [], set()
    def check_bundle(label, compute):
        full = compute(frames)
        if 'factor_dfs' in full:
            full = full['factor_dfs']
        for cutoff in [600, 950]:
            short = compute({k: v.iloc[:cutoff].copy() for k, v in frames.items()})
            if 'factor_dfs' in short:
                short = short['factor_dfs']
            for name, values in short.items():
                if not isinstance(values, pd.DataFrame) or name not in full:
                    continue
                target = full[name].iloc[:cutoff].to_numpy(dtype=float)
                current = values.to_numpy(dtype=float)
                passed = target.shape == current.shape and np.allclose(target, current, rtol=1e-9, atol=1e-9, equal_nan=True)
                covered.add(name)
                results.append({'module': label, 'factor': name, 'cutoff_rows': cutoff,
                                'passed': bool(passed), 'error': ''})
        log(f'因果截断校验：{label} 完成')
    for name, function in funcs:
        try:
            module = importlib.import_module(name)
            fn = getattr(module, function)
            parameters = inspect.signature(fn).parameters
            def compute(inputs, fn=fn, parameters=parameters):
                return fn(**{k: v for k, v in inputs.items() if k in parameters})
            check_bundle(name + '.' + function, compute)
        except Exception as exc:
            results.append({'module': name, 'factor': '', 'cutoff_rows': 0, 'passed': False,
                            'error': f'{type(exc).__name__}: {exc}'})
    pure = importlib.import_module('纯技术面因子_bundle')
    for indicator in pure.INDICATOR_NAMES:
        try:
            def compute(inputs, indicator=indicator):
                raw = pure._compute_indicator(indicator, **inputs, H_adj=inputs['H'], L_adj=inputs['L'], C_adj=inputs['C'])
                return {indicator + '_' + k: v for k, v in raw.items()}
            check_bundle('pure_' + indicator, compute)
        except Exception as exc:
            results.append({'module': 'pure_' + indicator, 'factor': '', 'cutoff_rows': 0,
                            'passed': False, 'error': f'{type(exc).__name__}: {exc}'})
    result = pd.DataFrame(results)
    result.to_parquet(output / 'causality_checks.parquet', index=False)
    failing = set(result.loc[~result.passed & (result.factor != ''), 'factor'])
    audited = pd.read_parquet(output / 'factor_audit.parquet')
    # 四个基础信号只是已验证因子的>0变换；不使用筹码分支。
    for factor, parent in {'tdx_signal_e': 'mac_total', 'tdx_signal_k': 'kline_bottom',
                           'tdx_signal_i': 'ma_class_zxw', 'tdx_signal_r': 'r_condition'}.items():
        if parent in covered and parent not in failing:
            covered.add(factor)
    for i, row in audited.iterrows():
        if row.status != 'ready':
            continue
        if row.factor in failing:
            audited.loc[i, ['status', 'reason']] = ['excluded', '未来输入改变过去因子，截断因果校验失败']
        elif row.factor not in covered:
            audited.loc[i, ['status', 'reason']] = ['excluded', '未完成计算来源的因果截断核验，保守排除']
    audited.to_parquet(output / 'factor_audit.parquet', index=False)
    write_json(output / 'causality_summary.json', {'comparisons': len(result), 'failed_factors': sorted(failing),
               'module_errors': result[result.error != ''].to_dict('records'),
               'covered_factors': len(covered), 'final_ready': int((audited.status == 'ready').sum())})
    log(f'因果校验完成：{len(result)}项；失败因子{len(failing)}；可测{int((audited.status=="ready").sum())}')


def regimes(close):
    """机械阶段，不使用后续涨跌标注；0是横盘/过渡，±1是方向趋势。"""
    frame = pd.DataFrame(close)
    ma60 = frame.rolling(60, min_periods=60).mean()
    slope = ma60 / ma60.shift(20) - 1
    out = np.zeros(frame.shape, dtype=np.int8)
    out[((frame > ma60) & (slope > .01)).to_numpy()] = 1
    out[((frame < ma60) & (slope < -.01)).to_numpy()] = -1
    out[~np.isfinite(slope.to_numpy())] = 9
    return out


def trigger_variants(values, dates):
    """分类只看训练值；连续阈值逐时点使用此前252日，不含当天。"""
    train = values[(dates >= START) & (dates < '2024-01-01')]
    finite_train = train[np.isfinite(train)]
    if not len(finite_train):
        return []
    unique = np.unique(np.round(finite_train, 10))
    finite = np.isfinite(values)
    result = []
    if len(unique) <= 16 and np.any(unique == 0):
        if np.any(unique > 0):
            result.append(('positive', '>0', finite & (values > 0)))
        if np.any(unique < 0):
            result.append(('negative', '<0', finite & (values < 0)))
    else:
        frame = pd.DataFrame(values)
        past = frame.shift(1).rolling(252, min_periods=126)
        lo, hi = past.quantile(.2).to_numpy(), past.quantile(.8).to_numpy()
        result.append(('low20', '低于此前252日20%分位数', finite & np.isfinite(lo) & (values < lo)))
        result.append(('high80', '高于此前252日80%分位数', finite & np.isfinite(hi) & (values > hi)))
    return result


def period_masks(dates):
    return {'train': (dates >= START) & (dates < '2024-01-01'),
            'validation': (dates >= '2024-01-01') & (dates < '2025-01-01'),
            'holdout': (dates >= '2025-01-01') & (dates <= ASOF)}


def event_study(output):
    dates, codes = load_axes(output)
    market = np.load(output / 'market_arrays.npz')
    vwap, close = market['vwap'], market['close']
    own = regimes(close)
    sse = pd.read_parquet(output / 'sse_index.parquet').set_index('time').reindex(dates)
    market_regime = np.repeat(regimes(sse[['close']].to_numpy()), len(codes), axis=1)
    np.savez_compressed(output / 'regimes.npz', etf=own, sse=market_regime)
    scopes = {'all': np.ones_like(own, dtype=bool)}
    for label, values in [('etf', own), ('sse', market_regime)]:
        for name, value in [('up', 1), ('down', -1), ('sideways', 0)]:
            scopes[label + '_' + name] = values == value
    masks = period_masks(dates)
    audit_frame = pd.read_parquet(output / 'factor_audit.parquet')
    ready = audit_frame[audit_frame.status == 'ready'].copy()
    trigger_meta, event_rows, arrays = [], [], []
    seen = {}
    forward = {}
    # 因子日t的次日VWAP入场；h个交易日后VWAP观察，不包含t收盘收益。
    for horizon in [5, 20, 60]:
        forward[horizon] = pd.DataFrame(vwap).shift(-(horizon + 1)).to_numpy() / pd.DataFrame(vwap).shift(-1).to_numpy() - 1
    pretest = dates < '2025-01-01'
    for count, row in enumerate(ready.to_dict('records')):
        values = np.load(output / 'factors' / (row['file_id'] + '.npz'))['values']
        for variant, description, raw in trigger_variants(values, dates):
            trigger_id = row['factor'] + '::' + variant
            # 只以训练/验证期输入识别重复，留出收益不参与去重和选型。
            key = hashlib.sha256(np.packbits(raw[pretest]).tobytes()).hexdigest()
            duplicate_of = seen.get(key)
            index = len(arrays)
            meta = {'trigger_id': trigger_id, 'factor': row['factor'], 'label': row['label'],
                    'condition': description, 'variant': variant, 'groups': row['groups'],
                    'array_index': index, 'duplicate_of': duplicate_of}
            trigger_meta.append(meta)
            arrays.append(raw)
            if duplicate_of:
                continue
            seen[key] = trigger_id
            onset = raw & ~np.vstack([np.zeros((1, raw.shape[1]), bool), raw[:-1]])
            for period in ['train', 'validation']:
                period_mask = masks[period]
                for horizon in [5, 20, 60]:
                    indices = np.flatnonzero(period_mask)
                    matured = period_mask.copy()
                    matured[max(indices[0], indices[-1] - horizon):] = False
                    ret = forward[horizon]
                    for scope, regime_mask in scopes.items():
                        eligible = matured[:, None] & regime_mask & np.isfinite(ret)
                        events = onset & eligible
                        n = int(events.sum())
                        if n == 0:
                            continue
                        den = eligible.sum(axis=0)
                        baseline = np.divide(np.where(eligible, ret, 0).sum(axis=0), den,
                                             out=np.full(len(codes), np.nan), where=den > 0)
                        excess = ret - baseline[None, :]
                        event_returns = ret[events]
                        event_excess = excess[events]
                        per_code_n = events.sum(axis=0)
                        per_code_mean = np.divide(np.where(events, excess, 0).sum(axis=0), per_code_n,
                                                 out=np.full(len(codes), np.nan), where=per_code_n > 0)
                        event_rows.append({'trigger_id': trigger_id, 'period': period, 'horizon': horizon,
                            'scope': scope, 'events': n, 'codes': int((per_code_n > 0).sum()),
                            'mean_return': float(event_returns.mean()), 'median_return': float(np.median(event_returns)),
                            'win_rate': float((event_returns > 0).mean()), 'mean_excess': float(event_excess.mean()),
                            'code_mean_excess': float(np.nanmean(per_code_mean)),
                            'positive_code_share': float(np.nanmean(per_code_mean[np.isfinite(per_code_mean)] > 0))})
        if count % 50 == 0:
            log(f'事件筛查 {count+1}/{len(ready)}；原始条件 {len(arrays)}，不同条件 {len(seen)}')
    trigger_tensor = np.array(arrays, dtype=bool)
    np.savez_compressed(output / 'triggers.npz', values=trigger_tensor)
    pd.DataFrame(trigger_meta).to_parquet(output / 'trigger_catalog.parquet', index=False)
    events = pd.DataFrame(event_rows)
    events.to_parquet(output / 'event_study_train_validation.parquet', index=False)
    # 分别挑买入与避险信号，验证期选型之前看不到留出收益。
    base = events[(events.horizon == 20) & (events.scope == 'all')]
    train = base[base.period == 'train'].set_index('trigger_id')
    val = base[base.period == 'validation'].set_index('trigger_id')
    merged = train.add_prefix('train_').join(val.add_prefix('val_'), how='inner')
    metadata = pd.DataFrame(trigger_meta).set_index('trigger_id')
    merged = merged.join(metadata[['factor', 'label', 'condition', 'groups', 'array_index']])
    merged.to_parquet(output / 'signal_ranking.parquet')
    pools = {}
    for side, sign in [('buy', 1), ('sell', -1)]:
        candidates = merged[(merged.train_events >= 40) & (merged.val_events >= 15)
                            & (merged.train_codes >= 8) & (merged.val_codes >= 5)].copy()
        candidates['train_alpha'] = sign * candidates.train_code_mean_excess
        candidates['val_alpha'] = sign * candidates.val_code_mean_excess
        candidates = candidates[(candidates.train_alpha > 0) & (candidates.val_alpha > 0)]
        candidates['selection_score'] = np.minimum(candidates.train_alpha, candidates.val_alpha)
        candidates = candidates.sort_values(['selection_score', 'val_events'], ascending=False)
        chosen, family_counts = [], {}
        for trigger_id, r in candidates.iterrows():
            family = r['groups'].split(',')[0] or r['factor'].split('_')[0]
            if family_counts.get(family, 0) >= 2:
                continue
            chosen.append({'trigger_id': trigger_id, 'label': r['label'], 'condition': r['condition'],
                           'array_index': int(r['array_index']), 'family': family,
                           'train_alpha': float(r.train_alpha), 'validation_alpha': float(r.val_alpha),
                           'selection_score': float(r.selection_score)})
            family_counts[family] = family_counts.get(family, 0) + 1
            if len(chosen) >= 12:
                break
        pools[side] = chosen
    write_json(output / 'signal_shortlist_pre_holdout.json', pools)
    write_json(output / 'screen_summary.json', {'ready_factors': len(ready), 'conditions': len(arrays),
                                               'distinct_conditions': len(seen),
                                               'buy_candidates': len(pools['buy']), 'sell_candidates': len(pools['sell'])})
    log(f'事件筛查完成，冻结买入候选{len(pools["buy"])}个、卖出候选{len(pools["sell"])}个')


@njit(cache=True)
def simulate(buy, sell, close, vwap, volume, start, stop, commission=.0003,
             slippage=.0005, participation=.01, initial_cash=1000000.0, lot=100):
    """独立账户；收盘信号滞后一日；目标延续、容量受限、100份整手。"""
    length, columns = stop - start, close.shape[1]
    nav = np.ones((length, columns))
    exposure = np.zeros((length, columns))
    holdings = np.zeros((length, columns))
    cash_paths = np.zeros((length, columns))
    cash = np.full(columns, initial_cash)
    shares = np.zeros(columns)
    target = np.zeros(columns, dtype=np.int8)
    last_close = np.zeros(columns)
    fees = np.zeros(columns)
    buys = np.zeros(columns, dtype=np.int64)
    sells = np.zeros(columns, dtype=np.int64)
    closed = np.zeros(columns, dtype=np.int64)
    wins = np.zeros(columns, dtype=np.int64)
    partial = np.zeros(columns, dtype=np.int64)
    start_cash = np.full(columns, initial_cash)
    for t in range(start, stop):
        for j in range(columns):
            if t > 0:
                if sell[t - 1, j]:
                    target[j] = 0
                elif buy[t - 1, j]:
                    target[j] = 1
            price = vwap[t, j]
            vol = volume[t, j]
            valid = np.isfinite(price) and price > 0 and np.isfinite(vol) and vol > 0
            if valid:
                cap = math.floor(vol * participation / lot) * lot
                if target[j] == 0 and shares[j] > 0:
                    desired = shares[j]
                    quantity = min(desired, cap)
                    if quantity < desired:
                        partial[j] += 1
                    if quantity > 0:
                        gross = quantity * price * (1 - slippage)
                        charge = gross * commission
                        cash[j] += gross - charge
                        fees[j] += charge
                        shares[j] -= quantity
                        sells[j] += 1
                        if shares[j] < .5:
                            shares[j] = 0
                            closed[j] += 1
                            wins[j] += cash[j] > start_cash[j]
                elif target[j] == 1:
                    fill_price = price * (1 + slippage)
                    desired = math.floor(cash[j] / (fill_price * (1 + commission)) / lot) * lot
                    quantity = min(desired, cap)
                    if quantity < desired:
                        partial[j] += 1
                    if quantity > 0:
                        if shares[j] == 0:
                            start_cash[j] = cash[j]
                        gross = quantity * fill_price
                        charge = gross * commission
                        cash[j] -= gross + charge
                        fees[j] += charge
                        shares[j] += quantity
                        buys[j] += 1
            mark = close[t, j]
            if np.isfinite(mark) and mark > 0:
                last_close[j] = mark
            value = cash[j] + shares[j] * last_close[j]
            nav[t - start, j] = value / initial_cash
            exposure[t - start, j] = shares[j] * last_close[j] / value if value > 0 else 0
            holdings[t - start, j] = shares[j]
            cash_paths[t - start, j] = cash[j]
    return nav, exposure, holdings, cash_paths, fees, buys, sells, closed, wins, partial


def performance(nav, exposure, dates, benchmark=None, closed=None, wins=None):
    curve = nav.mean(axis=1)
    returns = np.diff(np.r_[1., curve]) / np.r_[1., curve[:-1]]
    years = max((dates[-1] - dates[0]).days + 1, 1) / 365.25
    running_max = np.maximum.accumulate(np.r_[1., curve])[1:]
    dd = curve / running_max - 1
    std = returns.std(ddof=1)
    result = {'total_return': float(curve[-1] - 1), 'cagr': float(curve[-1] ** (1 / years) - 1),
              'max_drawdown': float(dd.min()), 'sharpe': float(returns.mean() / std * np.sqrt(252)) if std > 0 else 0.,
              'average_exposure': float(exposure.mean()), 'etf_positive_share': float((nav[-1] > 1).mean()),
              'closed_trades': int(closed.sum()) if closed is not None else 0,
              'trade_win_rate': float(wins.sum() / closed.sum()) if closed is not None and closed.sum() else None}
    if benchmark is not None:
        bcurve = benchmark.mean(axis=1)
        bret = np.diff(np.r_[1., bcurve]) / np.r_[1., bcurve[:-1]]
        difference = returns - bret
        # 按标的的平均暴露缩放被动收益，仅作择时诊断，不冒充可交易基准。
        individual_bret = np.diff(np.vstack([np.ones((1, nav.shape[1])), benchmark]), axis=0) / np.vstack([np.ones((1, nav.shape[1])), benchmark[:-1]])
        matched = (individual_bret * exposure.mean(axis=0)[None, :]).mean(axis=1)
        alpha = returns - matched
        hac_var = float(np.var(alpha, ddof=1))
        centered = alpha - alpha.mean()
        for lag in range(1, min(21, len(alpha))):
            hac_var += 2 * (1 - lag / 21) * float(np.dot(centered[lag:], centered[:-lag]) / len(alpha))
        se = np.sqrt(max(hac_var, 1e-16) / len(alpha))
        t_stat = float(alpha.mean() / se)
        result.update(excess_total_return=float(curve[-1] - bcurve[-1]),
                      annualized_timing_alpha=float(alpha.mean() * 252), timing_alpha_t=t_stat,
                      timing_alpha_p=float(.5 * math.erfc(t_stat / np.sqrt(2))),
                      etf_outperform_share=float((nav[-1] > benchmark[-1]).mean()),
                      benchmark_total_return=float(bcurve[-1] - 1),
                      mean_daily_excess=float(difference.mean()))
    return result


def study_inputs(output):
    dates, codes = load_axes(output)
    with np.load(output / 'market_arrays.npz') as f:
        market = {k: f[k] for k in f.files}
    triggers = np.load(output / 'triggers.npz')['values']
    meta = pd.read_parquet(output / 'trigger_catalog.parquet').set_index('trigger_id')
    r = np.load(output / 'regimes.npz')
    scopes = {'all': np.ones(market['close'].shape, bool)}
    for source in ['etf', 'sse']:
        for label, value in [('up', 1), ('down', -1), ('sideways', 0)]:
            scopes[source + '_' + label] = r[source] == value
        scopes[source + '_not_down'] = np.isin(r[source], [0, 1])
    assert triggers.shape[1:] == market['close'].shape == (len(dates), len(codes))
    return dates, codes, market, triggers, meta, scopes


def rule_signals(rule, triggers, meta, scopes):
    def combine(ids, op):
        arr = [triggers[int(meta.loc[key, 'array_index'])] for key in ids]
        return np.logical_and.reduce(arr) if op == 'and' else np.logical_or.reduce(arr)
    buy = combine(rule['buy'], rule.get('buy_op', 'or')) & scopes[rule.get('buy_scope', 'all')]
    sell = combine(rule['sell'], rule.get('sell_op', 'or')) & scopes[rule.get('sell_scope', 'all')]
    if rule.get('exit_when_blocked', False):
        sell = sell | ~scopes[rule['buy_scope']]
    return np.ascontiguousarray(buy), np.ascontiguousarray(sell)


def run_period(buy, sell, market, dates, mask, slippage=.0005, participation=.01):
    indices = np.flatnonzero(mask)
    return simulate(buy, sell, market['close'], market['vwap'], market['volume'],
                    int(indices[0]), int(indices[-1] + 1), slippage=slippage, participation=participation)


def passive_signals(shape):
    return np.ones(shape, bool), np.zeros(shape, bool)


def full_metrics(result, dates, benchmark):
    m = performance(result[0], result[1], dates, benchmark[0], result[7], result[8])
    m.update(codes_traded=int((result[5] > 0).sum()), buy_fill_days=int(result[5].sum()),
             sell_fill_days=int(result[6].sum()), partial_fill_days=int(result[9].sum()),
             commission_rmb=float(result[4].sum()), final_invested_accounts=int((result[2][-1] > 0).sum()))
    return m


def strategy_search(output):
    """只读取2024年及以前的收益进行选型；先落盘冻结，后另一个阶段评估留出。"""
    dates, codes, market, triggers, meta, scopes = study_inputs(output)
    masks = period_masks(dates)
    shortlist = json.loads((output / 'signal_shortlist_pre_holdout.json').read_text(encoding='utf-8'))
    buys = [x['trigger_id'] for x in shortlist['buy']]
    sells = [x['trigger_id'] for x in shortlist['sell']]
    assert buys and sells
    universe = meta[meta.duplicate_of.isna()].index.tolist()
    specs = []
    def add(buy, sell, category, **kwargs):
        specs.append(dict(buy=buy, sell=sell, buy_op='or', sell_op='or',
                          buy_scope='all', sell_scope='all', exit_when_blocked=False,
                          category=category) | kwargs)
    # 每个可检验条件都实际参与买入和卖出策略，另一端使用冻结的事件筛查锚点。
    for trigger in universe:
        if trigger != sells[0]:
            add([trigger], [sells[0]], 'all_condition_buy_anchor')
        if trigger != buys[0]:
            add([buys[0]], [trigger], 'all_condition_sell_anchor')
    for buy, sell in itertools.product(buys, sells):
        if buy == sell:
            continue
        for scope in scopes:
            add([buy], [sell], 'pair_and_environment', buy_scope=scope)
            if scope in ['sse_up', 'sse_not_down', 'etf_up', 'etf_not_down']:
                add([buy], [sell], 'pair_and_environment', buy_scope=scope, exit_when_blocked=True)
    # 限制复杂度：最多两条买/卖信号加另一端一条信号，不再追加环境。
    def family(key):
        return meta.loc[key, 'groups'].split(',')[0]
    for one, two in itertools.combinations(buys, 2):
        if family(one) == family(two):
            continue
        for sell, op in itertools.product(sells[:6], ['and', 'or']):
            if sell not in [one, two]:
                add([one, two], [sell], 'two_buy_one_sell', buy_op=op)
    for one, two in itertools.combinations(sells, 2):
        if family(one) == family(two):
            continue
        for buy, op in itertools.product(buys[:6], ['and', 'or']):
            if buy not in [one, two]:
                add([buy], [one, two], 'one_buy_two_sell', sell_op=op)
    # 在各环境独立筛选候选，避免只有整体有效的因子能进入组合搜索。
    events = pd.read_parquet(output / 'event_study_train_validation.parquet')
    conditional = []
    for scope in ['etf_up', 'etf_down', 'etf_sideways', 'sse_up', 'sse_down', 'sse_sideways']:
        base = events[(events.horizon == 20) & (events.scope == scope)]
        merged = base[base.period == 'train'].set_index('trigger_id').add_prefix('train_').join(
            base[base.period == 'validation'].set_index('trigger_id').add_prefix('val_'), how='inner')
        for side, sign in [('buy', 1), ('sell', -1)]:
            candidate = merged[(merged.train_events >= 30) & (merged.val_events >= 10)
                               & (merged.train_codes >= 8) & (merged.val_codes >= 5)].copy()
            candidate['score'] = np.minimum(sign * candidate.train_code_mean_excess,
                                             sign * candidate.val_code_mean_excess)
            candidate = candidate[candidate.score > 0].sort_values('score', ascending=False)
            selected, families = [], set()
            for key in candidate.index:
                if family(key) not in families:
                    selected.append(key)
                    families.add(family(key))
                if len(selected) == 3:
                    break
            for key in selected:
                conditional.append({'scope': scope, 'side': side, 'trigger_id': key,
                                    'train_excess': float(merged.loc[key, 'train_code_mean_excess']),
                                    'validation_excess': float(merged.loc[key, 'val_code_mean_excess'])})
                for other in (sells[:6] if side == 'buy' else buys[:6]):
                    if key == other:
                        continue
                    if side == 'buy':
                        add([key], [other], 'conditional_candidate', buy_scope=scope)
                    else:
                        add([other], [key], 'conditional_candidate', sell_scope=scope)
    pd.DataFrame(conditional).to_parquet(output / 'regime_signal_shortlist.parquet', index=False)
    passive_buy, passive_sell = passive_signals(market['close'].shape)
    benchmarks = {p: run_period(passive_buy, passive_sell, market, dates, masks[p]) for p in ['train', 'validation']}
    seen, accepted, rows = {}, [], []
    pretest = dates < '2025-01-01'
    for number, rule in enumerate(specs):
        buy, sell = rule_signals(rule, triggers, meta, scopes)
        key = hashlib.sha256(np.packbits(buy[pretest]).tobytes() + np.packbits(sell[pretest]).tobytes()).hexdigest()
        if key in seen:
            continue
        rule['id'] = f'S{len(accepted):04d}'
        seen[key] = rule['id']
        accepted.append(rule)
        for p in ['train', 'validation']:
            result = run_period(buy, sell, market, dates, masks[p])
            rows.append({'strategy_id': rule['id'], 'period': p} |
                        full_metrics(result, dates[masks[p]], benchmarks[p]))
        if len(accepted) % 500 == 0:
            log(f'组合搜索：已验证{len(accepted)}个不同规则，只使用训练/验证收益')
    frame = pd.DataFrame(rows)
    frame.to_parquet(output / 'strategy_train_validation.parquet', index=False)
    write_json(output / 'strategy_specs_pre_holdout.json', accepted)
    merged = frame[frame.period == 'train'].set_index('strategy_id').add_prefix('train_').join(
        frame[frame.period == 'validation'].set_index('strategy_id').add_prefix('val_'))
    merged['selection_score'] = np.minimum(merged.train_annualized_timing_alpha, merged.val_annualized_timing_alpha)
    merged['eligible'] = ((merged.train_total_return > 0) & (merged.val_total_return > 0)
                          & (merged.selection_score > 0) & (merged.train_closed_trades >= 39)
                          & (merged.val_closed_trades >= 20) & (merged.train_codes_traded >= 20)
                          & (merged.val_codes_traded >= 20) & (merged.train_average_exposure >= .1)
                          & (merged.val_average_exposure >= .1))
    merged = merged.sort_values('selection_score', ascending=False)
    merged.to_parquet(output / 'strategy_ranking_pre_holdout.parquet')
    lookup = {x['id']: x for x in accepted}
    finalists, buy_sets = [], set()
    for key, row in merged[merged.eligible].iterrows():
        rule = lookup[key]
        signature_buy = tuple(sorted(rule['buy']))
        if signature_buy in buy_sets:
            continue
        finalists.append(rule)
        buy_sets.add(signature_buy)
        if len(finalists) == 3:
            break
    if not finalists:
        # 没有合格规则也保留第一名做失败诊断，不能将其宣称为合格候选。
        finalists = [lookup[merged.index[0]]]
    manifest = {'frozen_at_local': time.strftime('%Y-%m-%d %H:%M:%S'),
                'holdout_first_date': '2025-01-01', 'holdout_returns_used_for_selection': False,
                'proposed_rules': len(specs), 'distinct_rules_tested': len(accepted),
                'eligible_rules': int(merged.eligible.sum()),
                'selection_rule': '训练/验证均净盈利、正暴露匹配择时诊断值，最少39/20次平仓、20个标的、10%暴露；按两期较小年化诊断值排序，最多3组不同买入集合',
                'primary_finalists': finalists,
                'fixed_controls': ['buy_hold', 'etf_up_else_cash', 'sse_up_else_cash'],
                'input_signatures': signature([output / x for x in ['triggers.npz', 'market_arrays.npz', 'regimes.npz']]),
                'inference': '只对冻结主候选的留出结果作检验；同一规则环境消融与成本压力仅作诊断，不重选冠军'}
    write_json(output / 'frozen_finalists.json', manifest)
    log(f'组合搜索完成：{len(accepted)}个不同规则，合格{int(merged.eligible.sum())}个，冻结{len(finalists)}个主候选')


def block_interval(values, seed=20261105, replicates=2000, block=20):
    """按交易日期整块抽样，保留跨ETF同期相关性；报告近似而非独立事件显著性。"""
    values = np.asarray(values)
    rng = np.random.default_rng(seed)
    n = len(values)
    starts = rng.integers(0, n, size=(replicates, int(np.ceil(n / block))))
    indices = ((starts[..., None] + np.arange(block)) % n).reshape(replicates, -1)[:, :n]
    means = values[indices].mean(axis=1)
    lower, upper = np.quantile(means * 252, [.025, .975])
    p = (1 + np.sum(means - values.mean() >= values.mean())) / (replicates + 1)
    return float(lower), float(upper), float(p)


def return_matrix(nav):
    previous = np.vstack([np.ones((1, nav.shape[1])), nav[:-1]])
    return (nav - previous) / previous


def replay_check(result, market, mask, commission=.0003, slippage=.0005):
    """用独立的逐日持仓差重建账户现金，检查费用、容量、标记和资金约束。"""
    shares, cash = result[2], result[3]
    delta = np.diff(np.vstack([np.zeros((1, shares.shape[1])), shares]), axis=0)
    prices = market['vwap'][mask]
    gross = np.where(delta != 0, delta * prices * (1 + np.sign(delta) * slippage), 0.)
    fees = np.abs(gross) * commission
    expected = 1000000 - np.cumsum(gross + fees, axis=0)
    assert np.allclose(expected, cash, atol=1e-6, rtol=1e-10)
    assert cash.min() >= -1e-7 and shares.min() >= 0
    assert np.all(np.mod(shares, 100) == 0)
    volume = market['volume'][mask]
    capacity = np.floor(volume * .01 / 100) * 100
    assert np.all((delta == 0) | (np.abs(delta) <= capacity + 1e-7))
    mark = pd.DataFrame(market['close'][mask]).ffill().fillna(0).to_numpy()
    np.testing.assert_allclose(result[0], (cash + shares * mark) / 1000000, atol=1e-10)
    np.testing.assert_allclose(result[4], fees.sum(axis=0), atol=1e-6)
    return delta, fees


def evaluate_holdout(output):
    dates, codes, market, triggers, meta, scopes = study_inputs(output)
    manifest = json.loads((output / 'frozen_finalists.json').read_text(encoding='utf-8'))
    assert not manifest['holdout_returns_used_for_selection']
    assert manifest['input_signatures'] == signature([output / x for x in ['triggers.npz', 'market_arrays.npz', 'regimes.npz']])
    finalists = manifest['primary_finalists']
    masks = period_masks(dates)
    masks['full'] = dates >= START
    passive_buy, passive_sell = passive_signals(market['close'].shape)
    benchmarks = {p: run_period(passive_buy, passive_sell, market, dates, mask) for p, mask in masks.items()}
    universe = pd.read_parquet(output / 'universe_39.parquet').set_index('htsc_code').loc[codes]
    rows, etf_rows, phase_rows, cost_rows, executions, curves = [], [], [], [], [], {}
    for p, benchmark in benchmarks.items():
        rows.append({'strategy_id': 'buy_hold', 'period': p, 'role': 'benchmark'} |
                    full_metrics(benchmark, dates[masks[p]], benchmark))
        curves['buy_hold_' + p] = benchmark[0]
    for scope in ['etf_up', 'sse_up']:
        for p, mask in masks.items():
            result = run_period(scopes[scope], ~scopes[scope], market, dates, mask)
            replay_check(result, market, mask)
            rows.append({'strategy_id': scope + '_else_cash', 'period': p, 'role': 'fixed_control'} |
                        full_metrics(result, dates[mask], benchmarks[p]))
            curves[scope + '_else_cash_' + p] = result[0]
    # 主候选名单已经锁定；这些环境消融规则全部报告，不按留出收益挑选。
    evaluations = []
    for rule in finalists:
        evaluations.append((rule, 'primary'))
        plain = rule | {'id': rule['id'] + '_no_env', 'buy_scope': 'all', 'sell_scope': 'all', 'exit_when_blocked': False}
        evaluations.append((plain, 'ablation'))
        for scope in ['sse_up', 'sse_down', 'sse_sideways', 'sse_not_down']:
            evaluations.append((plain | {'id': rule['id'] + '_' + scope, 'buy_scope': scope}, 'ablation'))
    for rule, role in evaluations:
        buy, sell = rule_signals(rule, triggers, meta, scopes)
        periods = ['train', 'validation', 'holdout', 'full'] if role == 'primary' else ['train', 'validation', 'holdout']
        for p in periods:
            mask = masks[p]
            result = run_period(buy, sell, market, dates, mask)
            metrics = full_metrics(result, dates[mask], benchmarks[p])
            delta, fees = replay_check(result, market, mask)
            if role == 'primary' and p == 'holdout':
                portfolio_ret = np.diff(np.r_[1., result[0].mean(axis=1)]) / np.r_[1., result[0].mean(axis=1)[:-1]]
                matched = (return_matrix(benchmarks[p][0]) * result[1].mean(axis=0)).mean(axis=1)
                lower, upper, boot_p = block_interval(portfolio_ret - matched)
                metrics.update(timing_alpha_ci_low=lower, timing_alpha_ci_high=upper,
                               bootstrap_p_one_sided=boot_p,
                               bootstrap_p_bonferroni=min(1., boot_p * len(finalists)))
                for i, j in np.argwhere(delta != 0):
                    executions.append({'strategy_id': rule['id'], 'date': str(dates[mask][i].date()),
                                       'htsc_code': codes[j], 'quantity': int(delta[i, j]),
                                       'raw_vwap': float(market['vwap'][mask][i, j]),
                                       'commission': float(fees[i, j]), 'end_cash': float(result[3][i, j]),
                                       'end_shares': int(result[2][i, j])})
            rows.append({'strategy_id': rule['id'], 'period': p, 'role': role} | metrics)
            if role != 'primary':
                continue
            curves[rule['id'] + '_' + p] = result[0]
            curves[rule['id'] + '_' + p + '_exposure'] = result[1]
            for j, code in enumerate(codes):
                sub = performance(result[0][:, j:j+1], result[1][:, j:j+1], dates[mask], benchmarks[p][0][:, j:j+1],
                                  result[7][j:j+1], result[8][j:j+1])
                etf_rows.append({'strategy_id': rule['id'], 'period': p, 'htsc_code': code,
                                 'name': universe.loc[code, 'name'], 'asset_bucket': universe.loc[code, 'asset_bucket']} | sub)
            r = return_matrix(result[0])
            br = return_matrix(benchmarks[p][0])
            # 当日收益按前一收盘时已知的状态分组，避免用当日收盘阶段解释当日收益。
            for scope in ['etf_up', 'etf_down', 'etf_sideways', 'sse_up', 'sse_down', 'sse_sideways']:
                selected = np.vstack([np.zeros((1, len(codes)), bool), scopes[scope][:-1]])[mask]
                n = int(selected.sum())
                phase_rows.append({'strategy_id': rule['id'], 'period': p, 'scope': scope,
                                   'etf_days': n, 'mean_daily_return': float(r[selected].mean()) if n else None,
                                   'benchmark_mean_daily_return': float(br[selected].mean()) if n else None,
                                   'annualized_mean_difference': float((r-br)[selected].mean()*252) if n else None,
                                   'average_exposure': float(result[1][selected].mean()) if n else None})
        if role == 'primary':
            for slip in [.0005, .001, .002]:
                result = run_period(buy, sell, market, dates, masks['holdout'], slippage=slip)
                benchmark = run_period(passive_buy, passive_sell, market, dates, masks['holdout'], slippage=slip)
                cost_rows.append({'strategy_id': rule['id'], 'slippage': slip,
                                  'commission': .0003} | full_metrics(result, dates[masks['holdout']], benchmark))
        log(f'留出与账户复核完成：{rule["id"]}（{role}）')
    pd.DataFrame(rows).to_parquet(output / 'strategy_evaluation.parquet', index=False)
    pd.DataFrame(etf_rows).to_parquet(output / 'etf_evaluation.parquet', index=False)
    pd.DataFrame(phase_rows).to_parquet(output / 'regime_strategy_evaluation.parquet', index=False)
    pd.DataFrame(cost_rows).to_parquet(output / 'cost_sensitivity.parquet', index=False)
    pd.DataFrame(executions).to_parquet(output / 'holdout_execution_ledger.parquet', index=False)
    np.savez_compressed(output / 'finalist_curves.npz', **curves)
    write_json(output / 'evaluated_rules.json', [{'rule': rule, 'role': role} for rule, role in evaluations])
    # 冻结的环境候选做留出事件诊断，阈值与方向保持不变。
    conditional = pd.read_parquet(output / 'regime_signal_shortlist.parquet')
    selected_keys = set(conditional.trigger_id)
    selected_keys |= {key for rule in finalists for key in rule['buy'] + rule['sell']}
    event_rows = []
    for key in sorted(selected_keys):
        raw = triggers[int(meta.loc[key, 'array_index'])]
        onset = raw & ~np.vstack([np.zeros((1, len(codes)), bool), raw[:-1]])
        for horizon in [5, 20, 60]:
            ret = pd.DataFrame(market['vwap']).shift(-(horizon+1)).to_numpy() / pd.DataFrame(market['vwap']).shift(-1).to_numpy() - 1
            mask = masks['holdout'].copy()
            mask[-horizon-1:] = False
            for scope in ['all', 'etf_up', 'etf_down', 'etf_sideways', 'sse_up', 'sse_down', 'sse_sideways']:
                eligible = mask[:, None] & scopes[scope] & np.isfinite(ret)
                fired = onset & eligible
                n = int(fired.sum())
                if not n:
                    continue
                den = eligible.sum(axis=0)
                base = np.divide(np.where(eligible, ret, 0).sum(axis=0), den, out=np.full(len(codes), np.nan), where=den>0)
                counts = fired.sum(axis=0)
                per_code = np.divide(np.where(fired, ret-base, 0).sum(axis=0), counts,
                                     out=np.full(len(codes), np.nan), where=counts>0)
                event_rows.append({'trigger_id': key, 'period': 'holdout', 'horizon': horizon, 'scope': scope,
                                   'events': n, 'codes': int((counts>0).sum()), 'mean_return': float(ret[fired].mean()),
                                   'code_mean_excess': float(np.nanmean(per_code))})
    pd.DataFrame(event_rows).to_parquet(output / 'event_study_frozen_holdout.parquet', index=False)
    write_json(output / 'verification.json', {'cash_share_replay': 'passed', 'lot_size': 'passed',
                'nonnegative_cash': 'passed', 'capacity': 'passed', 'fees': 'passed',
                'finalist_count': len(finalists), 'holdout_executions': len(executions),
                'market_adjustment': 'none', 'primary_pool_size': len(codes)})


def source_check(output):
    """主候选历史存量与当前源码重算对照，不替换信号、不重新选型。"""
    import sys
    if str(ROOT / 'ZXW因子') not in sys.path:
        sys.path.append(str(ROOT / 'ZXW因子'))
    dates, codes = load_axes(output)
    chosen = pd.DataFrame({'htsc_code': codes})
    con = connect()
    con.register('chosen', chosen)
    paths = [str(x) for x in source_files(DATA / 'ETF_basic_data_daily', '2010-01-01')]
    panel = con.execute('SELECT m.* FROM read_parquet(?) m JOIN chosen USING(htsc_code) ORDER BY time,htsc_code', [paths]).df()
    inputs = {letter: panel.pivot(index='time', columns='htsc_code', values=field).reindex(columns=codes)
              for letter, field in [('O', 'open'), ('H', 'high'), ('L', 'low'), ('C', 'close'), ('V', 'volume')]}
    manifest = json.loads((output / 'frozen_finalists.json').read_text(encoding='utf-8'))
    selected = {key.split('::')[0] for rule in manifest['primary_finalists'] for key in rule['buy'] + rule['sell']}
    audit = pd.read_parquet(output / 'factor_audit.parquet').set_index('factor')
    pure = importlib.import_module('纯技术面因子_bundle')
    def compute(values):
        computed = {}
        for indicator in ['MFI', 'APO', 'DEMA', 'MACD']:
            bundle = pure._compute_indicator(indicator, **values, H_adj=values['H'], L_adj=values['L'], C_adj=values['C'])
            computed.update({indicator + '_' + key: value for key, value in bundle.items() if indicator + '_' + key in selected})
        for module_name, function in [('洪抄底', 'build_bottom_fishing_factor_bundle'), ('卖出因子_量能', 'build_sell_factor_volume_bundle')]:
            fn = getattr(importlib.import_module(module_name), function)
            bundle = fn(**{k: v for k, v in values.items() if k in inspect.signature(fn).parameters})['factor_dfs']
            computed.update({key: value for key, value in bundle.items() if key in selected})
        return computed
    computed = compute(inputs)
    long_checks = []
    for end in ['2023-12-31', '2024-12-31']:
        prefix = compute({k: v.loc[:end] for k, v in inputs.items()})
        for factor, values in prefix.items():
            original = computed[factor].reindex(index=values.index, columns=values.columns)
            passed = np.allclose(original.to_numpy(float), values.to_numpy(float), rtol=1e-9, atol=1e-9, equal_nan=True)
            long_checks.append({'factor': factor, 'end': end, 'passed': bool(passed), 'rows': len(values), 'codes': len(codes)})
    assert all(x['passed'] for x in long_checks), '主候选全历史截断校验失败，不能发布有效性结论'
    pd.DataFrame(long_checks).to_parquet(output / 'finalist_long_history_causality.parquet', index=False)
    rows, differences = [], []
    for factor in sorted(selected):
        if factor not in computed:
            rows.append({'factor': factor, 'period': 'all', 'error': '当前重算函数未返回该列'})
            continue
        stored = np.load(output / 'factors' / (audit.loc[factor, 'file_id'] + '.npz'))['values']
        current = computed[factor].reindex(index=dates, columns=codes).to_numpy(float)
        for period, mask in period_masks(dates).items():
            a, b = stored[mask], current[mask]
            finite = np.isfinite(a) & np.isfinite(b)
            match = np.isclose(a, b, rtol=1e-7, atol=1e-9)
            rows.append({'factor': factor, 'period': period, 'error': '', 'compared': int(finite.sum()),
                         'match_share': float(match[finite].mean()),
                         'trigger_sign_match_share': float((np.sign(a[finite]) == np.sign(b[finite])).mean()),
                         'maximum_absolute_difference': float(np.abs(a-b)[finite].max())})
            for i, j in np.argwhere(finite & ~match):
                differences.append({'factor': factor, 'period': period, 'date': str(dates[mask][i].date()),
                                    'htsc_code': codes[j], 'stored': float(a[i,j]), 'recomputed': float(b[i,j])})
    pd.DataFrame(rows).to_parquet(output / 'source_snapshot_comparison.parquet', index=False)
    pd.DataFrame(differences).to_parquet(output / 'source_snapshot_differences.parquet', index=False)
    log('已完成主候选当前源码重算与历史快照对照，未改变冻结规则')


def make_report(output):
    import base64
    import html
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager, ticker
    available = {f.name for f in font_manager.fontManager.ttflist}
    font = next((name for name in ['Microsoft YaHei', 'SimHei', 'Noto Sans CJK SC'] if name in available), 'DejaVu Sans')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False, 'font.size': 10})
    dates, codes, market, triggers, meta, scopes = study_inputs(output)
    masks = period_masks(dates)
    audit_frame = pd.read_parquet(output / 'factor_audit.parquet')
    manifest = json.loads((output / 'frozen_finalists.json').read_text(encoding='utf-8'))
    summary = json.loads((output / 'screen_summary.json').read_text(encoding='utf-8'))
    excluded = json.loads((output / 'excluded_price_jumps.json').read_text(encoding='utf-8'))
    evaluation = pd.read_parquet(output / 'strategy_evaluation.parquet')
    per_etf = pd.read_parquet(output / 'etf_evaluation.parquet')
    universe = pd.read_parquet(output / 'universe_39.parquet')
    events = pd.concat([pd.read_parquet(output / 'event_study_train_validation.parquet'),
                        pd.read_parquet(output / 'event_study_frozen_holdout.parquet')], ignore_index=True)
    conditional = pd.read_parquet(output / 'regime_signal_shortlist.parquet')
    source = pd.read_parquet(output / 'source_snapshot_comparison.parquet')
    differences = pd.read_parquet(output / 'source_snapshot_differences.parquet')
    curves = np.load(output / 'finalist_curves.npz')
    names = {rule['id']: letter for rule, letter in zip(manifest['primary_finalists'], ['A', 'B', 'C'])}
    names.update(buy_hold='买入持有', etf_up_else_cash='ETF自身上涨才持有', sse_up_else_cash='上证上涨才持有')
    phase_names = {'all': '不限阶段', 'etf_up': 'ETF上涨', 'etf_down': 'ETF下跌', 'etf_sideways': 'ETF横盘/过渡',
                   'sse_up': '上证上涨', 'sse_down': '上证下跌', 'sse_sideways': '上证横盘/过渡',
                   'sse_not_down': '上证非下跌', 'etf_not_down': 'ETF非下跌'}
    period_names = {'train': '训练：2021-11-05～2023年末', 'validation': '验证：2024年',
                    'holdout': '留出：2025-01-02～2026-11-04', 'full': '全段（含样本内，不用于验收）'}
    def pct(x):
        return '—' if pd.isna(x) else f'{x:.2%}'
    def pp(x):
        return '—' if pd.isna(x) else f'{x*100:+.2f}pp'
    def condition(key):
        row = meta.loc[key]
        return f'{row.label}（{row.condition}）'
    def rule_text(rule):
        buy = (' 且 ' if rule['buy_op'] == 'and' else ' 或 ').join(condition(x) for x in rule['buy'])
        sell = (' 且 ' if rule['sell_op'] == 'and' else ' 或 ').join(condition(x) for x in rule['sell'])
        return f'买入：{buy}；入场环境：{phase_names[rule["buy_scope"]]}；卖出：{sell}。' + ('环境不满足也卖出。' if rule['exit_when_blocked'] else '环境变化本身不强制退出。')
    primary = evaluation[(evaluation.role == 'primary') & (evaluation.period == 'holdout')]
    main = evaluation[(evaluation.role.isin(['primary', 'benchmark', 'fixed_control'])) & (evaluation.period == 'holdout')].copy()
    main['策略'] = main.strategy_id.map(names)
    main_table = pd.DataFrame({'策略': main['策略'], '净累计收益': main.total_return.map(pct),
             '年化收益': main.cagr.map(pct), '最大回撤': main.max_drawdown.map(pct),
             '平均仓位': main.average_exposure.map(pct), '完整平仓次数': main.closed_trades,
             '跑赢持有的ETF占比': main.etf_outperform_share.map(pct)})
    main_table.loc[main_table['策略'] == '买入持有', '跑赢持有的ETF占比'] = '基准'
    conditional = conditional.merge(events[(events.period == 'holdout') & (events.horizon == 20)][
        ['scope', 'trigger_id', 'events', 'codes', 'code_mean_excess', 'mean_return']], on=['scope', 'trigger_id'], how='left')
    conditional['方向延续'] = np.where((np.where(conditional.side == 'buy', 1, -1)*conditional.code_mean_excess > 0)
                                            & (conditional.events >= 20) & (conditional.codes >= 10), '方向延续，仍需交易验证', '方向翻转或样本不足')
    phase_table = pd.DataFrame({'环境': conditional.scope.map(phase_names), '用途': conditional.side.map({'buy':'买入候选','sell':'卖出候选'}),
                               '信号': conditional.trigger_id.map(condition),
                               '训练20日相对收益': conditional.train_excess.map(pp),
                               '验证20日相对收益': conditional.validation_excess.map(pp),
                               '留出20日相对收益': conditional.code_mean_excess.map(pp),
                               '留出事件数': conditional.events.fillna(0).astype(int),
                               '覆盖ETF数': conditional.codes.fillna(0).astype(int), '观察': conditional['方向延续']})
    # 图表只包含冻结的主候选及预定基准，未按留出结果重新挑选曲线。
    figure, axes = plt.subplots(3, 1, figsize=(12, 10), sharex=True, gridspec_kw={'height_ratios':[2, 1, 1]})
    colors = {'buy_hold':'#27364B', **dict(zip(names, ['#27364B']*len(names)))}
    colors.update({key: c for key, c in zip([x['id'] for x in manifest['primary_finalists']], ['#1769AA', '#B14D22', '#148173'])})
    for key in ['buy_hold'] + [r['id'] for r in manifest['primary_finalists']]:
        curve = curves[key + '_holdout'].mean(axis=1)
        dd = curve / np.maximum.accumulate(np.r_[1., curve])[1:] - 1
        axes[0].plot(dates[masks['holdout']], curve, label=names[key], color=colors[key], linewidth=1.8)
        axes[1].plot(dates[masks['holdout']], dd, color=colors[key], linewidth=1.3)
        if key != 'buy_hold':
            axes[2].plot(dates[masks['holdout']], curves[key + '_holdout_exposure'].mean(axis=1), color=colors[key], linewidth=1.3)
    axes[0].set_title('冻结策略独立留出表现｜39只ETF等初始资金账户均值', loc='left', fontsize=14, pad=15)
    axes[0].set_ylabel('净值（起始1）')
    axes[0].legend(ncols=4, loc='upper left')
    axes[1].set_ylabel('回撤')
    axes[2].set_ylabel('平均仓位')
    for ax in axes:
        ax.grid(alpha=.18)
        ax.spines[['top','right']].set_visible(False)
    axes[1].yaxis.set_major_formatter(ticker.PercentFormatter(1))
    axes[2].yaxis.set_major_formatter(ticker.PercentFormatter(1))
    figure.text(.08, .015, 'T日收盘信号→T+1日VWAP；单边佣金3bp＋滑点5bp；日参与率≤1%；价格不复权、不计分红现金。', fontsize=9, color='#526174')
    figure.tight_layout(rect=(0,.035,1,1))
    figure.savefig(output / 'holdout_curves.png', dpi=160, facecolor='white')
    plt.close(figure)
    table_history = evaluation[evaluation.role.isin(['primary','benchmark']) & evaluation.period.isin(['train','validation','holdout'])].copy()
    table_history = pd.DataFrame({'策略':table_history.strategy_id.map(names), '区间':table_history.period.map(period_names),
                                 '净累计收益':table_history.total_return.map(pct), '最大回撤':table_history.max_drawdown.map(pct),
                                 '平均仓位':table_history.average_exposure.map(pct)})
    ablation = evaluation[(evaluation.role == 'ablation') & (evaluation.period == 'holdout')].copy()
    ablation['候选'] = ablation.strategy_id.str.split('_').str[0].map(names)
    ablation['环境'] = ablation.strategy_id.str.split('_',n=1).str[1].map(phase_names | {'no_env':'取消环境过滤'})
    table_ablation = pd.DataFrame({'候选':ablation['候选'], '入场环境':ablation['环境'],
                                  '净累计收益':ablation.total_return.map(pct), '最大回撤':ablation.max_drawdown.map(pct),
                                  '平均仓位':ablation.average_exposure.map(pct), '完整平仓次数':ablation.closed_trades})
    costs = pd.read_parquet(output / 'cost_sensitivity.parquet')
    table_costs = pd.DataFrame({'候选':costs.strategy_id.map(names), '单边佣金':costs.commission.map(pct),
                               '单边滑点':costs.slippage.map(pct), '净累计收益':costs.total_return.map(pct), '最大回撤':costs.max_drawdown.map(pct)})
    groups = per_etf[per_etf.period == 'holdout'].groupby(['strategy_id','asset_bucket'])[['total_return','excess_total_return']].mean().reset_index()
    table_groups = pd.DataFrame({'候选':groups.strategy_id.map(names), '分类':groups.asset_bucket.map({'stock':'股票型（31只）','cross_border':'跨境型（8只）'}),
                                '平均累计收益':groups.total_return.map(pct), '相对持有差额':groups.excess_total_return.map(pp)})
    table_excluded = pd.DataFrame([{'代码':x['code'], '名称':x['name'], '异常日期':'、'.join(x['dates']),
                                   '相邻有效观测涨跌幅':'、'.join(pct(v) for v in x['raw_returns'])} for x in excluded])
    audit_summary = audit_frame.groupby(['status','reason']).size().rename('数量').reset_index().rename(columns={'status':'状态','reason':'说明'})
    source_table = pd.DataFrame({'因子':source.factor.map(lambda x: audit_frame.set_index('factor').loc[x,'label']),
                                '区间':source.period.map(period_names), '比较单元格':source.compared,
                                '触发符号一致率':source.trigger_sign_match_share.map(lambda x:f'{x:.4%}')})
    # 标记完整性与成交可行性边界，不能把日VWAP解释为逐笔可成交证明。
    quality = {'dates':len(dates[masks['train']|masks['validation']|masks['holdout']]), 'etfs':len(codes),
               'missing_market_cells':{k:int((~np.isfinite(v[dates>=START])).sum()) for k,v in market.items()},
               'source_comparison_mismatches':len(differences),
               'source_holdout_mismatches':int((differences.period=='holdout').sum()),
               'no_adjustment':True,'snapshot_not_point_in_time_vintage':True}
    assert all(v == 0 for v in quality['missing_market_cells'].values())
    write_json(output / 'final_data_quality.json', quality)
    write_json(output / 'result_summary.json', {'primary_holdout_profitable':int((primary.total_return>0).sum()),
                'primary_count':len(primary),'active_etfs':len(codes),'tested_factors':summary['ready_factors'],
                'distinct_conditions':summary['distinct_conditions'],'distinct_strategies':manifest['distinct_rules_tested'],
                'holdout':json.loads(primary.to_json(orient='records')),
                'conditional_direction_retained':int(conditional['方向延续'].str.startswith('方向延续').sum()),
                'conditional_candidates':len(conditional)})
    limitations = [
        '股票池按2026-11-04的存续情况、近20日流动性和名称筛选，再回看历史；并用全研究期异常价格排除10只。存在幸存者、流动性及事后数据质量选池偏差。',
        '原始价格不复权，也未补分红现金；这是价格收益研究，不是含分红的基金总回报。30%跳变阈值不能保证排除了所有份额折算、分红或数据错误。',
        '全日成交额/成交量VWAP只是执行基准。1%当日成交量约束模拟分日成交，不证明盘口、涨跌停排队或实际100万元订单必然能以该价格成交。',
        'MA60及20日斜率是预先固定的机械行情定义。横盘标签也包含趋势转换期；上证不能完整代表跨境市场。2025年按本定义没有上证下跌期，2026年的下跌样本集中在后段。',
        '39只ETF相关性高，事件区间重叠；事件数不等于独立样本数。5/20/60日事件收益仅筛方向，实盘策略仍按卖出信号退出。',
        '4,806组组合是受限搜索，没有穷举所有因子、阈值或组合。2024年参与选型，只有2025年以后是本轮时间留出；看完留出不能再挑冠军并宣称样本外。',
        '当前源码截断校验不能证明历史信号库在当时已按同一版本发布。主候选重算与历史快照仍有少量差异；本轮不替换历史信号、不修改生产计算。',
        '每只独立100万元，无借贷/做空/利息；账户净值取等初始资金均值，不是39只轮动共用一个100万元账户。阶段回测均从现金重置，期末按收盘价估值，不虚构强平或未触发的卖单。',
        '排序用的暴露缩放诊断值：实际组合日收益减去各ETF被动日收益乘该期平均仓位后的等权均值。该统计使用该期平均仓位，不是可直接执行或与静态持有完全相同的基准。置信区间也只作研究诊断。',
    ]
    sections = []
    def section(title, paragraphs=(), table=None, extra=''):
        text = ''.join('<p>'+html.escape(p)+'</p>' for p in paragraphs)
        if table is not None:
            text += '<div class="table-wrap">'+table.to_html(index=False, border=0, escape=True)+'</div>'
        sections.append('<section><h2>'+html.escape(title)+'</h2>'+text+extra+'</section>')
    section('本轮结论', [
        f'网页目录1,161项已全部审计；剔除已知事后标签和不适用ETF的项后，668个因子生成800个条件，其中743个条件互不重复。测试4,806组不同策略，训练/验证有131组合格，预先锁定A/B/C三组。',
        '三组主候选在独立留出期均未净盈利，不能据此进入实盘。降低回撤主要伴随仓位下降，不能把低仓位直接视为择时有效。上证过滤对不同策略效果不同，不能一概要求上证上涨才买。',
        '部分因子在特定环境有事件研究线索，但尚未形成通过留出验证的买卖策略。例如ETF下跌时的DEMA超卖、OBV突破，以及横盘/过渡时的DEMA通道突破。完整候选表同时展示有效和失效方向。'], main_table)
    rules_html = ''.join('<p><b>'+names[r['id']]+' · '+r['id']+'</b> '+html.escape(rule_text(r))+'</p>' for r in manifest['primary_finalists'])
    section('锁定规则与净值', [
        'A/B/C顺序由训练与验证结果确定，留出结果出来后未重选。部分卖出规则与原名称方向相反（如“MACD背离修复多头”），这是训练验证筛出的经验方向，不代表原买入解释被证实。',
        'A留出只有16只ETF发生买入、B为23只、C为6只；A与C截至期末均没有完成一次完整退出，账面收益包含这些未平仓头寸。因此低回撤和接近零收益不能视为成功避险。'], extra=rules_html+'<img alt="冻结策略留出净值、回撤和仓位" src="data:image/png;base64,'+base64.b64encode((output/'holdout_curves.png').read_bytes()).decode()+'">')
    section('训练、验证与留出', ['三段分别从100万元现金开始；该表不是跨区间连续复利拼接。选型只使用前两段。'], table_history)
    section('上涨、下跌、横盘：预选因子逐项验收', [
        '阶段定义：收盘价在MA60上方且MA60较20日前上升超过1%为上涨；在MA60下方且下降超过1%为下跌；其余为横盘/过渡。只使用信号时点已有数据。',
        '下表36个候选均在查看留出前，按各环境的训练和验证事件表现选出。20日相对收益先在每只ETF内减去同区间、同环境的平均20日收益，再对有事件的ETF等权平均；单位pp为百分点。买入希望正，卖出希望负。',
        '仅标记事件≥20且覆盖ETF≥10、方向一致的线索；此标记不是统计显著性或可交易策略认证。小样本（例如放量2倍的4次事件）不当作有效结论。'], phase_table)
    section('上证指数是否有帮助', [
        '固定对照“上证上涨才持有”留出累计+1.68%，低于买入持有+11.74%；“ETF自身上涨才持有”为+4.63%。这套趋势定义未提高绝对收益。',
        '同一MFI买入/APO卖出规则：无环境过滤+1.22%，上证下跌才进场−3.34%，上证横盘/过渡才进场+7.31%。横盘结果只是预定消融对照，不将其事后替换为新的样本外冠军。上证适合做待验证的环境条件，不能当作统一开关。'], table_ablation)
    section('成本与标的覆盖', ['主成本为单边佣金万3、滑点万5；另将滑点提高至万10、万20。主候选仍未盈利。子组收益按各自ETF账户等初始资金平均。'], table_costs,
            '<div class="table-wrap">'+table_groups.to_html(index=False,border=0)+'</div>')
    section('数据、因果性与异常剔除', [
        '近20个交易日每一天成交额≥1亿元，使单只100万元占当日成交额≤1%。历史首日早于2021-11-04，先满足历史长度再按名称粗去重；最终31只股票型＋8只跨境型。',
        '49只中排除10只：以相邻有效原始观测识别超过30%的涨跌幅。修复了日历对齐后因停牌缺行漏掉512100.SH、513500.SH的问题；不前填成交报价。',
        '39只主样本研究期行情无缺失；668个待测因子矩阵最小有效覆盖96.38%。已完成1,526项截断前后比较，未发现未来数据改变过去输出；主候选另做全历史、39只ETF的12项截断检查，全部通过。',
        f'逐日持仓差独立重建现金、佣金和净值，整手、无负现金、参与率上限均通过。当前源码对照历史快照共有{len(differences)}个单元格不一致，其中留出仅{quality["source_holdout_mismatches"]}个；差异原样保留并单独列档，不把源码重算当作历史版本证明。'], table_excluded,
            '<details><summary>展开因子排除统计</summary>'+audit_summary.to_html(index=False,border=0)+'</details><details><summary>展开主候选源码重算对照</summary>'+source_table.to_html(index=False,border=0)+'</details>')
    section('全部信号查询', ['可按名称/代码、阶段和区间查询全部事件诊断。训练验证覆盖全部不同条件；留出仅展示预先冻结候选。展示20日窗口，5日和60日完整结果保存在Parquet。'], extra='''
<div class="filters"><input id="q" placeholder="搜索因子名称或代码" aria-label="搜索因子"><select id="phase" aria-label="行情阶段"></select><select id="period" aria-label="时间区间"></select></div>
<p id="count" class="muted"></p><div class="table-wrap"><table><thead><tr><th>信号</th><th>条件</th><th>环境</th><th>区间</th><th>事件数</th><th>ETF数</th><th>事件平均收益</th><th>ETF等权相对收益</th></tr></thead><tbody id="eventRows"></tbody></table></div>
<details><summary>查询1,161个目录项的审计状态</summary><input id="auditQ" placeholder="搜索名称、代码或排除原因" aria-label="搜索审计"><p id="auditCount"></p><div class="table-wrap"><table><thead><tr><th>代码</th><th>名称</th><th>状态</th><th>说明</th></tr></thead><tbody id="auditRows"></tbody></table></div></details>''')
    section('研究边界与下一步', limitations + [
        '更可靠的下一步：将有限的环境因子线索预先登记为新假设，使用未来新增数据或新的滚动时间留出检验，并用分钟数据核验真实执行。不能反复调整本轮2025—2026留出期后仍称其为未见数据。'])
    section('产物与复现', [
        '当前报告：report.html / report.md；图：holdout_curves.png；冻结规则：frozen_finalists.json。',
        '全部策略：strategy_specs_pre_holdout.json、strategy_train_validation.parquet、strategy_evaluation.parquet；单ETF：etf_evaluation.parquet；留出成交账本：holdout_execution_ledger.parquet。',
        '全部因子审计：factor_audit.parquet；全部事件：event_study_train_validation.parquet；冻结事件留出：event_study_frozen_holdout.parquet；完整原始快照、阈值条件与源文件签名均保留。',
        '仅新增独立研究脚本、测试、说明和输出；未修改生产信号、网页策略注册、行情或用户自选股。'])
    ev = events[events.horizon == 20].merge(meta.reset_index()[['trigger_id','label','condition']],on='trigger_id',how='left')
    event_json = ev[['trigger_id','label','condition','scope','period','events','codes','mean_return','code_mean_excess']].to_json(orient='records',force_ascii=False).replace('</','<\\/')
    audit_json = audit_frame[['factor','label','status','reason']].to_json(orient='records',force_ascii=False).replace('</','<\\/')
    style = '''body{font:15px/1.7 "Microsoft YaHei",sans-serif;color:#203149;background:#f3f6fa;margin:0}main{max-width:1200px;margin:auto;padding:32px 24px}header{background:#172a43;color:white;padding:32px;border-radius:16px}h1{font-size:30px;margin:0 0 8px}h2{font-size:21px;margin:0 0 16px;color:#173455}h3{font-size:17px}section{background:white;margin:22px 0;padding:26px;border-radius:12px;border:1px solid #e2e8f0}p{margin:10px 0 16px}img{max-width:100%;height:auto}table{border-collapse:collapse;width:100%;font-size:13px}th{background:#edf3fa;text-align:left;white-space:nowrap;color:#183b61}td,th{padding:10px 12px;border-bottom:1px solid #dfe7f0}tr:nth-child(even){background:#fafcfe}.table-wrap{overflow:auto;margin:14px 0}td{min-width:65px}summary{cursor:pointer;color:#175b90;font-weight:bold;padding:12px 0}input,select{border:1px solid #bbcadb;border-radius:6px;padding:10px;font:inherit;max-width:100%}.filters{display:flex;gap:12px;flex-wrap:wrap}.muted{color:#60758a}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:24px}.card{background:#ffffff12;border:1px solid #ffffff30;border-radius:8px;padding:14px}.number{font-size:26px;font-weight:bold;display:block}.bad{color:#ae371d}.good{color:#136c58}footer{color:#5d6f82;padding:20px 0}@media(max-width:700px){main{padding:14px}section,header{padding:18px}.cards{grid-template-columns:repeat(2,1fr)}h1{font-size:24px}}'''
    js = '''const E=JSON.parse(document.querySelector('#data-events').textContent),A=JSON.parse(document.querySelector('#data-audit').textContent);
const phaseNames=__PHASE__,periodNames=__PERIOD__;
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const format=(v,unit)=>v==null?'—':(v*100).toFixed(2)+unit;
const phase=document.querySelector('#phase'),period=document.querySelector('#period');
for(const [v,t] of Object.entries(phaseNames)){if(!v.endsWith('not_down'))phase.add(new Option(t,v));}
for(const [v,t] of Object.entries(periodNames)){if(v!=='full')period.add(new Option(t,v));}period.value='holdout';
function render(){let q=document.querySelector('#q').value.trim().toLowerCase();let rows=E.filter(r=>r.scope===phase.value&&r.period===period.value&&(!q||(r.label+' '+r.trigger_id).toLowerCase().includes(q)));
document.querySelector('#count').textContent=`符合条件 ${rows.length} 行；最多展示前 200 行。留出候选已在评估前锁定。`;
document.querySelector('#eventRows').innerHTML=rows.slice(0,200).map(r=>`<tr><td>${esc(r.label)}<br><small>${esc(r.trigger_id)}</small></td><td>${esc(r.condition)}</td><td>${esc(phaseNames[r.scope])}</td><td>${esc(periodNames[r.period])}</td><td>${r.events}</td><td>${r.codes}</td><td>${format(r.mean_return,'%')}</td><td>${format(r.code_mean_excess,'pp')}</td></tr>`).join('');}
function audit(){let q=document.querySelector('#auditQ').value.toLowerCase();let rows=A.filter(r=>(r.factor+' '+r.label+' '+r.reason).toLowerCase().includes(q));document.querySelector('#auditCount').textContent=`共 ${rows.length} 项，展示前 200 项`;
document.querySelector('#auditRows').innerHTML=rows.slice(0,200).map(r=>`<tr><td>${esc(r.factor)}</td><td>${esc(r.label)}</td><td>${r.status==='ready'?'参与检验':'排除'}</td><td>${esc(r.reason)}</td></tr>`).join('');}
document.querySelector('#q').addEventListener('input',render);phase.addEventListener('change',render);period.addEventListener('change',render);document.querySelector('#auditQ').addEventListener('input',audit);render();audit();'''
    js = js.replace('__PHASE__',json.dumps(phase_names,ensure_ascii=False)).replace('__PERIOD__',json.dumps(period_names,ensure_ascii=False))
    html_report = '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ETF信号择时研究｜2026-11-05</title><style>'+style+'</style></head><body><main><header><h1>ETF信号择时研究</h1><div>数据截至2026-11-04 · 单只100万元 · 次日全天VWAP · 原始价格</div><div class="cards"><div class="card"><span class="number">39</span>主样本ETF</div><div class="card"><span class="number">668</span>参与检验的因子</div><div class="card"><span class="number">4,806</span>不同买卖策略</div><div class="card"><span class="number">0 / 3</span>冻结主候选留出净盈利</div></div></header>'+''.join(sections)+'<footer>本地离线研究 · UTF-8 · 2026-11-05；本报告未修改生产数据。</footer></main><script type="application/json" id="data-events">'+event_json+'</script><script type="application/json" id="data-audit">'+audit_json+'</script><script>'+js+'</script></body></html>'
    html_report = html_report.replace('<head>', '<head><link rel="icon" href="data:,">', 1)
    (output/'report.html').write_text(html_report,encoding='utf-8')
    def md_table(frame):
        def clean(value):
            return str(value).replace('|','/').replace('\n',' ')
        return '\n'.join(['| '+' | '.join(map(clean,frame.columns))+' |', '| '+' | '.join(['---']*len(frame.columns))+' |']+
                          ['| '+' | '.join(map(clean,row))+' |' for row in frame.itertuples(index=False,name=None)])
    markdown = ['# ETF信号择时研究（2026-11-05）', '',
        '数据截至2026-11-04。39只ETF，668个因子，743个不同条件，4,806组策略；锁定的3组候选在2025-01-02至2026-11-04留出期均未净盈利。本轮没有通过独立留出验收的主候选。',
        '', '## 留出结果', '', md_table(main_table), '', '## 冻结规则', '']
    markdown += [f'- {names[r["id"]]}（{r["id"]}）：{rule_text(r)}' for r in manifest['primary_finalists']]
    markdown += ['', '![留出净值、回撤和仓位](holdout_curves.png)', '', '## 训练与验证', '', md_table(table_history),
                 '', '## 分环境因子观察', '',
                 '20日事件相对收益不等于交易策略收益。以下候选在留出揭晓前冻结；pp为百分点；事件重叠且ETF间相关，不能将事件数当独立样本数。', '', md_table(phase_table),
                 '', '## 上证过滤对照', '', '全部列出预定消融，不能把留出最优一行事后改为冠军。', '', md_table(table_ablation),
                 '', '## 成本压力', '', md_table(table_costs), '', '## 股票/跨境分组', '', md_table(table_groups),
                 '', '## 异常剔除', '', md_table(table_excluded), '', '## 因子审计', '', md_table(audit_summary),
                 '', '## 验证与已修复问题', '',
                 '- 修复停牌/缺行使日历相邻收益漏检异常价格的问题：用同ETF相邻有效原始观测识别；512100.SH与513500.SH因此正确剔除。',
                 '- 修复研究脚本DuckDB保留字别名和参数化建视图兼容问题；未改生产业务逻辑。',
                 '- 修复终端UTF-8启动方式与本机旧编码.pth冲突，改为Python启动后设置标准输出UTF-8。',
                 '- 行情矩阵无研究期缺失；4个初始执行/因果测试通过；1,526项短窗截断和12项主候选全历史截断通过；现金、整手、容量、费用与净值独立回放通过。最终测试结果见validation_tests.txt。',
                 f'- 当前源码与快照共{len(differences)}个单元格不一致，其中留出{quality["source_holdout_mismatches"]}个；未覆盖历史信号或重选候选。',
                 '', md_table(source_table), '', '## 研究边界', '']
    markdown += ['- '+x for x in limitations]
    markdown += ['', '## 后续更可靠的检验', '',
                 '保留有限的分环境假设，用新的时间留出/滚动验证和分钟级成交数据再检验；不继续反复拟合本轮已揭晓的留出期。',
                 '', '交互查询见同目录report.html；全部信号、策略、每只ETF和成交记录见同目录Parquet/JSON。脚本：backtrader/research/etf_signal_timing_research.py；说明：backtrader/research/README_etf_signal_timing.md。']
    (output/'report.md').write_text('\n'.join(markdown)+'\n',encoding='utf-8')
    assert '\ufffd' not in html_report
    log(f'中文报告完成：{output / "report.html"}；全部事件和审计记录可搜索')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-dir', type=Path, default=OUTPUT)
    parser.add_argument('--stage', choices=['prepare', 'audit', 'quality', 'causality', 'events', 'search', 'evaluate', 'source-check', 'report'], default='prepare')
    args = parser.parse_args()
    if args.stage in ['prepare', 'audit', 'quality', 'causality', 'events', 'search'] and (args.output_dir / 'strategy_evaluation.parquet').exists():
        raise RuntimeError('该目录已解封留出结果，不能改写选型。重新研究请指定新的--output-dir并预先重新划分时间。')
    {'prepare': prepare, 'audit': audit, 'quality': quality_filter,
     'causality': causality, 'events': event_study, 'search': strategy_search,
     'evaluate': evaluate_holdout, 'source-check': source_check, 'report':make_report}[args.stage](args.output_dir)


if __name__ == '__main__':
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    main()
