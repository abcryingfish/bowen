"""按已核验的逐行差异修复历史因子；先完整备份，保留正常行及所有旧分区。

输入差异列：factor、htsc_code、time、old_value、new_value、reason、evidence。
默认只准备候选；--publish 才原子替换。不会改写全局缓存或水位。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


KEYS = ['htsc_code', 'time']


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def save_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def equal_values(a, b) -> np.ndarray:
    a, b = np.asarray(a), np.asarray(b)
    return (a == b) | (pd.isna(a) & pd.isna(b))


def verify_patch_sources(manifest: dict, patch_dir: Path | None = None) -> None:
    sources = manifest.get('patch_sources', [])
    if patch_dir is not None:
        actual = {str(path.resolve()) for path in patch_dir.glob('*.parquet')}
        recorded = {str(Path(item['path']).resolve()) for item in sources}
        if actual != recorded:
            raise RuntimeError('差异文件集合已变化，请使用新的输出目录重新准备候选')
    for item in sources:
        path = Path(item['path'])
        if not path.is_file() or sha(path) != item['sha256']:
            raise RuntimeError(f'差异清单在准备后变化，拒绝发布旧候选: {path}')


def stage_partition(formal: Path, changes: pd.DataFrame, candidate: Path) -> dict:
    original_hash = sha(formal)
    table = pq.ParquetFile(formal).read()
    old = table.to_pandas()
    if old[KEYS].isna().any().any() or old.duplicated(KEYS).any():
        raise ValueError(f'正式分区存在空主键或重复键: {formal}')
    changes = changes.copy()
    changes['time'] = pd.to_datetime(changes.time).astype(old.time.dtype)
    if changes[KEYS].isna().any().any() or changes.duplicated(KEYS).any():
        raise ValueError('差异清单存在空主键或重复键')
    positions = pd.MultiIndex.from_frame(old[KEYS]).get_indexer(pd.MultiIndex.from_frame(changes[KEYS]))
    inserting = positions < 0
    declared_insert = changes.get('old_present',pd.Series(True,index=changes.index)).eq(False).to_numpy()
    if not np.array_equal(inserting,declared_insert):
        raise ValueError('差异清单含正式分区不存在的主键，不允许隐式新增')
    expected_old = changes.old_value.to_numpy(dtype=old.value.dtype)
    if inserting.any() and (not pd.isna(expected_old[inserting]).all() or set(old.columns)!=set(KEYS+['value'])):
        raise ValueError('显式新增必须旧值为空，且正式分区仅有主键和值列')
    if not equal_values(old.value.to_numpy()[positions[~inserting]], expected_old[~inserting]).all():
        raise ValueError(f'旧值与核验清单不同，停止发布: {formal}')
    with np.errstate(over='ignore'):
        new_values = changes.new_value.to_numpy(dtype=old.value.dtype)
    raw_values = changes.new_value.to_numpy(dtype=float)
    if np.isinf(raw_values).any() or (np.isfinite(raw_values) & ~np.isfinite(new_values)).any():
        raise ValueError('新值包含无穷或存储类型溢出')
    actual_changes = ~equal_values(expected_old, new_values)
    if not actual_changes[~inserting].all():
        raise ValueError('差异清单包含无变化记录')
    values = old.value.to_numpy(copy=True)
    values[positions[~inserting]] = new_values[~inserting]
    field = table.schema.field('value')
    updated = table.set_column(table.schema.get_field_index('value'), field,
                               pa.array(values, type=field.type, from_pandas=True))
    if inserting.any():
        additions=changes.loc[inserting,KEYS].copy()
        additions['value']=new_values[inserting]
        updated=pa.concat_tables([updated,pa.Table.from_pandas(additions[old.columns],schema=table.schema,preserve_index=False)])
    candidate.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(updated, candidate, compression='zstd')
    readback = pq.ParquetFile(candidate).read()
    if not updated.equals(readback, check_metadata=True):
        raise ValueError('候选分区读回不一致')
    keep = np.ones(len(old), dtype=bool)
    keep[positions[~inserting]] = False
    pd.testing.assert_frame_equal(old.loc[keep].reset_index(drop=True),
                                  readback.to_pandas().iloc[:len(old)].loc[keep].reset_index(drop=True), check_exact=True)
    if sha(formal) != original_hash:
        raise RuntimeError('准备期间正式分区已变化')
    return {'formal': str(formal.resolve()), 'candidate': str(candidate.resolve()),
            'original_sha256': original_hash, 'candidate_sha256': sha(candidate),
            'changed_rows': len(changes), 'inserted_rows':int(inserting.sum()), 'preserved_rows': int(keep.sum()),
            'total_rows': readback.num_rows, 'first_changed_date': str(changes.time.min().date()),
            'last_changed_date': str(changes.time.max().date())}


def publish_manifest(manifest: dict, manifest_path: Path, *, formal_root: Path, backup_root: Path) -> None:
    verify_patch_sources(manifest)
    formal_root, backup_root = formal_root.resolve(), backup_root.resolve()
    if backup_root == formal_root or formal_root in backup_root.parents:
        raise ValueError('备份必须位于正式因子库之外，避免被读取为正式数据')
    if manifest.get('status') == 'published':
        for item in manifest['partitions']:
            if sha(Path(item['formal'])) != item['candidate_sha256']:
                raise RuntimeError('已发布文件后来变化，不能将其当作本次验收结果')
        return
    # 全部原件、候选和备份先验收，任何失败均不开始发布。
    for item in manifest['partitions']:
        original, candidate = Path(item['formal']), Path(item['candidate'])
        relative = original.resolve().relative_to(formal_root)
        current_hash = sha(original)
        if current_hash not in {item['original_sha256'], item['candidate_sha256']}:
            raise RuntimeError(f'正式分区被其他任务修改: {original}')
        if sha(candidate) != item['candidate_sha256']:
            raise RuntimeError(f'候选分区被修改: {candidate}')
        backup = backup_root / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            if current_hash != item['original_sha256']:
                raise RuntimeError('原件已替换但没有可核验备份，停止')
            shutil.copy2(original, backup)
        if sha(backup) != item['original_sha256']:
            raise RuntimeError(f'备份校验失败: {backup}')
        item['backup'] = str(backup)
    manifest['status'] = 'backed_up'
    save_json(manifest_path, manifest)
    for number, item in enumerate(manifest['partitions'], 1):
        original, candidate = Path(item['formal']), Path(item['candidate'])
        current_hash = sha(original)
        if current_hash == item['candidate_sha256']:
            item['published'] = True
            continue
        if current_hash != item['original_sha256']:
            raise RuntimeError(f'发布期间正式分区变化: {original}')
        temporary = original.with_name('.history_repair_' + uuid.uuid4().hex + '.tmp')
        try:
            shutil.copy2(candidate, temporary)
            if sha(temporary) != item['candidate_sha256'] or sha(original) != item['original_sha256']:
                raise RuntimeError('提交前哈希复验失败')
            os.replace(temporary, original)
        finally:
            temporary.unlink(missing_ok=True)
        if sha(original) != item['candidate_sha256']:
            raise RuntimeError('正式分区发布后复验失败')
        item['published'] = True
        manifest['status'] = 'publishing'
        # 每个原子替换均已读回验收；恢复时依靠原件/候选哈希识别进度。
        # 避免上万分区每次重写整份清单产生平方级日志I/O。
        if number % 50 == 0:
            save_json(manifest_path, manifest)
    manifest['status'] = 'published'
    manifest['backup_deletion_authorized'] = False
    save_json(manifest_path, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--patch-dir', required=True)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--backup-dir', required=True)
    parser.add_argument('--formal-dir', default='D:/database/signal_daily')
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    base, out = Path(args.formal_dir).resolve(), Path(args.output_dir).resolve()
    manifest_path = out / 'publish_manifest.json'
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        verify_patch_sources(manifest, Path(args.patch_dir))
    else:
        paths = sorted(Path(args.patch_dir).glob('*.parquet'))
        if not paths:
            raise ValueError('没有已核验的逐行差异文件')
        manifest = {'status': 'staged', 'partitions': [], 'patch_sources': [],
                    'backup_deletion_authorized': False}
        for path in paths:
            changes = pq.ParquetFile(path).read().to_pandas()
            required = {'factor','htsc_code','time','old_value','new_value','reason','evidence'}
            if not required.issubset(changes.columns) or changes[list(required)].drop(columns=['old_value','new_value']).isna().any().any():
                raise ValueError(f'差异清单不完整: {path}')
            manifest['patch_sources'].append({'path':str(path.resolve()),'sha256':sha(path)})
            changes['time'] = pd.to_datetime(changes.time)
            for (factor, year, month), part in changes.groupby(['factor', changes.time.dt.year, changes.time.dt.month]):
                if not factor or any(x in factor for x in '/\\:') or factor in {'.','..'}:
                    raise ValueError('非法因子标识')
                relative = Path(f'factor={factor}/year={year}/month={month:02d}/merged.parquet')
                if any(item['formal']==str((base/relative).resolve()) for item in manifest['partitions']):
                    raise ValueError('同一分区跨差异文件重复；请先按因子合并清单')
                item = stage_partition(base/relative, part, out/'staged'/relative)
                item['factor'] = factor
                manifest['partitions'].append(item)
        save_json(manifest_path, manifest)
    if args.publish:
        publish_manifest(manifest, manifest_path, formal_root=base, backup_root=Path(args.backup_dir))
    print(json.dumps({'status':manifest['status'],'partitions':len(manifest['partitions']),
        'changed_rows':sum(i['changed_rows'] for i in manifest['partitions']),
        'manifest':str(manifest_path)},ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
