#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""只刷新证券代码、名称、分类及既有因子资格；不下载K线或财报。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = Path('D:/database/security_master')
SCOPE_PATH = Path('D:/database/signal_daily/_state/factor_production_scope.json')
THS_NAMES = Path('D:/同花顺/同花顺/stockname/stockname_48_0.txt')
ETF_SECTORS = ('沪深ETF', '沪市ETF', '深市ETF', 'ETF股票型', 'ETF行业指数', 'ETF主题指数', 'ETF跨境型')
QMT_SECTORS = ('沪深A股', '沪深京A股', '沪深指数', *ETF_SECTORS)
THS_PREFIXES = ('881', '882', '885', '886')


def read_scope(path: Path) -> tuple[set[str], str]:
    raw = path.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    codes, fields = data.get('stock_codes'), data.get('factor_ids')
    if (data.get('schema_version') != 1 or data.get('mode') != 'existing_stocks'
            or not isinstance(codes, list) or not codes
            or not isinstance(fields, list) or not fields):
        raise ValueError('已批准因子范围配置无效；不能自行生成或扩大白名单')
    if (any(not isinstance(c, str) or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', c) for c in codes)
            or len(set(codes)) != len(codes)
            or any(not isinstance(f, str) or not f.strip() for f in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError('已批准股票/字段清单存在非法项或重复项')
    return set(codes), hashlib.sha256(raw).hexdigest()


def read_ths_names(path: Path) -> tuple[dict[str, str], dict]:
    # 复制现有同花顺入口的客户端名称表解析；该文件使用GB18030。
    raw = path.read_bytes()
    rows = {}
    for line in raw.decode('gb18030').splitlines():
        if '=' not in line:
            continue
        code, name = (s.strip() for s in line.split('=', 1))
        if re.fullmatch(r'\d{6}', code) and code[:3] in THS_PREFIXES:
            if not name or code + '.THS' in rows:
                raise ValueError('同花顺名称表存在空名称或重复代码')
            rows[code + '.THS'] = name
    if not rows:
        raise ValueError('同花顺板块清单为空')
    return rows, {'kind': 'ths_client_file', 'path': str(path),
                  'modified_at': datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec='seconds'),
                  'sha256': hashlib.sha256(raw).hexdigest(), 'count': len(rows)}


def fetch_qmt_lists(xtdata) -> dict[str, list[str]]:
    xtdata.download_sector_data()
    available = set(xtdata.get_sector_list())
    required = {'沪深A股', '沪深京A股', '沪深指数', '沪深ETF'}
    if required - available:
        raise ValueError('QMT缺少证券分类: ' + ','.join(sorted(required - available)))
    lists = {}
    for sector in QMT_SECTORS:
        if sector not in available:
            continue
        codes = sorted({str(c).strip().upper() for c in xtdata.get_stock_list_in_sector(sector) or []})
        if not codes or any(not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', c) for c in codes):
            raise ValueError(f'QMT分类 {sector} 为空或含非法代码，保留上一版清单')
        lists[sector] = codes
    return lists


def fetch_names(xtdata, codes: set[str], fallback: dict[str, str]) -> tuple[dict[str, str | None], list[str]]:
    # 与原股票/ETF入口相同，只读取本地合约元数据中的名称；不请求行情或财务。
    names, missing = {}, []
    for code in sorted(codes):
        try:
            detail = xtdata.get_instrument_detail(code) or {}
            name = str(detail.get('InstrumentName') or detail.get('Name') or '').strip()
        except Exception:
            name = ''
        names[code] = name or fallback.get(code) or None
        if not name:
            missing.append(code)
    return names, missing


def read_latest(base: Path) -> tuple[pl.DataFrame, dict | None]:
    path = base / 'latest.json'
    if not path.exists():
        return pl.DataFrame(), None
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('schema_version') != 1 or manifest.get('status') != 'complete':
        raise ValueError('证券清单manifest无效')
    snapshot = (base / manifest['parquet']).resolve()
    if not snapshot.is_relative_to(base.resolve()):
        raise ValueError('证券清单快照路径越界')
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != manifest['parquet_sha256']:
        raise ValueError('证券清单快照不完整')
    frame = pl.read_parquet(snapshot)
    if frame.height != manifest['row_count'] or frame['htsc_code'].n_unique() != frame.height:
        raise ValueError('证券清单行数/主键异常')
    return frame, manifest


def build_rows(lists: dict[str, list[str]], ths: dict[str, str], names: dict,
               approved: set[str], previous: pl.DataFrame, observed_at: str) -> pl.DataFrame:
    stock = set(lists['沪深京A股'])
    shsz = set(lists['沪深A股'])
    etf = set().union(*(set(v) for k, v in lists.items() if k in ETF_SECTORS))
    index = set(lists['沪深指数'])
    groups = {'stock': stock, 'etf': etf, 'index': index, 'ths_sector': set(ths)}
    if not shsz <= stock or any(not codes for codes in groups.values()):
        raise ValueError('证券分类缺失或沪深股票不属于A股清单')
    if sum(map(len, groups.values())) != len(set().union(*groups.values())):
        raise ValueError('证券类型发生交叉，不能猜测归类')
    old = {r['htsc_code']: r for r in previous.to_dicts()} if not previous.is_empty() else {}
    current = {c: kind for kind, codes in groups.items() for c in codes}
    category_sets = {k: set(v) for k, v in lists.items()}
    rows = []
    for code in sorted(set(current) | set(old) | approved):
        prior = old.get(code, {})
        kind = current.get(code, prior.get('security_type', 'stock'))
        if code in approved and kind != 'stock':
            raise ValueError(f'已批准股票出现类型冲突: {code}')
        present = code in current
        approved_flag = code in approved and kind == 'stock'
        categories = sorted(k for k, v in category_sets.items() if code in v) if present else prior.get('source_categories', [])
        if kind == 'ths_sector' and present:
            categories = [code[:3]]
        rows.append({
            'htsc_code': code, 'name': ths.get(code) or names.get(code) or prior.get('name'),
            'security_type': kind, 'exchange': code.rsplit('.', 1)[-1],
            'source_categories': categories, 'is_current': present,
            'factor_approved': approved_flag,
            'factor_request_eligible': approved_flag and present,
            'base_download_eligible': present and (code in shsz or kind in ('etf', 'ths_sector')
                                                   or code in {'000001.SH', '399001.SZ'}),
            'first_seen_at': prior.get('first_seen_at') or observed_at,
            'last_seen_at': observed_at if present else prior.get('last_seen_at'),
            'observed_at': observed_at,
            'source': ('ths_client_file' if kind == 'ths_sector' else 'qmt_sector_list') if present
                      else prior.get('source', 'approved_scope_only'),
        })
    return pl.DataFrame(rows, schema_overrides={'name': pl.String, 'last_seen_at': pl.String,
                                               'source_categories': pl.List(pl.String)})


def publish(base: Path, frame: pl.DataFrame, previous: pl.DataFrame, *, observed_at: str,
            scope_sha256: str, sources: dict, name_fallbacks: list[str], scope_path: Path = SCOPE_PATH) -> dict:
    # 先写不可变快照并读回，再原子切换manifest，失败不会覆盖上一份可用清单。
    day = observed_at[:10]
    folder = base / f'date={day}' / f'run={uuid.uuid4().hex[:12]}'
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / 'securities.parquet'
    frame.write_parquet(target, compression='zstd')
    if not pl.read_parquet(target).equals(frame):
        raise ValueError('证券清单写入后读回不一致')
    csv = folder / 'securities.csv'
    frame.with_columns(pl.col('source_categories').list.join(';')).write_csv(csv, include_bom=True)
    active = frame.filter(pl.col('is_current'))
    current_codes = set(active['htsc_code'])
    previous_current = set(previous.filter(pl.col('is_current'))['htsc_code']) if not previous.is_empty() else set()
    manifest = {
        'schema_version': 1, 'status': 'complete', 'observed_at': observed_at, 'snapshot_date': day,
        'parquet': target.relative_to(base).as_posix(), 'csv': csv.relative_to(base).as_posix(),
        'parquet_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
        'row_count': frame.height, 'current_count': active.height,
        'current_type_counts': dict(Counter(active['security_type'].to_list())),
        'approved_factor_count': frame['factor_approved'].sum(),
        'current_factor_request_count': frame['factor_request_eligible'].sum(),
        'historical_not_in_current_count': frame.height - active.height,
        'initial_snapshot': previous.is_empty(),
        'added_since_previous': sorted(current_codes - previous_current) if previous_current else [],
        'absent_since_previous': sorted(previous_current - current_codes),
        'new_listing_claim': False,
        'factor_scope_path': str(scope_path), 'factor_scope_sha256': scope_sha256,
        'name_fallback_codes': name_fallbacks,
        'missing_name_codes': frame.filter(pl.col('name').is_null())['htsc_code'].to_list(),
        'current_missing_name_count': active['name'].null_count(),
        'sources': sources, 'market_or_finance_downloaded': False, 'factor_scope_modified': False,
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    (folder / 'manifest.json').write_text(text, encoding='utf-8')
    temporary = base / f'latest.{uuid.uuid4().hex}.tmp'
    try:
        temporary.write_text(text, encoding='utf-8')
        os.replace(temporary, base / 'latest.json')
    finally:
        temporary.unlink(missing_ok=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-dir', type=Path, default=BASE_DIR)
    parser.add_argument('--scope-path', type=Path, default=SCOPE_PATH)
    parser.add_argument('--ths-names', type=Path, default=THS_NAMES)
    parser.add_argument('--check-only', action='store_true', help='只读验证当日清单，不请求数据源')
    args = parser.parse_args()
    previous, manifest = read_latest(args.base_dir)
    if args.check_only:
        if manifest is None or manifest['snapshot_date'] != datetime.now().strftime('%Y-%m-%d'):
            raise ValueError('缺少今日证券清单')
        _, scope_sha = read_scope(args.scope_path)
        if scope_sha != manifest['factor_scope_sha256']:
            raise ValueError('因子批准清单已变化，需要刷新证券清单')
    else:
        approved, scope_sha = read_scope(args.scope_path)
        ths, ths_source = read_ths_names(args.ths_names)
        from xtquant import xtdata
        xtdata.enable_hello = False
        lists = fetch_qmt_lists(xtdata)
        qmt_codes = set().union(*(set(codes) for codes in lists.values()))
        fallback = {r['htsc_code']: r['name'] for r in previous.to_dicts()} if not previous.is_empty() else {}
        old_universe = ROOT / '全市场股票代码/universe.parquet'
        if old_universe.exists():
            for r in pl.read_parquet(old_universe, columns=['htsc_code', 'name']).to_dicts():
                fallback.setdefault(r['htsc_code'], r['name'])
        names, name_fallbacks = fetch_names(xtdata, qmt_codes, fallback)
        for code in approved - qmt_codes:
            names[code] = fallback.get(code)
        observed_at = datetime.now().astimezone().isoformat(timespec='seconds')
        frame = build_rows(lists, ths, names, approved, previous, observed_at)
        manifest = publish(args.base_dir, frame, previous, observed_at=observed_at,
                           scope_sha256=scope_sha, sources={'qmt': {'kind': 'qmt_sector_list',
                           'retrieved_at': observed_at, 'counts': {k: len(v) for k, v in lists.items()}},
                           'ths': ths_source}, name_fallbacks=name_fallbacks, scope_path=args.scope_path)
    print(json.dumps({key: manifest[key] for key in ('snapshot_date', 'row_count', 'current_type_counts',
                     'approved_factor_count', 'current_factor_request_count', 'historical_not_in_current_count')}, ensure_ascii=False))
    print('清单位置: ' + str((args.base_dir / 'latest.json').resolve()))


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    main()
