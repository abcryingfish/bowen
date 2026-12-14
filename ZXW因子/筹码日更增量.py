"""V6盘后筹码专用增量入口；候选独立写入，整批验收后提交。"""
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import shutil
import time
import uuid
import sqlite3

import numpy as np
import pandas as pd

import 筹码结构因子 as chip


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _same_seed(cached, state):
    """历史诊断/离线测试使用；正常盘后续算不调用此双种子比较。"""
    a, b = np.asarray(cached['chip']), np.asarray(state.chip)
    n = min(len(a), len(b))
    x, y = np.asarray(cached['abs_conc_tail']), np.asarray(state.recent_abs_concentration)
    m = min(len(x), len(y))
    return (pd.Timestamp(cached['last_dt']) == pd.Timestamp(state.state_date)
            and np.allclose(a[:n], b[:n], rtol=1e-12, atol=1e-12, equal_nan=True)
            and np.all(a[n:] == 0) and np.all(b[n:] == 0)
            and (not m or np.allclose(x[-m:], y[-m:], rtol=1e-12, atol=1e-12, equal_nan=True))
            and all(np.isclose(cached[key], getattr(state, attribute), rtol=1e-12,
                               atol=1e-12, equal_nan=True)
                    for key, attribute in [('base_low', 'chip_base_low'), ('cum_high', 'cum_high'), ('cum_low', 'cum_low')])
            and cached.get('origin_date', '') == state.chip_origin_date
            and cached.get('invalid_since', '') == state.chip_invalid_since)


def prepare_canonical_chip_bundle(trading_day, daily, preopen, realtime_core, *,
                                  state_path, pending_receipt=None, resume_scope=None):
    # SQLite锁随进程退出自动释放，不留下需要手工解锁的PID文件。
    directory = Path(state_path).parent / '_resume' / 'chip_single_pass'
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(directory / 'writer.sqlite', timeout=30)
    try:
        conn.execute('BEGIN IMMEDIATE')
        return _prepare_canonical_chip_bundle(trading_day, daily, preopen, realtime_core,
            state_path=state_path, pending_receipt=pending_receipt, resume_scope=resume_scope)
    finally:
        conn.rollback()
        conn.close()


def _prepare_canonical_chip_bundle(trading_day, daily, preopen, realtime_core, *,
                                  state_path, pending_receipt=None, resume_scope=None):
    """从日更筹码缓存续算一次，供盘后组件复用；不比较另一套计算结果。

    daily 是已经过正式入口筛选、绑定冻结输入的当日行情。只写独立候选，
    整批成功后仍由 commit_canonical_chip_state 提交。旧日只读取已存结果。
    """
    started = time.perf_counter()
    day = pd.Timestamp(trading_day).normalize()
    source = Path(state_path)
    if not source.is_file():
        raise ValueError(f'缺少日更筹码缓存，停止该项；不自动全历史重建: {source}')
    source_sha = _sha(source)
    from 因子热缓存管理 import _atomic_json, resume_input_digest
    resume_dir = source.parent / '_resume' / 'chip_single_pass'
    resume_file = resume_dir / 'current.json'
    scope = resume_input_digest(resume_scope if resume_scope is not None else sorted(preopen))
    implementation = resume_input_digest([_sha(Path(__file__)), _sha(Path(chip.__file__)),
                                          chip.CHIP_STATE_ALGORITHM_VERSION])
    stored = json.loads(resume_file.read_text(encoding='utf-8')) if resume_file.is_file() else None
    if pending_receipt is None and stored is not None:
        if (stored.get('scope') == scope and stored.get('implementation') == implementation
                and stored.get('source_sha256') == source_sha):
            pending_receipt = stored
            print('[断点恢复] 筹码读取已验证候选，继续缺少的日期/股票', flush=True)
        elif stored.get('candidate_sha256') == source_sha:
            # 上轮已原子提交latest、但还没删恢复记录便退出。
            resume_file.unlink()
            stored = None
    working_source = source
    if pending_receipt is not None:
        if (pending_receipt.get('scope', scope) != scope
                or pending_receipt.get('implementation', implementation) != implementation):
            raise ValueError('筹码暂存范围或实现版本不一致，拒绝续算')
        if (Path(pending_receipt['source']).resolve() != source.resolve()
                or pending_receipt['source_sha256'] != source_sha):
            raise ValueError('筹码latest在暂存期间变化，拒绝续算')
        working_source = Path(pending_receipt['candidate'])
        if _sha(working_source) != pending_receipt['candidate_sha256']:
            raise ValueError('筹码暂存种子已变化，拒绝续算')
    working_sha = _sha(working_source) if working_source != source else source_sha
    keys = pd.read_parquet(working_source, columns=['htsc_code'])
    if keys.htsc_code.isna().any() or keys.htsc_code.duplicated().any():
        raise ValueError('筹码缓存股票主键为空或重复')
    states = chip._load_chip_state_cache(str(working_source))
    daily = daily.set_index('htsc_code').sort_index()
    codes = daily.index.tolist()
    if not codes or not daily.index.is_unique or set(codes) - set(preopen):
        raise ValueError('筹码增量行情为空、重复或缺少冻结输入')
    missing = sorted(set(codes) - set(states))
    if missing:
        raise ValueError(f'缺少可读筹码种子，不自动初始化: {missing[:10]}')
    factor_keys = set(chip.get_factor_lookback_config()['factor_lookback_days'])
    new_codes, cached_codes = [], []
    for code in codes:
        state = states[code]
        if not chip._state_params_match(state, chip.CHOUMA_MIN_D, chip.CHOUMA_AC):
            raise ValueError(f'{code} 筹码缓存版本或参数不兼容')
        n_bins = state['n_bins']
        if (n_bins < 0 or n_bins > len(state['chip'])
                or not np.isfinite(state['chip']).all()
                or (n_bins == 0 and not state.get('invalid_since'))):
            raise ValueError(f'{code} 筹码缓存结构不完整')
        last_day = pd.Timestamp(state['last_dt'])
        if pd.isna(last_day):
            raise ValueError(f'{code} 筹码缓存日期无效')
        if last_day < day:
            if last_day != pd.Timestamp(preopen[code].state_date):
                raise ValueError(f'{code} 筹码缓存未衔接上一真实K线，须先续算遗漏日期')
            new_codes.append(code)
        else:
            tail = state.get('result_tail')
            required = factor_keys | {'__input_' + name for name in ('high','low','close','volume','turnover')}
            if not isinstance(tail, pd.DataFrame) or day not in tail.index or not required.issubset(tail.columns):
                raise ValueError(f'{code} 已处理日期缺少完整结果缓存，不自动重算历史')
            cached_codes.append(code)
    now = datetime.combine(day.date(), datetime.min.time()).replace(hour=15)
    multiplier = pd.Series({code:realtime_core._quote_adjustment_factor(preopen[code], str(day.date())) for code in codes})
    frames = {name:pd.DataFrame([(daily[column]*multiplier).to_numpy()], index=[day], columns=codes)
              for name,column in [('H','high'),('L','low'),('C','last_price')]}
    frames['V'] = pd.DataFrame([daily.pvolume.to_numpy()], index=[day], columns=codes)
    frames['T'] = pd.DataFrame([[realtime_core.estimate_full_day_turnover(daily.at[code,'pvolume'],
        preopen[code].float_shares, now)*100 for code in codes]], index=[day], columns=codes)
    factors = {name: pd.DataFrame(np.nan, index=[day], columns=codes) for name in sorted(factor_keys)}
    for code in cached_codes:
        tail = states[code]['result_tail']
        # 只检查缓存结果对应的原输入，没有第二份因子计算或结果逐值对照。
        for name, key in [('H','high'),('L','low'),('C','close'),('V','volume'),('T','turnover')]:
            if not np.array_equal([tail.at[day,'__input_'+key]], [frames[name].at[day,code]], equal_nan=True):
                raise ValueError(f'{code} 筹码结果缓存对应输入已改变，不能覆盖已有日期')
        for name in factor_keys:
            factors[name].at[day, code] = tail.at[day, name]
    receipt = pending_receipt
    candidate = None
    try:
        if new_codes:
            # 只在两个槽之间切换；先写空闲槽，再原子更新指针，失败仍可读旧槽。
            resume_dir.mkdir(parents=True, exist_ok=True)
            occupied = Path((stored or pending_receipt or {}).get('candidate', ''))
            candidate = resume_dir / ('candidate_1.parquet' if occupied.name == 'candidate_0.parquet'
                                      else 'candidate_0.parquet')
            if candidate.resolve() == working_source.resolve():
                raise ValueError('筹码候选不能覆盖正在读取的种子')
            shutil.copy2(working_source, candidate)
            old_path = chip.CHIP_STATE_CACHE_PATH
            settings = {'ZXW_CHIP_STATE_CACHE':'1', 'ZXW_CHIP_BUNDLE_CACHE':'0',
                        'ZXW_CHIP_STATE_MAX_BINS':str(max(1200000, max(s['n_bins'] for s in states.values())))}
            previous = {key:os.environ.get(key) for key in settings}
            try:
                chip.CHIP_STATE_CACHE_PATH = str(candidate)
                os.environ.update(settings)
                output = chip.build_chip_structure_factor_bundle(
                    **{name: frame.loc[:,new_codes] for name,frame in frames.items()}, parallel=False)
            finally:
                chip.CHIP_STATE_CACHE_PATH = old_path
                for key,value in previous.items():
                    if value is None: os.environ.pop(key, None)
                    else: os.environ[key] = value
            if set(output['factor_dfs']) != factor_keys:
                raise ValueError('筹码计算字段集合不完整')
            for name, frame in output['factor_dfs'].items():
                if not frame.index.equals(pd.DatetimeIndex([day])) or list(frame.columns) != new_codes:
                    raise ValueError(f'筹码结果日期或股票集合不正确: {name}')
                factors[name].loc[day,new_codes] = frame.loc[day,new_codes]
            verified = chip._load_chip_state_cache(str(candidate))
            if any(code not in verified or pd.Timestamp(verified[code]['last_dt']) != day for code in new_codes):
                raise ValueError('筹码候选状态未成功保存，拒绝暂存')
            for code in new_codes:
                tail = verified[code].get('result_tail')
                required = factor_keys | {'__input_' + name for name in ('high','low','close','volume','turnover')}
                if not isinstance(tail, pd.DataFrame) or day not in tail.index or not required.issubset(tail.columns):
                    raise ValueError(f'{code} 筹码候选结果缓存不完整，拒绝暂存')
            receipt = dict(target=str(day.date()), source=str(source), source_sha256=source_sha,
                candidate=str(candidate), candidate_sha256=_sha(candidate), input_rows=len(codes),
                reused_seeds=len(new_codes), initialized_from_verified_preopen=[],
                replayed_results=len(cached_codes), factor_count=len(factors),
                calculation_mode='chip_cache_single_pass', seconds=time.perf_counter()-started,
                status='staged_verified', production_written=False,
                superseded_candidates=([str(occupied)] if occupied.is_file() else []),
                scope=scope, implementation=implementation, resume_file=str(resume_file))
        if any(np.isinf(frame.to_numpy(dtype=float)).any() for frame in factors.values()):
            raise ValueError('筹码结果存在非法无穷值')
        if _sha(source) != source_sha or _sha(working_source) != working_sha:
            raise ValueError('筹码种子在计算期间变化，拒绝暂存')
        if candidate is not None:
            _atomic_json(resume_file, receipt)
    except Exception:
        if candidate is not None and candidate.exists():
            candidate.unlink()
        raise
    run_info = dict(target=str(day.date()), calculated_codes=len(new_codes),
                    reused_result_codes=len(cached_codes), factor_count=len(factors),
                    calculation_mode='chip_cache_single_pass', seconds=time.perf_counter()-started)
    print('[筹码增量] '+json.dumps(run_info, ensure_ascii=False), flush=True)
    return {'factor_dfs': factors, 'pending_state': receipt, 'run_info': run_info}


def commit_canonical_chip_state(receipt):
    if receipt is None:
        return
    directory = Path(receipt['source']).parent / '_resume' / 'chip_single_pass'
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(directory / 'writer.sqlite', timeout=30)
    try:
        conn.execute('BEGIN IMMEDIATE')
        return _commit_canonical_chip_state(receipt)
    finally:
        conn.rollback()
        conn.close()


def _commit_canonical_chip_state(receipt):
    source, candidate = Path(receipt['source']), Path(receipt['candidate'])
    if _sha(source) == receipt['candidate_sha256']:
        # 提交后、清理前崩溃的幂等恢复。
        from 因子热缓存管理 import _atomic_json
        _atomic_json(source.with_name(f"chip_incremental_receipt_{receipt['target'].replace('-','')}.json"),
                     dict(receipt, status='published_verified', production_written=True))
        _clear_chip_resume(receipt)
        return
    if (_sha(source) if source.exists() else None) != receipt['source_sha256']:
        raise ValueError('筹码latest在计算后变化，拒绝覆盖')
    if _sha(candidate) != receipt['candidate_sha256']:
        raise ValueError('筹码候选在验收后变化，拒绝提交')
    os.replace(candidate, source)
    assert _sha(source) == receipt['candidate_sha256']
    report = dict(receipt, status='published_verified', production_written=True)
    audit = source.with_name(f"chip_incremental_receipt_{receipt['target'].replace('-','')}.json")
    from 因子热缓存管理 import _atomic_json
    _atomic_json(audit, report)
    _clear_chip_resume(receipt)
    # 连续补日的中间候选不属于历史快照；最终提交成功后只清理本轮明确列出的候选。
    for name in receipt.get('superseded_candidates', []):
        old = Path(name).resolve()
        if (old.parent == source.resolve().parent and old.name.startswith('.chip_daily_pending_')
                and old != source.resolve() and old.is_file()):
            try:
                old.unlink()
            except OSError as exc:
                # latest已提交，临时文件清理失败不能伪报为因子/状态提交失败。
                print(f'[筹码增量] 中间候选暂未清理: {old}: {exc}', flush=True)


def _clear_chip_resume(receipt):
    source = Path(receipt['source']).resolve()
    directory = source.parent / '_resume' / 'chip_single_pass'
    manifest = directory / 'current.json'
    try:
        if manifest.is_file():
            current = json.loads(manifest.read_text(encoding='utf-8'))
            if current.get('candidate_sha256') != receipt['candidate_sha256']: return
            manifest.unlink()
        for name in ['candidate_0.parquet', 'candidate_1.parquet']:
            (directory / name).unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        print(f'[筹码增量] 正式缓存已提交，暂存清理待重试: {directory}: {exc}', flush=True)
